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
from services.course_access import get_course_for_read_or_404, get_course_or_404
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
    if not is_guest_user(user):
        return await get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)

    problem = (
        await db.execute(
            select(PracticeProblem).where(
                PracticeProblem.id == problem_id,
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).scalar_one_or_none()
    if problem is None:
        raise NotFoundError(resource="problem", resource_id=str(problem_id))
    await get_course_for_read_or_404(db, problem.course_id, user=user)

    # 防泄题：若访客当前有进行中的模拟考且包含该题，隐藏答案与解析
    in_active_exam = (
        await db.execute(
            select(QuizRoundItem.id)
            .join(QuizRound, QuizRoundItem.round_id == QuizRound.id)
            .where(
                QuizRound.user_id == user.id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
                QuizRoundItem.problem_id == problem.id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    detail = ProblemDetailResponse.model_validate(problem)
    if in_active_exam is not None:
        return detail.model_copy(update={"correct_answer": None, "explanation": None})
    return detail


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
    if "source_label" in body.model_fields_set and body.source_label:
        course = await get_course_or_404(db, problem.course_id, user_id=user.id)
        register_course_source_label(course, body.source_label)
    await db.commit()
    await db.refresh(problem)
    return problem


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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    force = bool(body.force) if body is not None else False
    problem = await get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)
    outcome = await ensure_problem_explanation(db, problem, force=force)
    if not outcome.cached:
        await db.commit()
    return GenerateExplanationResponse(
        problem_id=problem.id,
        explanation=outcome.explanation,
        cached=outcome.cached,
        source=outcome.source,  # type: ignore[arg-type]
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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    problem = await get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)
    outcome = await apply_problem_srs_action(
        db,
        user_id=user.id,
        problem=problem,
        action=body.action,
    )
    await db.commit()
    return ProblemSrsActionResponse(**outcome)


@router.post(
    "/problems/{problem_id}/code",
    response_model=ProblemCodeResponse,
    summary="Get or allocate short problem code for local coding CLI",
    description="Lazily allocate a non-enumerable code (e.g. CD-7K3M9X) for a coding problem owned by the current user.",
)
async def get_or_create_problem_code(
    problem_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot access local coding problem codes.")
    problem = await get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)
    code, created = await ensure_problem_code(db, user_id=user.id, problem=problem)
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
    problem, course_name = await resolve_problem_by_code(db, user_id=user.id, raw_code=code)
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    raw_kps = problem.knowledge_points if isinstance(problem.knowledge_points, list) else []
    kps = [str(k).strip() for k in raw_kps if str(k or "").strip()]
    return ResolveProblemResponse(
        problem_id=problem.id,
        course_id=problem.course_id,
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
    await get_course_or_404(db, course_id, user_id=user.id)
    return await list_active_problems(
        db,
        course_id,
        content_node_id=content_node_id,
        include_descendants=include_descendants,
        unassigned_only=unassigned_only,
        include_diagnostic=False,
        source_category=None if source == "all" else source,
        coverage_status=None if coverage_status == "all" else coverage_status,
        exclude_exam_only=True,
        limit=limit,
        offset=offset,
    )


async def _auto_derive_diagnostic(wrong_answer_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Background task: auto-generate a diagnostic pair for a wrong answer."""
    try:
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
    except (SQLAlchemyError, ValueError, KeyError, TypeError):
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
        # 访客零 LLM、零管理员污染专用早返回分支
        problem = (
            await db.execute(
                select(PracticeProblem).where(
                    PracticeProblem.id == body.problem_id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        ).scalar_one_or_none()
        if problem is None:
            raise NotFoundError(resource="problem", resource_id=str(body.problem_id))
        await get_course_for_read_or_404(db, problem.course_id, user=user)

        if body.round_id is not None:
            raise ValidationError("Guest accounts cannot submit answers to quiz rounds.")
        spec = get_question_type_spec(problem.question_type)
        if not spec.supports_auto_grading or spec.requires_llm_grading:
            raise ValidationError(
                "This question type requires AI or rubric grading and is not available in guest practice mode."
            )
        if spec.requires_reference_answer and not (problem.correct_answer or "").strip():
            raise ValidationError("This question has no reference answer and cannot be graded.")

        # 考中防泄题：先收敛过期模拟考，再检查访客是否正在考包含此题的模拟考
        from services.practice.exam_service import EXAM_GRACE_SECONDS

        await expire_stale_rounds(
            db,
            user_id=user.id,
            course_id=problem.course_id,
            kind="exam",
            grace_seconds=EXAM_GRACE_SECONDS,
        )
        in_active_exam = (
            await db.execute(
                select(QuizRoundItem.id)
                .join(QuizRound, QuizRoundItem.round_id == QuizRound.id)
                .where(
                    QuizRound.user_id == user.id,
                    QuizRound.kind == "exam",
                    QuizRound.status == "in_progress",
                    QuizRoundItem.problem_id == problem.id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if in_active_exam is not None:
            raise ConflictError(
                "Cannot submit this problem in practice mode while an exam containing it is in progress."
            )

        grade_outcome = await grade_problem_answer(problem, body.user_answer, allow_llm=False)
        final_explanation = (problem.explanation or "").strip() or None
        db.add(
            PracticeResult(
                problem_id=problem.id,
                user_id=user.id,
                user_answer=body.user_answer,
                is_correct=grade_outcome.is_correct,
                result_score=grade_outcome.result_score,
                quality_score=grade_outcome.quality_score,
                judge_points=grade_outcome.judge_points,
                judge_mode=grade_outcome.judge_mode,
                ai_explanation=final_explanation,
                difficulty_layer=problem.difficulty_layer,
                answer_time_ms=body.answer_time_ms,
            )
        )
        await db.commit()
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

    problem = await get_owned_problem_or_404(db, body.problem_id, user.id, include_archived=False)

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

    error_category = None
    classification = None
    if not is_correct and problem.correct_answer:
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

    # M1c: 必须在 db.add(pr) / db.add(wa) / update_quiz_result 之前先只读判定证据模式，
    # 防止刚写入的新错题或新冷却时间污染本次 fresh/repeat/degraded 判定。
    from services.loom_mastery import (
        classify_problem_evidence_mode,
        extract_problem_concept_names,
        record_problem_concept_evidence,
    )

    kp_list = extract_problem_concept_names(problem.knowledge_points)
    concept_evidence_mode = (
        await classify_problem_evidence_mode(db, user_id=user.id, problem=problem)
        if kp_list
        else "fresh"
    )

    db.add(pr)
    # D15: AI 题首次作答后自动由 staging 升格为 in_bank
    promote_staging_problem_if_needed(problem)

    wa = None
    if not is_correct:
        from models.ingestion import WrongAnswer
        wa = WrongAnswer(
            user_id=user.id,
            problem_id=problem.id,
            course_id=problem.course_id,
            user_answer=body.user_answer,
            correct_answer=problem.correct_answer,
            explanation=problem.explanation,
            error_category=error_category,
            error_detail=classification if error_category else None,
            knowledge_points=problem.knowledge_points,
        )
        db.add(wa)

    try:
        from services.progress.tracker import update_quiz_result
        await update_quiz_result(
            db, user.id, problem.course_id, problem.content_node_id,
            is_correct=is_correct,
            error_category=error_category,
            problem_id=problem.id,
        )
    except (SQLAlchemyError, ValueError, TypeError):
        logger.exception("Progress update failed (best-effort)")
        warnings.append("progress_update_failed")

    # Update LOOM concept mastery via single writer (only primary concept advances schedule)
    if kp_list:
        try:
            await record_problem_concept_evidence(
                db,
                user_id=user.id,
                problem=problem,
                is_correct=is_correct,
                evidence_mode=concept_evidence_mode,
            )
        except (SQLAlchemyError, ValueError, KeyError, TypeError):
            logger.exception("Concept mastery update failed for problem %s", problem.id)
            warnings.append("concept_mastery_update_failed")

    # Emit analytics event before committing — single transaction for atomicity
    try:
        from services.analytics.events import emit_quiz_answered
        await emit_quiz_answered(
            db,
            user_id=user.id,
            course_id=problem.course_id,
            quiz_id=str(problem.id),
            score=1.0 if is_correct else 0.0,
            correct=is_correct,
            agent_name="quiz_router",
            answers={"user_answer": body.user_answer, "error_category": error_category},
        )
    except (SQLAlchemyError, ValueError, TypeError):
        logger.exception("Learning event emission failed (best-effort)")
        warnings.append("analytics_event_failed")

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
            logger.warning("Auto explanation generation failed (best-effort) for problem %s", problem.id)
            warnings.append("explanation_generation_failed")
        except Exception:
            logger.exception("Unexpected error during auto explanation generation for problem %s", problem.id)
            warnings.append("explanation_generation_failed")

    if not is_correct and wa:
        background_tasks.add_task(_auto_derive_diagnostic, wa.id, user.id)
        # Auto-detect confusion pairs from accumulated wrong answers
        background_tasks.add_task(_auto_detect_confusion, problem.course_id, user.id)

    # Detect improvement: correct answer on a previously-wrong problem → effective_review signal
    if is_correct:
        background_tasks.add_task(
            _check_effective_review, problem.id, problem.course_id, user.id
        )

    # Check prerequisite gaps on wrong answers
    prerequisite_gaps = None
    if not is_correct and kp_list:
        try:
            from services.loom_graph import check_prerequisite_gaps
            gaps = await check_prerequisite_gaps(
                db, user.id, problem.course_id,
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

    await get_course_or_404(db, course_id, user_id=user.id)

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
