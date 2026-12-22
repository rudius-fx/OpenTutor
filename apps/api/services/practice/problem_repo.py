"""练习题统一领域查询与管理仓储。

集中处理 ``PracticeProblem`` 的归属校验、活跃过滤、子树作用域查询、
编辑校验与软归档操作，供各路由和导出器复用。
"""

import re
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError, ValidationError
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from models.problem_set import CourseProblemBinding, CourseProblemSet, ProblemSet
from schemas.quiz import ProblemUpdateRequest
from services.content.subtree import resolve_allowed_node_ids
from services.practice.answers import parse_numeric_answer
from services.practice.annotation import (
    normalize_mc_answer,
    normalize_question_options,
    normalize_tf_answer,
)
from services.practice.source_policy import (
    SOURCE_AI_GENERATED,
    SOURCE_IMPORTED,
    VALID_COVERAGE_FILTER_STATUSES,
    VALID_SOURCE_PRIORITIES,
    is_daily_eligible_priority,
    normalize_source_label,
    problem_coverage_status,
    register_course_source_label,
)


def course_visible_problem_filter(course_id: uuid.UUID):
    """统一课程可见题目过滤条件：经由 course_problem_sets 挂载解析（兼容直连 course_id）并排除课程单题隐藏。"""
    mounted_subq = select(CourseProblemSet.problem_set_id).where(
        CourseProblemSet.course_id == course_id
    )
    hidden_exists = exists(
        select(1).where(
            CourseProblemBinding.course_id == course_id,
            CourseProblemBinding.problem_id == PracticeProblem.id,
            CourseProblemBinding.is_hidden.is_(True),
        )
    )
    return and_(
        or_(
            PracticeProblem.problem_set_id.in_(mounted_subq),
            PracticeProblem.course_id == course_id,
        ),
        ~hidden_exists,
    )


async def get_owned_problem_or_404(
    db: AsyncSession,
    problem_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    include_archived: bool = False,
) -> PracticeProblem:
    """按用户归属查询单道练习题（优先校验 ProblemSet.owner_id，兼容旧无题集课程题），不存在或无权抛 404。"""
    stmt = (
        select(PracticeProblem)
        .outerjoin(ProblemSet, PracticeProblem.problem_set_id == ProblemSet.id)
        .outerjoin(Course, PracticeProblem.course_id == Course.id)
        .where(
            PracticeProblem.id == problem_id,
            or_(
                ProblemSet.owner_id == user_id,
                and_(
                    PracticeProblem.problem_set_id.is_(None),
                    Course.user_id == user_id,
                ),
            ),
        )
    )
    if not include_archived:
        stmt = stmt.where(PracticeProblem.is_archived.is_(False))
    result = await db.execute(stmt)
    problem = result.scalar_one_or_none()
    if problem is None:
        raise NotFoundError("Problem", problem_id)
    return problem


async def get_problem_with_scope_for_read_or_404(
    db: AsyncSession,
    problem_id: uuid.UUID,
    *,
    user,
    include_archived: bool = False,
) -> tuple[PracticeProblem, Course | None, ProblemSet | None]:
    """按题目集优先 + 课程兜底的三档可见性查询单道可读练习题，返回 ``(problem, course, problem_set)``。"""
    from services.course_access import can_read_course
    from services.problem_sets.access import can_read_problem_set

    stmt = (
        select(PracticeProblem, Course, ProblemSet)
        .outerjoin(Course, PracticeProblem.course_id == Course.id)
        .outerjoin(ProblemSet, PracticeProblem.problem_set_id == ProblemSet.id)
        .where(PracticeProblem.id == problem_id)
    )
    if not include_archived:
        stmt = stmt.where(PracticeProblem.is_archived.is_(False))
    row = (await db.execute(stmt)).first()
    if row is None:
        raise NotFoundError("Problem", problem_id)
    problem, course, problem_set = row

    if problem_set is not None and can_read_problem_set(problem_set, user):
        return problem, course, problem_set
    if course is not None and can_read_course(course, user):
        return problem, course, problem_set
    raise NotFoundError("Problem", problem_id)


async def get_problem_for_read_or_404(
    db: AsyncSession,
    problem_id: uuid.UUID,
    *,
    user,
    include_archived: bool = False,
) -> tuple[PracticeProblem, Course]:
    """向后兼容签名：返回 ``(problem, course)``；独立无课程题请改用 ``get_problem_with_scope_for_read_or_404``。"""
    problem, course, _ps = await get_problem_with_scope_for_read_or_404(
        db, problem_id, user=user, include_archived=include_archived
    )
    if course is None:
        raise NotFoundError("Problem", problem_id)
    return problem, course


