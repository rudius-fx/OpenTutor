"""Quiz submission endpoints: submit answers, list problems, mastery history."""

import logging
import uuid

logger = logging.getLogger(__name__)

from typing import Literal
from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session, get_db
from libs.exceptions import AppError, ConflictError, LLMUnavailableError, NotFoundError, PermissionDeniedError, ValidationError
from models.practice import PracticeProblem, PracticeResult
from models.problem_srs import ProblemSRS
from models.quiz_round import QuizRound, QuizRoundItem
from models.user import User
from schemas.quiz import (
    AnswerResponse,
    BatchArchiveRequest,
    GenerateExplanationRequest,
    GenerateExplanationResponse,
    MasterySnapshotResponse,
    ProblemCodeResponse,
    ProblemDetailResponse,
    ProblemResponse,
    ProblemSrsActionRequest,
    ProblemSrsActionResponse,
    ProblemUpdateRequest,
    QuizRoundProgressResponse,
    ResolveProblemResponse,
    SubmitAnswerRequest,
    UpdateCoverageRequest,
    UpdateCoverageResponse,
)
from services.auth.dependency import get_current_user
from services.auth.guest import is_guest_user
from services.auth.roles import require_non_guest
from services.course_access import can_read_course, get_course_for_read_or_404, get_course_or_404
from services.practice.explanation_service import (
    DEFAULT_EXPLANATION_TIMEOUT_SECONDS,
    apply_cached_explanation,
    ensure_problem_explanation,
    generate_explanation_text,
)
from services.practice.grading import grade_problem_answer
from services.practice.problem_codes import (
    compute_problem_content_hash,
    ensure_problem_code,
    grade_with_execution_evidence,
    infer_coding_language,
    resolve_problem_by_code,
)
from services.practice.question_types import get_question_type_spec
from services.practice.note_coverage import set_problem_coverage_status
from services.practice.problem_repo import (
    archive_problem,
    batch_archive_problems as batch_archive_problems_repo,
    get_owned_problem_or_404,
    get_problem_for_read_or_404,
    get_problem_with_scope_for_read_or_404,
    list_active_problems,
    update_problem_fields,
)
from services.practice.quiz_rounds import (
    apply_round_item_answer,
    expire_stale_rounds,
    reconcile_rounds_after_problem_archive,
    validate_round_submission,
)
from services.practice.source_policy import (
    promote_staging_problem_if_needed,
    register_course_source_label,
)
from services.practice.srs_actions import apply_problem_srs_action

router = APIRouter()


