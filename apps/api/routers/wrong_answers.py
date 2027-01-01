"""Wrong answer management API — v3 error review system.

Endpoints for listing wrong answers, retrying, and generating derived questions.
"""

import logging
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, func, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from libs.datetime_utils import utcnow
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem, PracticeResult
from models.user import User
from schemas.wrong_answer import (
    DeriveResponse,
    DiagnoseResponse,
    RetryRequest,
    RetryResponse,
    WrongAnswerResponse,
    WrongAnswerStatsResponse,
)
from services.auth.dependency import get_current_user
from services.content.subtree import resolve_allowed_node_ids
from services.course_access import get_course_for_read_or_404
from services.diagnosis.derive import derive_diagnostic
from services.practice.grading import grade_problem_answer
from libs.exceptions import NotFoundError, PermissionDeniedError

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Endpoints ──

@router.get("/{course_id}", response_model=list[WrongAnswerResponse])
async def list_wrong_answers(
    course_id: uuid.UUID,
    mastered: bool | None = None,
    error_category: str | None = None,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List wrong answers for a course, optionally filtered by chapter subtree."""
    await get_course_for_read_or_404(db, course_id, user=user)
    allowed_node_ids: set[uuid.UUID] | None = None
    if content_node_id is not None:
        allowed_node_ids = await resolve_allowed_node_ids(
            db,
            course_id,
            content_node_id,
            include_descendants=include_descendants,
        )
        if not allowed_node_ids:
            return []

    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        effective_problem_content_node_id,
        left_join_course_binding,
        load_course_problem_bindings,
    )

    query = left_join_course_binding(
        select(WrongAnswer, PracticeProblem).join(
            PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id
        ),
        course_id,
    ).where(
        WrongAnswer.user_id == user.id,
        course_visible_problem_filter(course_id, include_hidden=True),
        PracticeProblem.is_archived.is_(False),
    ).order_by(WrongAnswer.created_at.desc())

    if allowed_node_ids is not None:
        query = query.where(effective_content_node_expr(course_id).in_(list(allowed_node_ids)))
    if mastered is not None:
        query = query.where(WrongAnswer.mastered == mastered)
    if error_category:
        query = query.where(WrongAnswer.error_category == error_category)

    query = query.limit(limit).offset(offset)
    result = await db.execute(query)
    rows = result.all()
    bindings = await load_course_problem_bindings(db, course_id, [prob.id for _, prob in rows])

    return [
        WrongAnswerResponse(
            id=wa.id,
            problem_id=wa.problem_id,
            content_node_id=effective_problem_content_node_id(
                course_id, prob, bindings.get(prob.id)
            ),
            question=prob.question,
            question_type=prob.question_type,
            options=prob.options,
            user_answer=wa.user_answer,
            correct_answer=wa.correct_answer,
            explanation=wa.explanation,
            error_category=wa.error_category,
            diagnosis=wa.diagnosis,
            error_detail=wa.error_detail,
            knowledge_points=wa.knowledge_points,
            review_count=wa.review_count,
            mastered=wa.mastered,
            created_at=wa.created_at,
        )
        for wa, prob in rows
    ]


@router.post("/{wrong_answer_id}/retry", response_model=RetryResponse)
async def retry_wrong_answer(
    wrong_answer_id: uuid.UUID,
    body: RetryRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Retry a wrong answer. Uses unified grader and writes back PracticeResult + FSRS."""
    result = await db.execute(
        select(WrongAnswer, PracticeProblem)
        .join(PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id)
        .where(
            WrongAnswer.id == wrong_answer_id,
            WrongAnswer.user_id == user.id,
            PracticeProblem.is_archived.is_(False),
        )
    )
    row = result.one_or_none()
    if not row:
        raise NotFoundError("Wrong answer")

    wa, problem = row
    from services.practice.problem_repo import get_problem_with_scope_for_read_or_404

    problem, course, problem_set = await get_problem_with_scope_for_read_or_404(
        db, problem.id, user=user, include_archived=False
    )
    is_owner = (
        (problem_set is not None and problem_set.owner_id == user.id)
        or (course is not None and course.user_id == user.id)
    )
    grade_outcome = await grade_problem_answer(
        problem,
        body.user_answer,
        fallback_reference_answer=wa.correct_answer,
    )
    is_correct = grade_outcome.is_correct
    warnings: list[str] = list(grade_outcome.warnings)

    now = utcnow()
    final_answer = problem.correct_answer or wa.correct_answer
    final_explanation = problem.explanation or wa.explanation

    db.add(
        PracticeResult(
            problem_id=problem.id,
            user_id=user.id,
            user_answer=body.user_answer,
            is_correct=is_correct,
            result_score=grade_outcome.result_score,
            quality_score=grade_outcome.quality_score,
            judge_points=grade_outcome.judge_points,
            judge_mode=grade_outcome.judge_mode,
            ai_explanation=final_explanation,
            difficulty_layer=problem.difficulty_layer,
        )
    )
    from services.practice.source_policy import promote_staging_problem_if_needed

    if is_owner:
        promote_staging_problem_if_needed(problem)

    wa.review_count += 1
    wa.last_reviewed_at = now
    if is_correct:
        wa.mastered = True
        await db.execute(
            update(WrongAnswer)
            .where(
                WrongAnswer.user_id == user.id,
                WrongAnswer.problem_id == problem.id,
                WrongAnswer.mastered.is_(False),
            )
            .values(mastered=True, last_reviewed_at=now)
        )

    # 先 flush 主写操作确保 SQLite 外层事务已激活，再用 SAVEPOINT 保护 best-effort 副作用
    from database import safe_nested_transaction

    if isinstance(db, AsyncSession):
        await db.flush()

    # Best-effort 回写题目级 problem_srs（独立题集错题 wa.course_id is None 绝不触碰课程级 LearningProgress）
    resolved_set_id = problem.problem_set_id or wa.problem_set_id
    try:
        from services.practice.problem_repo import resolve_effective_content_node_id
        from services.progress.tracker import apply_problem_fsrs_review, update_quiz_result

        async with safe_nested_transaction(db):
            if wa.course_id is not None:
                effective_node_id = await resolve_effective_content_node_id(db, wa.course_id, problem)
                await update_quiz_result(
                    db,
                    user.id,
                    wa.course_id,
                    effective_node_id,
                    is_correct=is_correct,
                    problem_id=problem.id,
                    problem_set_id=resolved_set_id,
                )
            else:
                await apply_problem_fsrs_review(
                    db,
                    user.id,
                    None,
                    problem.id,
                    is_correct=is_correct,
                    now=now,
                    problem_set_id=resolved_set_id,
                )
    except (SQLAlchemyError, ValueError, TypeError):
        logger.exception("Wrong-answer retry progress/SRS update failed (best-effort)")
        warnings.append("progress_update_failed")

    # M1c §9.4: 错题重做收口喂给概念主轨（仅课程级错题触发）
    if wa.course_id is not None and problem.knowledge_points:
        try:
            from services.loom_mastery import record_problem_concept_evidence

            async with safe_nested_transaction(db):
                await record_problem_concept_evidence(
                    db,
                    user_id=user.id,
                    problem=problem,
                    is_correct=is_correct,
                    evidence_mode="repeat",
                    course_id=wa.course_id,
                    now=now,
                )
        except (SQLAlchemyError, ValueError, KeyError, TypeError):
            logger.exception("Wrong-answer retry concept mastery update failed (best-effort)")
            warnings.append("concept_mastery_update_failed")

    await db.commit()

    return RetryResponse(
        is_correct=is_correct,
        correct_answer=final_answer,
        explanation=final_explanation,
        warnings=warnings,
    )


@router.post("/{wrong_answer_id}/master")
async def mark_wrong_answer_mastered(
    wrong_answer_id: uuid.UUID,
    body: dict | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """将单条错题标记为已掌握或重新取消掌握（按 WrongAnswer.user_id 鉴权，兼容课程与独立题目集）。"""
    wa = (
        await db.execute(
            select(WrongAnswer).where(
                WrongAnswer.id == wrong_answer_id,
                WrongAnswer.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if wa is None:
        raise NotFoundError("Wrong answer")

    target_mastered = True
    if isinstance(body, dict) and "mastered" in body:
        target_mastered = bool(body["mastered"])

    now = utcnow()
    wa.mastered = target_mastered
    wa.last_reviewed_at = now
    if target_mastered:
        await db.execute(
            update(WrongAnswer)
            .where(
                WrongAnswer.user_id == user.id,
                WrongAnswer.problem_id == wa.problem_id,
                WrongAnswer.mastered.is_(False),
            )
            .values(mastered=True, last_reviewed_at=now)
        )
    await db.commit()
    return {"id": str(wa.id), "problem_id": str(wa.problem_id), "mastered": bool(wa.mastered)}


@router.post("/{wrong_answer_id}/derive", response_model=DeriveResponse)
async def derive_question(
    wrong_answer_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Generate a diagnostic pair: a simplified "clean" version of the wrong question."""
    result = await db.execute(
        select(WrongAnswer, PracticeProblem)
        .join(PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id)
        .where(
            WrongAnswer.id == wrong_answer_id,
            WrongAnswer.user_id == user.id,
            PracticeProblem.is_archived.is_(False),
        )
    )
    row = result.one_or_none()
    if not row:
        raise NotFoundError("Wrong answer")

    wa, problem = row
    from services.practice.problem_repo import get_problem_with_scope_for_read_or_404

    problem, course, problem_set = await get_problem_with_scope_for_read_or_404(
        db, problem.id, user=user, include_archived=False
    )
    is_owner = (
        (problem_set is not None and problem_set.owner_id == user.id)
        or (course is not None and course.user_id == user.id)
    )
    if not is_owner:
        raise PermissionDeniedError("Only the owner can generate derived problems.")

    # Check for existing diagnostic pair first
    existing_diag_result = await db.execute(
        select(PracticeProblem)
        .where(
            PracticeProblem.parent_problem_id == problem.id,
            PracticeProblem.is_diagnostic == True,
        )
        .order_by(PracticeProblem.created_at.desc())
    )
    for existing in existing_diag_result.scalars().all():
        metadata = existing.problem_metadata or {}
        if metadata.get("wrong_answer_id") == str(wa.id):
            return {
                "problem_id": str(existing.id),
                "original_problem_id": str(problem.id),
                "question": existing.question,
                "question_type": existing.question_type,
                "options": existing.options,
                "is_diagnostic": True,
                "simplifications_made": metadata.get("simplifications_made", []),
                "core_concept_preserved": metadata.get("core_concept_preserved", ""),
            }

    new_problem = await derive_diagnostic(db, wa, problem)
    await db.commit()
    await db.refresh(new_problem)

    return {
        "problem_id": str(new_problem.id),
        "original_problem_id": str(problem.id),
        "question": new_problem.question,
        "question_type": new_problem.question_type,
        "options": new_problem.options,
        "correct_answer": new_problem.correct_answer,
        "explanation": new_problem.explanation,
        "is_diagnostic": True,
        "simplifications_made": (new_problem.problem_metadata or {}).get("simplifications_made", []),
        "core_concept_preserved": (new_problem.problem_metadata or {}).get("core_concept_preserved", ""),
    }


@router.post("/{wrong_answer_id}/diagnose", response_model=DiagnoseResponse)
async def diagnose_from_pair(
    wrong_answer_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Diagnose error type from a completed diagnostic pair.

    VCE contrastive diagnosis matrix:
    - Both wrong → fundamental_gap
    - Clean right, original wrong → trap_vulnerability
    - Clean wrong, original right → carelessness
    - Both right → mastered
    """
    wa_result = await db.execute(
        select(WrongAnswer)
        .join(PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id)
        .where(
            WrongAnswer.id == wrong_answer_id,
            WrongAnswer.user_id == user.id,
            PracticeProblem.is_archived.is_(False),
        )
    )
    wa = wa_result.scalar_one_or_none()
    if not wa:
        raise NotFoundError("Wrong answer")
    from services.practice.problem_repo import get_problem_with_scope_for_read_or_404

    await get_problem_with_scope_for_read_or_404(db, wa.problem_id, user=user, include_archived=False)

    if wa.diagnosis:
        return {
            "diagnosis": wa.diagnosis,
            "original_correct": wa.mastered,
            "clean_correct": None,
            "interpretation": "Existing diagnosis reused.",
        }

    diag_rows = (
        await db.execute(
            select(PracticeProblem)
            .where(
                PracticeProblem.parent_problem_id == wa.problem_id,
                PracticeProblem.is_diagnostic == True,  # noqa: E712
            )
            .order_by(PracticeProblem.created_at.desc())
        )
    ).scalars().all()
    wa_id_str = str(wa.id)
    diag_problem = next(
        (
            p
            for p in diag_rows
            if isinstance(p.problem_metadata, dict)
            and str(p.problem_metadata.get("wrong_answer_id") or "") == wa_id_str
        ),
        diag_rows[0] if diag_rows else None,
    )
    if not diag_problem:
        raise NotFoundError("Diagnostic pair")

    from models.practice import PracticeResult

    original_correct = wa.mastered

    clean_result = await db.execute(
        select(PracticeResult).where(
            PracticeResult.problem_id == diag_problem.id,
            PracticeResult.user_id == user.id,
        ).order_by(PracticeResult.answered_at.desc()).limit(1)
    )
    clean_attempt = clean_result.scalar_one_or_none()
    if not clean_attempt:
        return {
            "status": "pending",
            "message": "Student has not attempted the diagnostic (clean) version yet.",
            "diagnostic_problem_id": str(diag_problem.id),
        }

    clean_correct = clean_attempt.is_correct

    if not clean_correct and not original_correct:
        diagnosis = "fundamental_gap"
    elif clean_correct and not original_correct:
        diagnosis = "trap_vulnerability"
    elif not clean_correct and original_correct:
        diagnosis = "carelessness"
    else:
        diagnosis = "mastered"

    wa.diagnosis = diagnosis
    wa.error_detail = {
        **(wa.error_detail or {}),
        "diagnosis": diagnosis,
        "original_correct": original_correct,
        "clean_correct": clean_correct,
        "diagnostic_problem_id": str(diag_problem.id),
    }
    await db.commit()

    return {
        "diagnosis": diagnosis,
        "original_correct": original_correct,
        "clean_correct": clean_correct,
        "interpretation": {
            "fundamental_gap": "Student cannot solve even the simplified version — core concept not understood.",
            "trap_vulnerability": "Student solves the clean version but fails the original — falls for traps/distractors.",
            "carelessness": "Student fails the simpler version but got the harder one — likely overthinking or careless.",
            "mastered": "Student now solves both versions — concept mastered.",
        }.get(diagnosis, ""),
    }


@router.get("/{course_id}/stats", response_model=WrongAnswerStatsResponse)
async def wrong_answer_stats(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get wrong answer statistics for a course (or chapter subtree)."""
    await get_course_for_read_or_404(db, course_id, user=user)
    allowed_node_ids: set[uuid.UUID] | None = None
    if content_node_id is not None:
        allowed_node_ids = await resolve_allowed_node_ids(
            db,
            course_id,
            content_node_id,
            include_descendants=include_descendants,
        )
        if not allowed_node_ids:
            return {
                "total": 0,
                "mastered": 0,
                "unmastered": 0,
                "by_category": {},
                "by_diagnosis": {},
            }

    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        left_join_course_binding,
    )

    base_filters = [
        WrongAnswer.user_id == user.id,
        course_visible_problem_filter(course_id, include_hidden=True),
        PracticeProblem.is_archived.is_(False),
    ]
    if allowed_node_ids is not None:
        base_filters.append(effective_content_node_expr(course_id).in_(list(allowed_node_ids)))

    total_result = await db.execute(
        left_join_course_binding(
            select(func.count(WrongAnswer.id)).join(
                PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id
            ),
            course_id,
        ).where(*base_filters)
    )
    total = total_result.scalar() or 0

    mastered_result = await db.execute(
        left_join_course_binding(
            select(func.count(WrongAnswer.id)).join(
                PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id
            ),
            course_id,
        ).where(*base_filters, WrongAnswer.mastered == True)
    )
    mastered = mastered_result.scalar() or 0

    category_result = await db.execute(
        left_join_course_binding(
            select(WrongAnswer.error_category, func.count(WrongAnswer.id)).join(
                PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id
            ),
            course_id,
        )
        .where(*base_filters)
        .group_by(WrongAnswer.error_category)
    )
    by_category = {cat or "uncategorized": count for cat, count in category_result.all()}

    diagnosis_result = await db.execute(
        left_join_course_binding(
            select(WrongAnswer.diagnosis, func.count(WrongAnswer.id)).join(
                PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id
            ),
            course_id,
        )
        .where(*base_filters, WrongAnswer.diagnosis.isnot(None))
        .group_by(WrongAnswer.diagnosis)
    )
    by_diagnosis = {diagnosis: count for diagnosis, count in diagnosis_result.all() if diagnosis}

    return {
        "total": total,
        "mastered": mastered,
        "unmastered": total - mastered,
        "by_category": by_category,
        "by_diagnosis": by_diagnosis,
    }
