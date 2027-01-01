"""Course CRUD endpoints: list, create, get, update, delete, content tree."""

import json
import logging
import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from libs.exceptions import PermissionDeniedError, ValidationError
from models.agent_task import AgentTask
from models.course import Course
from models.content import CourseContentTree
from models.chat_session import ChatSession
from models.ingestion import IngestionJob
from models.study_goal import StudyGoal
from models.user import User
from schemas.course import (
    ContentNodeResponse,
    CourseCreate,
    CourseOverviewCard,
    CourseResponse,
    CourseUpdate,
    CourseVisibility,
    PostExamResetRequest,
    PostExamResetResponse,
)
from services.auth.dependency import get_current_user
from services.auth.guest import (
    GUEST_USER_EMAIL,
    is_guest_user,
)
from services.auth.roles import is_admin_user
from services.course_access import (
    can_read_course,
    get_course_for_read_or_404,
    get_course_or_404,
    get_course_visibility,
)
from services.review.post_exam_reset import execute_post_exam_reset

logger = logging.getLogger(__name__)

router = APIRouter()

DEFAULT_USER_NAME = "Local User"


def _serialize_content_tree(nodes: list[CourseContentTree]) -> list[ContentNodeResponse]:
    by_parent: dict[uuid.UUID | None, list[CourseContentTree]] = {}
    for node in nodes:
        by_parent.setdefault(node.parent_id, []).append(node)

    for siblings in by_parent.values():
        siblings.sort(key=lambda item: (item.order_index, item.created_at))

    def build(node: CourseContentTree) -> ContentNodeResponse:
        return ContentNodeResponse(
            id=node.id,
            title=node.title,
            content=node.content,
            level=node.level,
            order_index=node.order_index,
            source_type=node.source_type,
            content_category=getattr(node, "content_category", None),
            children=[build(child) for child in by_parent.get(node.id, [])],
        )

    return [build(node) for node in by_parent.get(None, [])]


def _resolve_target_visibility(
    current_visibility: CourseVisibility,
    explicit_visibility: CourseVisibility | None,
    incoming_metadata: dict | None,
    *,
    user: User,
) -> tuple[CourseVisibility, bool]:
    """校验课程私有约束（v0.45.0 起公共课程退役，拒绝非 private 或 guest_accessible=true）。"""
    if explicit_visibility is not None and explicit_visibility != "private":
        raise ValidationError(
            "Courses are strictly private; publish a ProblemSet in Workshop to share questions."
        )
    if incoming_metadata is not None and incoming_metadata.get("guest_accessible") is True:
        raise ValidationError(
            "Courses are strictly private; publish a ProblemSet in Workshop to share questions."
        )
    return "private", (current_visibility != "private")


def _serialize_course_response(
    course: Course,
    *,
    current_user: User,
    owner_name: str | None = None,
) -> CourseResponse:
    is_owner = (not is_guest_user(current_user)) and (course.user_id == current_user.id)
    return CourseResponse(
        id=course.id,
        name=course.name,
        description=course.description,
        visibility="private",
        is_owner=is_owner,
        owner_name=owner_name,
        metadata=course.metadata_,
        created_at=course.created_at,
        updated_at=course.updated_at,
    )