@router.post(
    "/problems/batch-archive",
    summary="Batch archive practice problems",
    description="Soft-archive multiple practice problems owned by the current user.",
)
async def batch_archive_problems(
    body: BatchArchiveRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    archived_ids = await batch_archive_problems_repo(
        db,
        user_id=user.id,
        problem_ids=body.problem_ids,
    )
    if archived_ids:
        await reconcile_rounds_after_problem_archive(
            db,
            user_id=user.id,
            archived_problem_ids=[uuid.UUID(pid) for pid in archived_ids],
        )
    await db.commit()
    return {
        "archived_count": len(archived_ids),
        "problem_ids": archived_ids,
    }


async def _load_suspended_problem_ids(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem_ids: list[uuid.UUID],
) -> set[uuid.UUID]:
    if not problem_ids:
        return set()
    rows = (
        await db.execute(
            select(ProblemSRS.problem_id).where(
                ProblemSRS.user_id == user_id,
                ProblemSRS.problem_id.in_(problem_ids),
                ProblemSRS.review_suspended.is_(True),
            )
        )
    ).scalars().all()
    return set(rows)


async def _resolve_effective_course_id(
    db: AsyncSession,
    *,
    problem: PracticeProblem,
    course,
    user: User,
    context: Literal["course", "problem_set"] | None,
    explicit_course_id: uuid.UUID | None,
    allow_hidden: bool = False,
) -> uuid.UUID | None:
    """统一解析单题交互的有效课程上下文并严检挂载归属，杜绝跨课污染。"""
    from services.practice.problem_repo import course_visible_problem_filter

    if context == "problem_set":
        return None
    if explicit_course_id is not None:
        await get_course_for_read_or_404(db, explicit_course_id, user=user)
        in_course = (
            await db.execute(
                select(PracticeProblem.id).where(
                    PracticeProblem.id == problem.id,
                    course_visible_problem_filter(explicit_course_id, include_hidden=allow_hidden),
                )
            )
        ).scalar_one_or_none()
        if in_course is None:
            raise NotFoundError("Problem", problem.id)
        return explicit_course_id
    if problem.course_id is not None and course is not None and can_read_course(course, user):
        in_course = (
            await db.execute(
                select(PracticeProblem.id).where(
                    PracticeProblem.id == problem.id,
                    course_visible_problem_filter(problem.course_id, include_hidden=allow_hidden),
                )
            )
        ).scalar_one_or_none()
        if in_course is not None:
            return problem.course_id
    return None


def _resolve_authoritative_problem_set_id(
    problem: PracticeProblem,
    explicit_problem_set_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """以题目真实 problem_set_id 为权威值，禁止客户端伪造不匹配的 problem_set_id 污染统计。"""
    if problem.problem_set_id is not None:
        if explicit_problem_set_id is not None and explicit_problem_set_id != problem.problem_set_id:
            raise ValidationError("problem_set_id does not match the target problem.")
        return problem.problem_set_id
    return explicit_problem_set_id


async def _assert_not_in_active_exam_d23(
    db: AsyncSession,
    *,
    user: User,
    problem_id: uuid.UUID,
) -> None:
    """D23 考中防泄题：非访客用户当前存在包含该题且未超宽限期的进行中模拟考时，禁止读取答案/解析。"""
    if is_guest_user(user):
        return
    from datetime import datetime, timedelta, timezone
    from libs.datetime_utils import as_utc
    from libs.exceptions import ConflictError
    from models.quiz_round import QuizRound, QuizRoundItem
    from services.practice.exam_service import EXAM_GRACE_SECONDS

    rounds = (
        await db.execute(
            select(QuizRound)
            .join(QuizRoundItem, QuizRoundItem.round_id == QuizRound.id)
            .where(
                QuizRound.user_id == user.id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
                QuizRoundItem.problem_id == problem_id,
            )
        )
    ).scalars().all()
    if not rounds:
        return
    now_utc = datetime.now(timezone.utc)
    for r in rounds:
        if r.expires_at is None or (
            as_utc(r.expires_at) + timedelta(seconds=EXAM_GRACE_SECONDS) > now_utc
        ):
            raise ConflictError(
                "Cannot access problem answer or explanation while an exam containing this problem is in progress."
            )


@router.get(
    "/problems/{problem_id}",
    response_model=ProblemDetailResponse,
    summary="Get editable problem detail",
    description="Return full editable fields (including correct answer and explanation) for a single problem.",
)
async def get_problem_detail(
    problem_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    problem, _course, _ps = await get_problem_with_scope_for_read_or_404(
        db, problem_id, user=user, include_archived=False
    )
    await _assert_not_in_active_exam_d23(db, user=user, problem_id=problem.id)
    resp = ProblemDetailResponse.model_validate(problem)
    if not is_guest_user(user):
        suspended = await _load_suspended_problem_ids(db, user_id=user.id, problem_ids=[problem.id])
        resp.review_suspended = problem.id in suspended
    return resp


@router.patch(
    "/problems/{problem_id}",
    response_model=ProblemDetailResponse,
    summary="Update a practice problem",
    description="Edit question text, options, answer, explanation, difficulty, or chapter assignment.",
)
async def update_problem(
    problem_id: uuid.UUID,
    body: ProblemUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    problem = await get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)
    await update_problem_fields(
        db,
        problem,
        fields_set=body.model_fields_set,
        payload=body,
    )
    if "source_label" in body.model_fields_set and body.source_label and problem.course_id is not None:
        course = await get_course_or_404(db, problem.course_id, user_id=user.id)
        register_course_source_label(course, body.source_label)
    await db.commit()
    await db.refresh(problem)
    resp = ProblemDetailResponse.model_validate(problem)
    suspended = await _load_suspended_problem_ids(db, user_id=user.id, problem_ids=[problem.id])
    resp.review_suspended = problem.id in suspended
    return resp


@router.delete(
    "/problems/{problem_id}",
    summary="Archive a practice problem",
    description="Soft-archive a single practice problem (idempotent).",
)
async def delete_problem(
    problem_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    problem = await get_owned_problem_or_404(db, problem_id, user.id, include_archived=True)
    if archive_problem(problem):
        from services.problem_sets.service import cascade_after_problems_removed

        await cascade_after_problems_removed(db, [problem])
        await reconcile_rounds_after_problem_archive(
            db,
            user_id=user.id,
            archived_problem_ids=[problem.id],
        )
        await db.commit()
    return {"archived": True, "problem_id": str(problem.id)}


@router.post(
    "/problems/{problem_id}/explanation",
    response_model=GenerateExplanationResponse,
    summary="Get or generate cached problem explanation",
    description="Return existing explanation if cached, or generate once via LLM and persist it.",
)
async def generate_problem_explanation(
    problem_id: uuid.UUID,
    body: GenerateExplanationRequest | None = None,
    user: User = Depends(require_non_guest),
    db: AsyncSession = Depends(get_db),
):
    force = bool(body.force) if body is not None else False
    problem, course, problem_set = await get_problem_with_scope_for_read_or_404(
        db, problem_id, user=user, include_archived=False
    )
    await _assert_not_in_active_exam_d23(db, user=user, problem_id=problem.id)
    is_owner = (
        (problem_set is not None and problem_set.owner_id == user.id)
        or (course is not None and course.user_id == user.id)
    )
    if is_owner:
        outcome = await ensure_problem_explanation(db, problem, force=force)
        if not outcome.cached:
            await db.commit()
        return GenerateExplanationResponse(
            problem_id=problem.id,
            explanation=outcome.explanation,
            cached=outcome.cached,
            source=outcome.source,  # type: ignore[arg-type]
        )

    existing = (problem.explanation or "").strip()
    if existing:
        meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
        src = "ai_cached" if meta.get("explanation_source") == "ai_cached" else "provided"
        return GenerateExplanationResponse(
            problem_id=problem.id,
            explanation=existing,
            cached=True,
            source=src,  # type: ignore[arg-type]
        )
    generated = await generate_explanation_text(
        db, problem, timeout_seconds=DEFAULT_EXPLANATION_TIMEOUT_SECONDS
    )
    return GenerateExplanationResponse(
        problem_id=problem.id,
        explanation=generated,
        cached=False,
        source="ai_cached",
    )


@router.patch(
    "/problems/{problem_id}/coverage",
    response_model=UpdateCoverageResponse,
    summary="Confirm note coverage decision",
    description="Mark an imported problem as out_of_scope, missing_note, or covered.",
)
async def update_problem_coverage(
    problem_id: uuid.UUID,
    body: UpdateCoverageRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    problem = await get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)
    updated = set_problem_coverage_status(problem, status=body.status, note=body.note)
    await db.commit()
    return UpdateCoverageResponse(problem_id=problem.id, note_coverage=updated)


@router.post(
    "/problems/{problem_id}/srs-action",
    response_model=ProblemSrsActionResponse,
    summary="Apply review exit action (easy / suspend / resume)",
    description="Push review interval with Easy rating, suspend problem from today's queue, or resume suspended review.",
)
async def problem_srs_action(
    problem_id: uuid.UUID,
    body: ProblemSrsActionRequest,
    user: User = Depends(require_non_guest),
    db: AsyncSession = Depends(get_db),
):
    problem, course, _ps = await get_problem_with_scope_for_read_or_404(
        db, problem_id, user=user, include_archived=False
    )
    effective_course_id = await _resolve_effective_course_id(
        db,
        problem=problem,
        course=course,
        user=user,
        context=body.context,
        explicit_course_id=body.course_id,
        allow_hidden=True,
    )
    effective_set_id = _resolve_authoritative_problem_set_id(problem, body.problem_set_id)
    outcome = await apply_problem_srs_action(
        db,
        user_id=user.id,
        problem=problem,
        action=body.action,
        effective_course_id=effective_course_id,
        problem_set_id=effective_set_id,
    )
    await db.commit()
    return ProblemSrsActionResponse(**outcome)


@router.post(
    "/problems/{problem_id}/code",
    response_model=ProblemCodeResponse,
    summary="Get or allocate short problem code for local coding CLI",
    description="Lazily allocate a non-enumerable code (e.g. CD-7K3M9X) for a coding problem.",
)
async def get_or_create_problem_code(
    problem_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot access local coding problem codes.")
    problem, course, problem_set = await get_problem_with_scope_for_read_or_404(
        db, problem_id, user=user, include_archived=False
    )
    await _assert_not_in_active_exam_d23(db, user=user, problem_id=problem.id)
    is_owner = (
        (problem_set is not None and problem_set.owner_id == user.id)
        or (course is not None and course.user_id == user.id)
    )
    code, created = await ensure_problem_code(
        db,
        user_id=user.id,
        problem=problem,
        allow_create=is_owner,
    )
    if created:
        await db.commit()
    return ProblemCodeResponse(problem_id=problem.id, code=code)


@router.get(
    "/resolve",
    response_model=ResolveProblemResponse,
    summary="Resolve a problem code for local coding CLI",
    description="Return problem statement, language, starter code, and version hash by short code without leaking reference answers.",
)
async def resolve_problem_code(
    code: str = Query(..., min_length=3, max_length=32),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot resolve local coding problem codes.")
    problem, course_name = await resolve_problem_by_code(db, user=user, raw_code=code)
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    raw_kps = problem.knowledge_points if isinstance(problem.knowledge_points, list) else []
    kps = [str(k).strip() for k in raw_kps if str(k or "").strip()]
    return ResolveProblemResponse(
        problem_id=problem.id,
        course_id=problem.course_id,
        problem_set_id=problem.problem_set_id,
        course_name=course_name,
        code=str(meta.get("problem_code") or code.strip().upper()),
        question_type=problem.question_type,
        question=problem.question,
        language=infer_coding_language(problem),
        starter_code=str(meta["starter_code"]) if meta.get("starter_code") else None,
        test_cases=meta.get("test_cases"),
        knowledge_points=kps,
        difficulty_layer=problem.difficulty_layer,
        source_version=int(problem.source_version or 1),
        content_hash=compute_problem_content_hash(problem),
    )


@router.get("/{course_id}", response_model=list[ProblemResponse], summary="List practice problems", description="Return paginated practice problems for a course, optionally scoped to a content node subtree, source category, or note coverage status.")
async def list_problems(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    unassigned_only: bool = Query(default=False),
    source: Literal["all", "imported", "ai_generated"] = Query(default="all"),
    coverage_status: Literal["all", "covered", "uncovered", "out_of_scope", "missing_note", "unchecked"] = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List user-facing practice problems for a course."""
    await get_course_for_read_or_404(db, course_id, user=user)
    problems = await list_active_problems(
        db,
        course_id,
        content_node_id=content_node_id,
        include_descendants=include_descendants,
        unassigned_only=unassigned_only,
        include_diagnostic=False,
        source_category=None if source == "all" else source,
        coverage_status=None if coverage_status == "all" else coverage_status,
        exclude_exam_only=True,
        user_id=None if is_guest_user(user) else user.id,
        limit=limit,
        offset=offset,
    )
    suspended_pids = (
        set()
        if is_guest_user(user)
        else await _load_suspended_problem_ids(
            db, user_id=user.id, problem_ids=[p.id for p in problems]
        )
    )
    from services.practice.problem_repo import (
        effective_problem_content_node_id,
        load_course_problem_bindings,
    )

    bindings = await load_course_problem_bindings(db, course_id, [p.id for p in problems])
    out: list[ProblemResponse] = []
    for p in problems:
        item = ProblemResponse.model_validate(p)
        item.content_node_id = effective_problem_content_node_id(course_id, p, bindings.get(p.id))
        item.review_suspended = p.id in suspended_pids
        out.append(item)
    return out


async def _auto_derive_diagnostic(wrong_answer_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Background task: auto-generate a diagnostic pair for a wrong answer."""
    from libs.exceptions import LLMUnavailableError
    from services.llm.context import bind_user_llm_context_by_id

    try:
        async with bind_user_llm_context_by_id(
            async_session,
            user_id,
            call_source="quiz_diagnostic",
        ) as llm_ctx:
            if llm_ctx.credential_source == "none":
                return
            async with async_session() as db:
                from models.ingestion import WrongAnswer
                from models.practice import PracticeProblem as PP
                result = await db.execute(
                    select(WrongAnswer, PP)
                    .join(PP, WrongAnswer.problem_id == PP.id)
                    .where(WrongAnswer.id == wrong_answer_id, WrongAnswer.user_id == user_id)
                )
                row = result.one_or_none()
                if not row:
                    return
                wa, problem = row
                # Skip if diagnostic pair already exists
                existing = await db.execute(
                    select(PP.id).where(PP.parent_problem_id == problem.id, PP.is_diagnostic == True)
                )
                if existing.scalar_one_or_none():
                    return
                if problem.is_diagnostic or (problem.difficulty_layer and problem.difficulty_layer < 2):
                    return

                from services.diagnosis.derive import derive_diagnostic
                await derive_diagnostic(db, wa, problem)
                await db.commit()
                logger.info("Auto-generated diagnostic pair for wrong answer %s", wrong_answer_id)
    except LLMUnavailableError:
        logger.debug("Auto-derive diagnostic skipped (LLM unavailable for user %s)", user_id)
    except (SQLAlchemyError, ValueError, KeyError, TypeError, RuntimeError):
        logger.exception("Auto-derive diagnostic failed (best-effort)")


async def _check_effective_review(
    problem_id: uuid.UUID, course_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """Background: if user previously got this problem wrong, record effective_review signal."""
    try:
        async with async_session() as db:
            prev_wrong = await db.execute(
                select(PracticeResult.id).where(
                    PracticeResult.problem_id == problem_id,
                    PracticeResult.user_id == user_id,
                    PracticeResult.is_correct == False,  # noqa: E712
                ).limit(1)
            )
            if prev_wrong.scalar_one_or_none() is None:
                return  # No prior wrong answer — not an improvement
            from services.block_decision.preference import record_block_event
            await record_block_event(db, user_id, course_id, "review", "effective_review")
            await db.commit()
            logger.info("Recorded effective_review signal for problem %s", problem_id)
    except (SQLAlchemyError, ValueError, ImportError):
        logger.exception("Effective review check failed (best-effort)")


async def _auto_detect_confusion(course_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Background task: detect confusion pairs from accumulated wrong answers."""
    try:
        async with async_session() as db:
            from services.loom_confusion import detect_confusion_pairs
            await detect_confusion_pairs(db, course_id, user_id, min_occurrences=1)
            await db.commit()
    except (SQLAlchemyError, ValueError, KeyError):
        logger.exception("Auto confusion detection failed (best-effort)")


@router.post("/submit", response_model=AnswerResponse, summary="Submit a quiz answer", description="Grade a practice answer, classify errors, and update mastery tracking.")
async def submit_answer(
    body: SubmitAnswerRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Submit an answer to a practice problem."""
    if is_guest_user(user):
        # 访客零 LLM、零管理员污染专用早返回分支（同时支持开放课程与 guest_public 独立题集）
        problem, _course, _ps = await get_problem_with_scope_for_read_or_404(
            db, body.problem_id, user=user, include_archived=False
        )
        if problem.is_diagnostic:
            raise NotFoundError(resource="problem", resource_id=str(body.problem_id))

        if body.round_id is not None:
            raise ValidationError("Guest accounts cannot submit answers to quiz rounds.")
        spec = get_question_type_spec(problem.question_type)
        if not spec.supports_auto_grading or spec.requires_llm_grading:
            raise ValidationError(
                "This question type requires AI or rubric grading and is not available in guest practice mode."
            )
        if spec.requires_reference_answer and not (problem.correct_answer or "").strip():
            raise ValidationError("This question has no reference answer and cannot be graded.")

        # 访客无状态零写入判分：不查/不写服务端 QuizRound 与 PracticeResult，记录由浏览器本地持久化
        grade_outcome = await grade_problem_answer(problem, body.user_answer, allow_llm=False)
        final_explanation = (problem.explanation or "").strip() or None
        return AnswerResponse(
            is_correct=grade_outcome.is_correct,
            correct_answer=problem.correct_answer,
            explanation=final_explanation,
            explanation_cached=True if final_explanation else None,
            grading_feedback=grade_outcome.feedback,
            result_score=grade_outcome.result_score,
            quality_score=grade_outcome.quality_score,
            judge_points=grade_outcome.judge_points,
            judge_mode=grade_outcome.judge_mode,
            warnings=list(grade_outcome.warnings),
        )

    problem, course, problem_set = await get_problem_with_scope_for_read_or_404(
        db, body.problem_id, user=user, include_archived=False
    )
    is_owner = (
        (problem_set is not None and problem_set.owner_id == user.id)
        or (course is not None and course.user_id == user.id)
    )
    effective_course_id = await _resolve_effective_course_id(
        db,
        problem=problem,
        course=course,
        user=user,
        context=body.context,
        explicit_course_id=body.course_id,
        allow_hidden=False,
    )
    effective_set_id = _resolve_authoritative_problem_set_id(problem, body.problem_set_id)

    spec = get_question_type_spec(problem.question_type)
    # An extended response needs a rubric; text equality is not a verdict.
    if not spec.supports_auto_grading:
        raise ValidationError(
            "Free-response questions require rubric-based grading, "
            "which is not supported yet."
        )

    # A missing answer key is a question defect, not evidence of learner error.
    # Coding has its own grading contract and may not require a reference.
    if spec.requires_reference_answer and not (problem.correct_answer or "").strip():
        raise ValidationError("This question has no reference answer and cannot be graded.")

    round_pair = None
    if body.round_id is not None:
        round_pair = await validate_round_submission(
            db,
            user_id=user.id,
            round_id=body.round_id,
            problem_id=problem.id,
        )

    drift_warnings: list[str] = []
    if body.problem_version is not None and int(problem.source_version or 1) != body.problem_version:
        drift_warnings.append("problem_version_drifted")
    elif body.content_hash is not None and compute_problem_content_hash(problem) != body.content_hash:
        drift_warnings.append("problem_version_drifted")

    # P5 并置判分：coding 题带本地执行证据时，判分阶段零 LLM 消耗；否则回退既有 LLM 判分
    if spec.canonical == "coding" and body.execution_evidence is not None:
        grade_outcome = grade_with_execution_evidence(body.execution_evidence)
    else:
        grade_outcome = await grade_problem_answer(problem, body.user_answer)
    is_correct = grade_outcome.is_correct
    warnings: list[str] = [*drift_warnings, *grade_outcome.warnings]

    pr = PracticeResult(
        problem_id=problem.id,
        user_id=user.id,
        user_answer=body.user_answer,
        is_correct=is_correct,
        result_score=grade_outcome.result_score,
        quality_score=grade_outcome.quality_score,
        judge_points=grade_outcome.judge_points,
        judge_mode=grade_outcome.judge_mode,
        ai_explanation=problem.explanation,
        difficulty_layer=problem.difficulty_layer,
        answer_time_ms=body.answer_time_ms,
    )

    is_manual_grade = grade_outcome.judge_mode == "manual"
    error_category = None
    classification = None
    if not is_correct and not is_manual_grade and problem.correct_answer:
        try:
            from services.diagnosis.classifier import classify_error
            classification = await classify_error(
                question=problem.question,
                correct_answer=problem.correct_answer,
                user_answer=body.user_answer,
                problem_metadata=problem.problem_metadata,
            )
            error_category = classification["category"]
            pr.error_category = error_category
        except Exception:
            logger.exception("Error classification failed (best-effort)")
            warnings.append("error_classification_failed")

    # v0.28.0 P2-1: 统一答题后副作用流水线（内部保证先只读判定 evidence_mode 再 db.add(pr)）
    # v0.38.0: manual 模式仅保存作答历史，绝不写入错题本、扣减掌握度或触发错题派生
    from services.loom_mastery import extract_problem_concept_names
    from services.practice.attempt_effects import apply_problem_attempt_effects

    kp_list = extract_problem_concept_names(problem.knowledge_points)
    wa = None
    if is_manual_grade:
        db.add(pr)
    else:
        wa, effect_warnings = await apply_problem_attempt_effects(
            db,
            user_id=user.id,
            problem=problem,
            user_answer=body.user_answer,
            is_correct=is_correct,
            practice_result=pr,
            error_category=error_category,
            error_detail=classification,
            agent_name="quiz_router",
            emit_analytics=True,
            is_owner=is_owner,
            effective_course_id=effective_course_id,
            problem_set_id=effective_set_id,
        )
        warnings.extend(effect_warnings)

    round_progress: QuizRoundProgressResponse | None = None
    if round_pair is not None:
        round_obj, round_item = round_pair
        progress_data = await apply_round_item_answer(
            db,
            round_obj=round_obj,
            item=round_item,
            user_answer=body.user_answer,
            is_correct=is_correct,
        )
        round_progress = QuizRoundProgressResponse(**progress_data)

    await db.commit()

    # Cache-Once 解析：主事务已提交释放 SQLite 写锁；若该题尚无持久化解析，则以短超时生成一次并独立短事务回写
    final_explanation = (problem.explanation or "").strip() or None
    explanation_cached: bool | None = True if final_explanation else None
    if not final_explanation:
        try:
            generated_explanation = await generate_explanation_text(
                db,
                problem,
                timeout_seconds=DEFAULT_EXPLANATION_TIMEOUT_SECONDS,
            )
            if is_owner:
                apply_cached_explanation(problem, generated_explanation)
            pr.ai_explanation = generated_explanation
            if wa is not None:
                wa.explanation = generated_explanation
            await db.commit()
            final_explanation = generated_explanation
            explanation_cached = False
        except (
            AppError,
            LLMUnavailableError,
            SQLAlchemyError,
            TimeoutError,
            RuntimeError,
            OSError,
            ValueError,
        ):
            if isinstance(db, AsyncSession):
                await db.rollback()
            logger.warning("Auto explanation generation failed (best-effort) for problem %s", problem.id)
            warnings.append("explanation_generation_failed")
        except Exception:
            if isinstance(db, AsyncSession):
                await db.rollback()
            logger.exception("Unexpected error during auto explanation generation for problem %s", problem.id)
            warnings.append("explanation_generation_failed")

    if is_owner and effective_course_id is not None and not is_correct and not is_manual_grade and wa:
        background_tasks.add_task(_auto_derive_diagnostic, wa.id, user.id)
        # Auto-detect confusion pairs from accumulated wrong answers (writes shared KnowledgeEdge)
        background_tasks.add_task(_auto_detect_confusion, effective_course_id, user.id)

    # Detect improvement: correct answer on a previously-wrong problem → effective_review signal
    if is_correct and effective_course_id is not None:
        background_tasks.add_task(
            _check_effective_review, problem.id, effective_course_id, user.id
        )

    # Check prerequisite gaps on wrong answers
    prerequisite_gaps = None
    if effective_course_id is not None and not is_correct and not is_manual_grade and kp_list:
        try:
            from services.loom_graph import check_prerequisite_gaps
            gaps = await check_prerequisite_gaps(
                db, user.id, effective_course_id,
                failed_concept_names=kp_list,
            )
            if gaps:
                prerequisite_gaps = gaps[:3]
        except (SQLAlchemyError, ValueError, KeyError):
            logger.exception("Prerequisite gap check failed (best-effort)")
            warnings.append("prerequisite_gap_check_failed")

    return AnswerResponse(
        is_correct=is_correct,
        correct_answer=problem.correct_answer,
        explanation=final_explanation,
        explanation_cached=explanation_cached,
        grading_feedback=grade_outcome.feedback,
        result_score=grade_outcome.result_score,
        quality_score=grade_outcome.quality_score,
        judge_points=grade_outcome.judge_points,
        judge_mode=grade_outcome.judge_mode,
        prerequisite_gaps=prerequisite_gaps,
        round_progress=round_progress,
        warnings=warnings,
    )


# -- Mastery history time-series endpoint --


@router.get("/{course_id}/mastery-history", response_model=list[MasterySnapshotResponse], summary="Get mastery history", description="Return mastery score time-series for analytics charts.")
async def mastery_history(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return mastery score time-series for analytics charts."""
    from models.mastery_snapshot import MasterySnapshot

    await get_course_for_read_or_404(db, course_id, user=user)

    query = (
        select(MasterySnapshot)
        .where(
            MasterySnapshot.user_id == user.id,
            MasterySnapshot.course_id == course_id,
        )
        .order_by(MasterySnapshot.recorded_at.desc())
        .limit(limit)
    )
    if content_node_id:
        query = query.where(MasterySnapshot.content_node_id == content_node_id)

    result = await db.execute(query)
    snapshots = result.scalars().all()

    return [
        MasterySnapshotResponse(
            mastery_score=s.mastery_score,
            gap_type=s.gap_type,
            content_node_id=str(s.content_node_id) if s.content_node_id else None,
            recorded_at=s.recorded_at,
        )
        for s in reversed(snapshots)
    ]