async def list_active_problems(
    db: AsyncSession,
    course_id: uuid.UUID,
    *,
    content_node_id: uuid.UUID | None = None,
    include_descendants: bool = True,
    unassigned_only: bool = False,
    include_diagnostic: bool = False,
    batch_id: uuid.UUID | None = None,
    source_category: str | None = None,
    coverage_status: str | None = None,
    exclude_exam_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[PracticeProblem]:
    """查询课程下未归档的练习题，支持按章节子树、未归属状态、批次、题源与笔记覆盖状态过滤。"""
    if content_node_id is not None and unassigned_only:
        raise ValidationError("Cannot combine content_node_id and unassigned_only filters.")
    stmt = select(PracticeProblem).where(
        course_visible_problem_filter(course_id),
        PracticeProblem.is_archived.is_(False),
    )
    if not include_diagnostic:
        stmt = stmt.where(PracticeProblem.is_diagnostic.is_(False))
    if batch_id is not None:
        stmt = stmt.where(PracticeProblem.source_batch_id == batch_id)

    if source_category == SOURCE_IMPORTED:
        stmt = stmt.where(PracticeProblem.source == SOURCE_IMPORTED)
    elif source_category == SOURCE_AI_GENERATED:
        stmt = stmt.where(
            or_(PracticeProblem.source.is_(None), PracticeProblem.source != SOURCE_IMPORTED)
        )
    elif source_category not in (None, "", "all"):
        raise ValidationError(f"Unsupported source filter '{source_category}'.")

    if coverage_status not in (None, "", "all") and coverage_status not in VALID_COVERAGE_FILTER_STATUSES:
        raise ValidationError(f"Unsupported coverage_status filter '{coverage_status}'.")

    if unassigned_only:
        stmt = stmt.where(PracticeProblem.content_node_id.is_(None))
    else:
        allowed_node_ids = await resolve_allowed_node_ids(
            db,
            course_id,
            content_node_id,
            include_descendants=include_descendants,
        )
        if allowed_node_ids is not None:
            if len(allowed_node_ids) == 1:
                stmt = stmt.where(PracticeProblem.content_node_id == next(iter(allowed_node_ids)))
            else:
                stmt = stmt.where(PracticeProblem.content_node_id.in_(list(allowed_node_ids)))

    stmt = stmt.order_by(PracticeProblem.order_index)

    # 覆盖状态与来源优先级存储在 JSON 字段中：需要过滤时先取全量有序行在内存过滤后再切片，避免 SQL 分页截断
    if (coverage_status and coverage_status != "all") or exclude_exam_only:
        result = await db.execute(stmt)
        filtered = list(result.scalars().all())
        if exclude_exam_only:
            filtered = [
                problem
                for problem in filtered
                if is_daily_eligible_priority(problem.source, problem.problem_metadata)
            ]
        if coverage_status and coverage_status != "all":
            filtered = [
                problem
                for problem in filtered
                if problem_coverage_status(problem.problem_metadata) == coverage_status
            ]
        if offset:
            filtered = filtered[offset:]
        if limit is not None:
            filtered = filtered[:limit]
        return filtered

    if offset:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)

    result = await db.execute(stmt)
    return list(result.scalars().all())


def archive_problem(problem: PracticeProblem) -> bool:
    """将单道练习题软归档，返回本次是否实际修改了状态。"""
    if problem.is_archived:
        return False
    problem.is_archived = True
    return True


async def batch_archive_problems(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem_ids: Sequence[uuid.UUID],
) -> list[str]:
    """批量软归档当前用户拥有的未归档练习题（兼容独立题目集与课程题，不提交事务）。"""
    result = await db.execute(
        select(PracticeProblem)
        .outerjoin(ProblemSet, PracticeProblem.problem_set_id == ProblemSet.id)
        .outerjoin(Course, PracticeProblem.course_id == Course.id)
        .where(
            PracticeProblem.id.in_(list(problem_ids)),
            or_(
                ProblemSet.owner_id == user_id,
                and_(
                    PracticeProblem.problem_set_id.is_(None),
                    Course.user_id == user_id,
                ),
            ),
            PracticeProblem.is_archived.is_(False),
        )
    )
    problems = result.scalars().all()
    archived_ids: list[str] = []
    for problem in problems:
        problem.is_archived = True
        archived_ids.append(str(problem.id))
    return archived_ids