async def _load_owner_names(db: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not user_ids:
        return {}
    rows = (
        await db.execute(select(User.id, User.name).where(User.id.in_(list(user_ids))))
    ).all()
    return {uid: name for uid, name in rows}


async def get_or_create_user(db: AsyncSession) -> User:
    """Get or create the single local user (excluding built-in guest account)."""
    result = await db.execute(
        select(User)
        .where(func.lower(func.coalesce(User.email, "")) != GUEST_USER_EMAIL)
        .limit(1)
    )
    user = result.scalar_one_or_none()
    if not user:
        user = User(name=DEFAULT_USER_NAME, role="admin")
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return user


@router.get("/", response_model=list[CourseResponse], summary="List all courses", description="Return all private courses owned by the current user.")
async def list_courses(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if is_guest_user(user):
        return []
    result = await db.execute(
        select(Course)
        .where(Course.user_id == user.id)
        .order_by(Course.created_at.desc())
    )
    own_courses = list(result.scalars().all())
    return [
        _serialize_course_response(c, current_user=user, owner_name=user.name)
        for c in own_courses
    ]


@router.get("/overview", response_model=list[CourseOverviewCard], summary="List course overview cards", description="Return enriched course cards with file counts, goals, and agent activity.")
async def list_course_overview(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if is_guest_user(user):
        return []

    content_counts = (
        select(
            CourseContentTree.course_id.label("course_id"),
            func.count(CourseContentTree.id).label("content_node_count"),
        )
        .where(CourseContentTree.retired_at.is_(None))
        .group_by(CourseContentTree.course_id)
        .subquery()
    )

    file_counts = (
        select(
            IngestionJob.course_id.label("course_id"),
            func.count(IngestionJob.id).label("file_count"),
        )
        .where(IngestionJob.user_id == user.id)
        .group_by(IngestionJob.course_id)
        .subquery()
    )
    goal_counts = (
        select(
            StudyGoal.course_id.label("course_id"),
            func.count(StudyGoal.id).label("active_goal_count"),
        )
        .where(StudyGoal.status == "active", StudyGoal.user_id == user.id)
        .group_by(StudyGoal.course_id)
        .subquery()
    )
    pending_tasks = (
        select(
            AgentTask.course_id.label("course_id"),
            func.count(AgentTask.id).label("pending_task_count"),
        )
        .where(AgentTask.status.in_(("queued", "running", "resuming", "cancel_requested")), AgentTask.user_id == user.id)
        .group_by(AgentTask.course_id)
        .subquery()
    )
    pending_approvals = (
        select(
            AgentTask.course_id.label("course_id"),
            func.count(AgentTask.id).label("pending_approval_count"),
        )
        .where(AgentTask.status.in_(("awaiting_approval", "pending_approval")), AgentTask.user_id == user.id)
        .group_by(AgentTask.course_id)
        .subquery()
    )
    last_activity = (
        select(
            AgentTask.course_id.label("course_id"),
            func.max(AgentTask.updated_at).label("last_agent_activity_at"),
        )
        .where(AgentTask.user_id == user.id)
        .group_by(AgentTask.course_id)
        .subquery()
    )
    latest_scene_id = (
        select(ChatSession.scene_id)
        .where(ChatSession.course_id == Course.id, ChatSession.user_id == user.id)
        .order_by(ChatSession.updated_at.desc(), ChatSession.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )

    result = await db.execute(
        select(
            Course.id,
            Course.user_id,
            Course.name,
            Course.description,
            Course.visibility,
            Course.metadata_.label("metadata"),
            Course.created_at,
            Course.updated_at,
            User.name.label("owner_name"),
            func.coalesce(file_counts.c.file_count, literal(0)).label("file_count"),
            func.coalesce(content_counts.c.content_node_count, literal(0)).label("content_node_count"),
            func.coalesce(goal_counts.c.active_goal_count, literal(0)).label("active_goal_count"),
            func.coalesce(pending_tasks.c.pending_task_count, literal(0)).label("pending_task_count"),
            func.coalesce(pending_approvals.c.pending_approval_count, literal(0)).label("pending_approval_count"),
            last_activity.c.last_agent_activity_at,
            func.coalesce(latest_scene_id, Course.active_scene).label("last_scene_id"),
        )
        .select_from(Course)
        .outerjoin(User, User.id == Course.user_id)
        .outerjoin(file_counts, file_counts.c.course_id == Course.id)
        .outerjoin(content_counts, content_counts.c.course_id == Course.id)
        .outerjoin(goal_counts, goal_counts.c.course_id == Course.id)
        .outerjoin(pending_tasks, pending_tasks.c.course_id == Course.id)
        .outerjoin(pending_approvals, pending_approvals.c.course_id == Course.id)
        .outerjoin(last_activity, last_activity.c.course_id == Course.id)
        .where(Course.user_id == user.id)
        .order_by(Course.updated_at.desc(), Course.created_at.desc())
    )

    return [
        CourseOverviewCard(
            id=row.id,
            name=row.name,
            description=row.description,
            visibility="private",
            is_owner=True,
            owner_name=row.owner_name,
            metadata=row.metadata,
            created_at=row.created_at,
            updated_at=row.updated_at,
            file_count=int(row.file_count or 0),
            content_node_count=int(row.content_node_count or 0),
            active_goal_count=int(row.active_goal_count or 0),
            pending_task_count=int(row.pending_task_count or 0),
            pending_approval_count=int(row.pending_approval_count or 0),
            last_agent_activity_at=row.last_agent_activity_at,
            last_scene_id=row.last_scene_id,
        )
        for row in result.all()
    ]


@router.post("/", response_model=CourseResponse, status_code=201, summary="Create a course", description="Create a new private course for the current user.")
async def create_course(body: CourseCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    incoming_meta = body.metadata.model_dump(exclude_none=True) if body.metadata else None
    target_vis, _vis_changed = _resolve_target_visibility("private", body.visibility, incoming_meta, user=user)
    if isinstance(incoming_meta, dict):
        incoming_meta.pop("guest_accessible", None)
        if not incoming_meta:
            incoming_meta = None
    course = Course(
        user_id=user.id,
        name=body.name,
        description=body.description,
        visibility=target_vis,
        metadata_=incoming_meta,
    )
    db.add(course)
    await db.flush()
    from services.problem_sets.access import ensure_course_default_problem_set

    await ensure_course_default_problem_set(db, course)
    await db.commit()
    await db.refresh(course)
    return _serialize_course_response(course, current_user=user, owner_name=user.name)


@router.get("/{course_id}", response_model=CourseResponse, summary="Get a course", description="Return a single course by ID for the current user.")
async def get_course(course_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    course = await get_course_for_read_or_404(db, course_id, user=user)
    owner_names = await _load_owner_names(db, {course.user_id})
    return _serialize_course_response(
        course,
        current_user=user,
        owner_name=owner_names.get(course.user_id),
    )


@router.patch("/{course_id}", response_model=CourseResponse, summary="Update a course", description="Partially update course name, description, visibility, or metadata.")
async def update_course(
    course_id: uuid.UUID,
    body: CourseUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    if body.name is not None:
        course.name = body.name
    if body.description is not None:
        course.description = body.description

    incoming_meta = (
        body.metadata.model_dump(exclude_unset=True) if body.metadata is not None else None
    )
    current_vis = get_course_visibility(course)
    target_vis, vis_changed = _resolve_target_visibility(
        current_vis, body.visibility, incoming_meta, user=user
    )

    if incoming_meta is not None or vis_changed:
        existing_metadata = dict(course.metadata_ or {})
        if incoming_meta is not None:
            for key, value in incoming_meta.items():
                if key == "guest_accessible" or value is None:
                    existing_metadata.pop(key, None)
                else:
                    existing_metadata[key] = value
        existing_metadata.pop("guest_accessible", None)
        course.visibility = "private"
        course.metadata_ = existing_metadata or None

    await db.commit()
    await db.refresh(course)
    return _serialize_course_response(course, current_user=user, owner_name=user.name)


@router.get("/{course_id}/layout", summary="Get workspace layout", description="Return the saved workspace layout from course metadata.")
async def get_layout(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return the saved workspace layout configuration from course metadata."""
    course = await get_course_for_read_or_404(db, course_id, user=user)
    metadata = course.metadata_ or {}
    return metadata.get("spaceLayout", {})


@router.patch("/{course_id}/layout", summary="Update workspace layout", description="Save the workspace layout configuration in course metadata.")
async def update_layout(
    course_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update the workspace layout configuration stored in course metadata."""
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        # Invalid JSON is an empty layout. Anything else (disconnects, bugs)
        # must surface instead of being saved as a blank workspace.
        logger.warning("Invalid workspace layout JSON", exc_info=True)
        body = {}
    if not isinstance(body, dict):
        body = {}
    course = await get_course_or_404(db, course_id, user_id=user.id)
    metadata = dict(course.metadata_ or {})
    metadata["spaceLayout"] = body
    mode = body.get("mode")
    if isinstance(mode, str) and mode:
        metadata["learning_mode"] = mode
    course.metadata_ = metadata
    await db.commit()
    await db.refresh(course)
    return {"status": "ok", "layout": body}


@router.get("/{course_id}/content-tree", response_model=list[ContentNodeResponse], summary="Get course content tree", description="Return the hierarchical content tree for a course.")
async def get_content_tree(course_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Get the full content tree for a course (top-level nodes with children)."""
    from sqlalchemy.orm import defer

    await get_course_for_read_or_404(db, course_id, user=user)
    result = await db.execute(
        select(CourseContentTree)
        .options(
            defer(CourseContentTree.embedding),
            defer(CourseContentTree.blocks_json),
            defer(CourseContentTree.search_vector),
        )
        .where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
        )
        .order_by(CourseContentTree.level, CourseContentTree.order_index, CourseContentTree.created_at)
    )
    return _serialize_content_tree(result.scalars().all())


@router.get("/{course_id}/course-info", summary="Get course info summary", description="Return structured course info: grading scheme, assignments, deadlines, quiz details.")
async def get_course_info(course_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Extract and summarize information-type content (syllabus, assignments, quizzes)."""
    from models.ingestion import Assignment

    await get_course_for_read_or_404(db, course_id, user=user)

    # Get syllabus content nodes (assignments listing, quizzes, etc.)
    syllabus_result = await db.execute(
        select(CourseContentTree)
        .where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
            CourseContentTree.content_category == "syllabus",
            CourseContentTree.content.isnot(None),
        )
        .order_by(CourseContentTree.order_index)
    )
    syllabus_nodes = syllabus_result.scalars().all()

    # Get assignments from dedicated table
    assignments_result = await db.execute(
        select(Assignment)
        .where(Assignment.course_id == course_id)
        .order_by(Assignment.due_date.asc().nullslast())
    )
    assignments = assignments_result.scalars().all()

    # Build grading info from "Assignments" summary node
    grading_items = []
    for node in syllabus_nodes:
        if node.title == "Assignments" and node.content:
            import re
            # Parse lines like: "**Short Assignment 1** (due: 2026-03-22) [12.0 pts]"
            for match in re.finditer(
                r"\*\*(.+?)\*\*\s*\(due:\s*([^)]+)\)\s*\[([0-9.]+)\s*pts?\]",
                node.content,
            ):
                grading_items.append({
                    "title": match.group(1).strip(),
                    "due_date": match.group(2).strip(),
                    "points": float(match.group(3)),
                })
            break

    # Build quiz info
    quizzes = []
    for node in syllabus_nodes:
        if "quiz" in node.title.lower() and "reference" not in node.title.lower():
            quizzes.append({
                "title": node.title,
                "content": (node.content or "")[:500],
            })

    # Build assignment list from DB
    assignment_list = [
        {
            "title": a.title,
            "type": a.assignment_type,
            "due_date": str(a.due_date) if a.due_date else None,
            "description": (a.description or "")[:200],
        }
        for a in assignments
    ]

    return {
        "grading_scheme": grading_items,
        "quizzes": quizzes,
        "assignments": assignment_list,
        "syllabus_node_count": len(syllabus_nodes),
    }


@router.post(
    "/{course_id}/post-exam-reset",
    response_model=PostExamResetResponse,
    summary="Post-exam sprint reset and smooth reschedule",
    description="Clear sprint overlay for a course and smoothly spread near-term review backlog across future days.",
)
async def post_exam_reset(
    course_id: uuid.UUID,
    body: PostExamResetRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    req = body or PostExamResetRequest()
    result = await execute_post_exam_reset(
        db,
        user_id=user.id,
        course=course,
        mode=req.mode,
        spread_days=req.spread_days,
    )
    await db.commit()
    return PostExamResetResponse(**result)


@router.delete("/{course_id}", status_code=204, summary="Delete a course", description="Permanently delete a course and its associated data.")
async def delete_course(course_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from datetime import datetime, timezone
    from sqlalchemy import func, or_, select, update
    from models.generated_asset import GeneratedAsset
    from models.practice import PracticeProblem
    from models.problem_set import CourseProblemSet, ProblemSet
    from models.quiz_round import QuizRound
    from services.practice.exam_shield import SHIELD_TARGET_COURSE_PAPER, delete_paper_preferences

    course = await get_course_or_404(db, course_id, user_id=user.id)
    now_utc = datetime.now(timezone.utc)
    # 1. 收敛进行中课程轮次（已退出 in_progress 部分唯一索引，不会撞工坊唯一索引）
    await db.execute(
        update(QuizRound)
        .where(
            QuizRound.course_id == course.id,
            QuizRound.status == "in_progress",
        )
        .values(status="abandoned", completed_at=now_utc)
    )
    # 2. R10：仅清空非挂载套卷轮次的 problem_set_id；完整保留课程内考过的挂载套卷考试历史与成绩单，
    # 并显式将保留轮次及其 exam_round_meta 的 course_id 置空，避免 SQLite 未启用外键或级联差异导致成绩单 404
    await db.execute(
        update(QuizRound)
        .where(
            QuizRound.course_id == course.id,
            or_(QuizRound.kind != "exam", QuizRound.section_id.is_(None)),
        )
        .values(problem_set_id=None)
    )
    await db.execute(
        update(QuizRound)
        .where(
            QuizRound.course_id == course.id,
            QuizRound.kind == "exam",
            QuizRound.problem_set_id.is_not(None),
            QuizRound.section_id.is_not(None),
        )
        .values(course_id=None)
    )
    await db.execute(
        update(GeneratedAsset)
        .where(
            GeneratedAsset.course_id == course.id,
            GeneratedAsset.asset_type == "exam_round_meta",
        )
        .values(course_id=None)
    )
    # 3. 清理本课程动态试卷对应的个人模考保护偏好孤儿行
    course_paper_ids = list(
        (
            await db.execute(
                select(GeneratedAsset.id).where(
                    GeneratedAsset.course_id == course.id,
                    GeneratedAsset.asset_type == "exam_paper",
                )
            )
        ).scalars().all()
    )
    if course_paper_ids:
        await delete_paper_preferences(
            db, target_type=SHIELD_TARGET_COURSE_PAPER, target_ids=course_paper_ids
        )
    # 4. R10：处理本课程默认题集——0 题空壳自动归档，非空默认题集转正为独立私有题集
    default_sets = list(
        (
            await db.execute(
                select(ProblemSet)
                .join(CourseProblemSet, CourseProblemSet.problem_set_id == ProblemSet.id)
                .where(
                    CourseProblemSet.course_id == course.id,
                    CourseProblemSet.is_default.is_(True),
                    ProblemSet.is_course_default.is_(True),
                    ProblemSet.is_archived.is_(False),
                )
            )
        ).scalars().all()
    )
    for default_ps in default_sets:
        active_cnt = int(
            (
                await db.execute(
                    select(func.count(PracticeProblem.id)).where(
                        PracticeProblem.problem_set_id == default_ps.id,
                        PracticeProblem.is_archived.is_(False),
                        PracticeProblem.is_diagnostic.is_(False),
                    )
                )
            ).scalar_one()
        )
        if active_cnt == 0:
            default_ps.is_archived = True
            default_ps.visibility = "private"
            default_ps.is_featured = False
        else:
            default_ps.is_course_default = False
        default_ps.updated_at = now_utc

    await db.delete(course)
    await db.commit()
