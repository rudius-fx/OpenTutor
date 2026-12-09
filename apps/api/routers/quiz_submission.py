"""Quiz submission endpoints: submit answers, list problems, mastery history."""

import logging
import re
import uuid

logger = logging.getLogger(__name__)

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session, get_db
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem, PracticeResult
from models.user import User
from services.content.subtree import collect_subtree_nodes
from schemas.quiz import (
    AnswerResponse,
    BatchArchiveRequest,
    MasterySnapshotResponse,
    ProblemDetailResponse,
    ProblemResponse,
    ProblemUpdateRequest,
    SubmitAnswerRequest,
)
from services.practice.answers import grade_select_all_answer, grade_text_answer, parse_numeric_answer
from services.practice.annotation import (
    _normalize_mc_answer,
    _normalize_tf_answer,
    normalize_question_options,
)
from services.auth.dependency import get_current_user
from services.course_access import get_course_or_404
from sqlalchemy.exc import SQLAlchemyError

from libs.exceptions import NotFoundError, ValidationError

router = APIRouter()


async def _get_owned_problem_or_404(
    db: AsyncSession,
    problem_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    include_archived: bool = False,
) -> PracticeProblem:
    stmt = (
        select(PracticeProblem)
        .join(Course, PracticeProblem.course_id == Course.id)
        .where(
            PracticeProblem.id == problem_id,
            Course.user_id == user_id,
        )
    )
    if not include_archived:
        stmt = stmt.where(PracticeProblem.is_archived.is_(False))
    result = await db.execute(stmt)
    problem = result.scalar_one_or_none()
    if not problem:
        raise NotFoundError("Problem", problem_id)
    return problem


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
    result = await db.execute(
        select(PracticeProblem)
        .join(Course, PracticeProblem.course_id == Course.id)
        .where(
            PracticeProblem.id.in_(body.problem_ids),
            Course.user_id == user.id,
            PracticeProblem.is_archived.is_(False),
        )
    )
    problems = result.scalars().all()
    archived_ids: list[str] = []
    for problem in problems:
        problem.is_archived = True
        archived_ids.append(str(problem.id))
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
    return await _get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)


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
    problem = await _get_owned_problem_or_404(db, problem_id, user.id, include_archived=False)
    fields = body.model_fields_set

    if "question" in fields:
        cleaned_question = (body.question or "").strip()
        if not cleaned_question:
            raise ValidationError("Question text cannot be empty.")
        problem.question = cleaned_question

    if "explanation" in fields:
        problem.explanation = body.explanation.strip() if body.explanation is not None else None

    if "difficulty_layer" in fields:
        if body.difficulty_layer is None:
            raise ValidationError("difficulty_layer cannot be null.")
        problem.difficulty_layer = body.difficulty_layer

    if "content_node_id" in fields:
        if body.content_node_id is None:
            problem.content_node_id = None
        else:
            node_result = await db.execute(
                select(CourseContentTree.id).where(
                    CourseContentTree.id == body.content_node_id,
                    CourseContentTree.course_id == problem.course_id,
                )
            )
            if node_result.scalar_one_or_none() is None:
                raise ValidationError("Target content_node_id does not belong to this course.")
            problem.content_node_id = body.content_node_id

    if "options" in fields or "correct_answer" in fields:
        qtype = problem.question_type
        final_options = (
            normalize_question_options(body.options)
            if "options" in fields
            else normalize_question_options(problem.options)
        )
        final_answer = (
            (body.correct_answer.strip() if body.correct_answer is not None else None)
            if "correct_answer" in fields
            else (problem.correct_answer.strip() if problem.correct_answer is not None else None)
        )

        if "correct_answer" in fields and qtype != "coding" and not final_answer:
            raise ValidationError("Correct answer cannot be empty for this question type.")

        if qtype == "mc":
            if not final_options or len(final_options) < 2:
                raise ValidationError("Multiple-choice questions require at least 2 options.")
            normalized_mc = _normalize_mc_answer(final_answer, final_options)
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
        elif qtype in {"tf", "true_false"}:
            if "correct_answer" in fields:
                normalized_tf = _normalize_tf_answer(final_answer)
                if normalized_tf not in {"True", "False"}:
                    raise ValidationError("True/false answer must be 'True' or 'False'.")
                final_answer = normalized_tf
        elif (
            "correct_answer" in fields
            and qtype in {"short_answer", "fill_blank"}
            and isinstance(problem.problem_metadata, dict)
            and problem.problem_metadata.get("answer_type") == "number"
        ):
            if not final_answer or parse_numeric_answer(final_answer) is None:
                raise ValidationError("Numeric question requires a valid numeric correct_answer.")

        if "options" in fields:
            problem.options = final_options
        if "correct_answer" in fields or qtype in {"mc", "select_all"}:
            problem.correct_answer = final_answer

    if getattr(problem, "source_owner", None) == "ai":
        problem.source_owner = "ai+user_edited"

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
    problem = await _get_owned_problem_or_404(db, problem_id, user.id, include_archived=True)
    if not problem.is_archived:
        problem.is_archived = True
        await db.commit()
    return {"archived": True, "problem_id": str(problem.id)}