async def batch_update_problems(
    db: AsyncSession,
    *,
    course: Course,
    problem_ids: Sequence[uuid.UUID],
    fields_set: set[str],
    content_node_id: uuid.UUID | None = None,
    source_priority: str | None = None,
    source_label: str | None = None,
) -> dict[str, Any]:
    """批量更新课程内活跃练习题的章节归属、来源优先级与出处标签（不提交事务）。"""
    raw_ids = list(problem_ids)
    if not raw_ids or len(raw_ids) > 200:
        raise ValidationError("problem_ids must contain between 1 and 200 items.")
    unique_ids = list(dict.fromkeys(raw_ids))

    updatable_fields = fields_set & {"content_node_id", "source_priority", "source_label"}
    if not updatable_fields:
        raise ValidationError(
            "At least one of content_node_id, source_priority, or source_label must be provided."
        )

    if "source_priority" in fields_set and source_priority not in VALID_SOURCE_PRIORITIES:
        raise ValidationError(f"Invalid source_priority '{source_priority}'.")

    if "content_node_id" in fields_set and content_node_id is not None:
        node_result = await db.execute(
            select(CourseContentTree.id).where(
                CourseContentTree.id == content_node_id,
                CourseContentTree.course_id == course.id,
                CourseContentTree.retired_at.is_(None),
            )
        )
        if node_result.scalar_one_or_none() is None:
            raise ValidationError("Target content_node_id does not belong to this course.")

    cleaned_label = normalize_source_label(source_label) if "source_label" in fields_set else None

    result = await db.execute(
        select(PracticeProblem).where(
            PracticeProblem.course_id == course.id,
            PracticeProblem.id.in_(unique_ids),
            PracticeProblem.is_archived.is_(False),
            PracticeProblem.is_diagnostic.is_(False),
        )
    )
    by_id = {problem.id: problem for problem in result.scalars().all()}

    updated_ids: list[str] = []
    for pid in unique_ids:
        problem = by_id.get(pid)
        if problem is None:
            continue

        meta = dict(problem.problem_metadata or {})
        if "content_node_id" in fields_set:
            if content_node_id is None:
                problem.content_node_id = None
                meta["chapter_assignment_source"] = "auto"
            else:
                problem.content_node_id = content_node_id
                meta["chapter_assignment_source"] = "manual"

        if "source_priority" in fields_set:
            meta["source_priority"] = source_priority

        if "source_label" in fields_set:
            if cleaned_label:
                meta["source_label"] = cleaned_label
            else:
                meta.pop("source_label", None)

        problem.problem_metadata = meta
        if getattr(problem, "source_owner", None) == "ai":
            problem.source_owner = "ai+user_edited"
        updated_ids.append(str(pid))

    if "source_label" in fields_set and cleaned_label and updated_ids:
        register_course_source_label(course, cleaned_label)

    return {
        "updated_count": len(updated_ids),
        "updated_ids": updated_ids,
        "skipped_count": len(unique_ids) - len(updated_ids),
    }