@router.get("/{course_id}", response_model=list[ProblemResponse], summary="List practice problems", description="Return paginated practice problems for a course, optionally scoped to a content node subtree.")
async def list_problems(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List user-facing practice problems for a course."""
    await get_course_or_404(db, course_id, user_id=user.id)

    stmt = (
        select(PracticeProblem)
        .where(PracticeProblem.course_id == course_id)
        .where(PracticeProblem.is_diagnostic.is_(False))
        .where(PracticeProblem.is_archived.is_(False))
    )

    if content_node_id is not None:
        subtree = await collect_subtree_nodes(db, course_id, content_node_id)
        if subtree is None:
            raise NotFoundError("Content node not found")
        if include_descendants:
            subtree_ids = [node.id for node in subtree]
            stmt = stmt.where(PracticeProblem.content_node_id.in_(subtree_ids))
        else:
            stmt = stmt.where(PracticeProblem.content_node_id == content_node_id)

    result = await db.execute(
        stmt.order_by(PracticeProblem.order_index)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all()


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
    result = await db.execute(
        select(PracticeProblem)
        .join(Course, PracticeProblem.course_id == Course.id)
        .where(
            PracticeProblem.id == body.problem_id,
            Course.user_id == user.id,
            PracticeProblem.is_archived.is_(False),
        )
    )
    problem = result.scalar_one_or_none()
    if not problem:
        raise NotFoundError("Problem", body.problem_id)

    # A missing answer key is a question defect, not evidence of learner error.
    # Coding has its own grading contract and may not require a reference.
    if problem.question_type != "coding" and not (problem.correct_answer or "").strip():
        raise ValidationError("This question has no reference answer and cannot be graded.")

    # An extended response needs a rubric; text equality is not a verdict.
    if problem.question_type == "free_response":
        raise ValidationError(
            "Free-response questions require rubric-based grading, "
            "which is not supported yet."
        )

    warnings: list[str] = []

    is_correct = False
    if problem.question_type == "coding":
        from services.diagnosis.coding_grader import grade_coding_answer

        # An unavailable verdict must abort before any learning records change.
        grading_result = await grade_coding_answer(
            question=problem.question,
            reference_answer=problem.correct_answer or "",
            user_code=body.user_answer,
        )
        is_correct = grading_result["is_correct"]
    elif problem.question_type == "select_all":
        is_correct = grade_select_all_answer(
            body.user_answer, problem.correct_answer or "",
            normalize_question_options(problem.options),
        )
    elif problem.correct_answer:
        is_correct = grade_text_answer(
            body.user_answer, problem.correct_answer,
            numeric=(
                problem.question_type in {"short_answer", "fill_blank"}
                and isinstance(problem.problem_metadata, dict)
                and problem.problem_metadata.get("answer_type") == "number"
            ),
        )

    pr = PracticeResult(
        problem_id=problem.id,
        user_id=user.id,
        user_answer=body.user_answer,
        is_correct=is_correct,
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
        except (ValueError, KeyError, TypeError, OSError):
            logger.exception("Error classification failed (best-effort)")
            warnings.append("error_classification_failed")

    db.add(pr)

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

    # Normalize knowledge_points to list[str] for consistent handling
    _kp = problem.knowledge_points
    kp_list: list[str] = (
        [str(x) for x in _kp] if isinstance(_kp, list)
        else [_kp] if isinstance(_kp, str)
        else []
    )

    # Update LOOM concept mastery for each knowledge point
    if kp_list:
        from services.loom_mastery import update_concept_mastery
        for kp in kp_list:
            try:
                await update_concept_mastery(db, user.id, str(kp), problem.course_id, correct=is_correct, question_type=problem.question_type)
            except (SQLAlchemyError, ValueError, KeyError):
                logger.exception("Concept mastery update failed for '%s'", kp)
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

    await db.commit()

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
        explanation=problem.explanation,
        prerequisite_gaps=prerequisite_gaps,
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