async def update_problem_fields(
    db: AsyncSession,
    problem: PracticeProblem,
    *,
    fields_set: set[str],
    payload: ProblemUpdateRequest,
) -> PracticeProblem:
    """校验并应用单题编辑字段（不提交事务，交由路由统一 commit 与 refresh）。"""
    if "question" in fields_set:
        cleaned_question = (payload.question or "").strip()
        if not cleaned_question:
            raise ValidationError("Question text cannot be empty.")
        problem.question = cleaned_question

    if "explanation" in fields_set:
        cleaned_explanation = payload.explanation.strip() if payload.explanation is not None else ""
        meta = dict(problem.problem_metadata or {})
        if cleaned_explanation:
            problem.explanation = cleaned_explanation
            meta["explanation_source"] = "provided"
        else:
            problem.explanation = None
            meta.pop("explanation_source", None)
        problem.problem_metadata = meta

    if "difficulty_layer" in fields_set:
        if payload.difficulty_layer is None:
            raise ValidationError("difficulty_layer cannot be null.")
        problem.difficulty_layer = payload.difficulty_layer

    if "source_priority" in fields_set:
        if payload.source_priority not in VALID_SOURCE_PRIORITIES:
            raise ValidationError(f"Invalid source_priority '{payload.source_priority}'.")
        meta = dict(problem.problem_metadata or {})
        meta["source_priority"] = payload.source_priority
        problem.problem_metadata = meta

    if "source_label" in fields_set:
        cleaned_label = normalize_source_label(payload.source_label)
        meta = dict(problem.problem_metadata or {})
        if cleaned_label:
            meta["source_label"] = cleaned_label
        else:
            meta.pop("source_label", None)
        problem.problem_metadata = meta

    if "knowledge_points" in fields_set:
        raw_kps = payload.knowledge_points or []
        cleaned_kps: list[str] = []
        seen_kps: set[str] = set()
        for kp in raw_kps:
            text = str(kp or "").strip()
            if text and text.lower() not in seen_kps:
                seen_kps.add(text.lower())
                cleaned_kps.append(text)
        problem.knowledge_points = cleaned_kps or None

    if "content_node_id" in fields_set:
        meta = dict(problem.problem_metadata or {})
        if payload.content_node_id is None:
            problem.content_node_id = None
            meta["chapter_assignment_source"] = "auto"
        else:
            node_result = await db.execute(
                select(CourseContentTree.id).where(
                    CourseContentTree.id == payload.content_node_id,
                    CourseContentTree.course_id == problem.course_id,
                    CourseContentTree.retired_at.is_(None),
                )
            )
            if node_result.scalar_one_or_none() is None:
                raise ValidationError("Target content_node_id does not belong to this course.")
            problem.content_node_id = payload.content_node_id
            meta["chapter_assignment_source"] = "manual"
        problem.problem_metadata = meta

    if "options" in fields_set or "correct_answer" in fields_set:
        qtype = problem.question_type
        final_options = (
            normalize_question_options(payload.options)
            if "options" in fields_set
            else normalize_question_options(problem.options)
        )
        final_answer = (
            (payload.correct_answer.strip() if payload.correct_answer is not None else None)
            if "correct_answer" in fields_set
            else (problem.correct_answer.strip() if problem.correct_answer is not None else None)
        )

        if "correct_answer" in fields_set and qtype != "coding" and not final_answer:
            raise ValidationError("Correct answer cannot be empty for this question type.")

        if qtype == "mc":
            if not final_options or len(final_options) < 2:
                raise ValidationError("Multiple-choice questions require at least 2 options.")
            normalized_mc = normalize_mc_answer(final_answer, final_options)
            if not normalized_mc or normalized_mc not in final_options:
                raise ValidationError("Correct answer must match one of the available option keys.")
            final_answer = normalized_mc
        elif qtype == "select_all":
            if not final_options or len(final_options) < 2:
                raise ValidationError("Select-all questions require at least 2 options.")
            if not final_answer:
                raise ValidationError("Select-all questions require at least one correct option.")
            raw_parts = [part.strip() for part in re.split(r"[,/;|]", final_answer) if part.strip()]
            key_lookup = {key.lower(): key for key in final_options}
            resolved_keys: list[str] = []
            seen_keys: set[str] = set()
            for part in raw_parts:
                matched = key_lookup.get(part.lower())
                if not matched:
                    raise ValidationError(f"Unknown option key '{part}' in correct_answer.")
                if matched in seen_keys:
                    raise ValidationError(f"Duplicate option key '{matched}' in correct_answer.")
                seen_keys.add(matched)
                resolved_keys.append(matched)
            if not resolved_keys:
                raise ValidationError("Select-all questions require at least one correct option.")
            final_answer = ",".join(resolved_keys)
            if len(resolved_keys) == 1:
                problem.question_type = "mc"
                qtype = "mc"
        elif qtype in {"tf", "true_false"}:
            if "correct_answer" in fields_set:
                normalized_tf = normalize_tf_answer(final_answer)
                if normalized_tf not in {"True", "False"}:
                    raise ValidationError("True/false answer must be 'True' or 'False'.")
                final_answer = normalized_tf
        elif (
            "correct_answer" in fields_set
            and qtype in {"short_answer", "fill_blank"}
            and isinstance(problem.problem_metadata, dict)
            and problem.problem_metadata.get("answer_type") == "number"
        ):
            if not final_answer or parse_numeric_answer(final_answer) is None:
                raise ValidationError("Numeric question requires a valid numeric correct_answer.")

        if "options" in fields_set:
            problem.options = final_options
        if "correct_answer" in fields_set or qtype in {"mc", "select_all"}:
            problem.correct_answer = final_answer
        if "correct_answer" in fields_set:
            meta = dict(problem.problem_metadata or {})
            if final_answer:
                meta["answer_source"] = "provided"
            else:
                meta.pop("answer_source", None)
            problem.problem_metadata = meta

    if getattr(problem, "source_owner", None) == "ai":
        problem.source_owner = "ai+user_edited"

    return problem
