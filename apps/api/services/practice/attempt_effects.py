"""v0.28.0 P2-1 答题后共享副作用收口服务。

统一收口普通练习提交（``quiz_submission.py``）与模拟考交卷（``exam_service.py``）的答题后落库流水线，
并严格保证在 ``db.add(practice_result)`` 之前只读判定 ``classify_problem_evidence_mode``，
防止 SQLAlchemy autoflush 将刚新增的结果行提前冲刷进 DB 污染 ``fresh/repeat/degraded`` 判定。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from models.ingestion import WrongAnswer
from models.practice import PracticeProblem, PracticeResult
from services.loom_mastery import (
    classify_problem_evidence_mode,
    extract_problem_concept_names,
    record_problem_concept_evidence,
)
from services.practice.source_policy import promote_staging_problem_if_needed

logger = logging.getLogger(__name__)


_UNSET = object()


async def apply_problem_attempt_effects(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem: PracticeProblem,
    user_answer: str,
    is_correct: bool,
    practice_result: PracticeResult | None = None,
    error_category: str | None = None,
    error_detail: dict[str, Any] | None = None,
    agent_name: str = "quiz_router",
    emit_analytics: bool = True,
    is_owner: bool = True,
    effective_course_id: uuid.UUID | None | object = _UNSET,
    problem_set_id: uuid.UUID | None = None,
) -> tuple[WrongAnswer | None, list[str]]:
    """执行主用户单题作答后的统一副作用并返回 ``(wrong_answer, warnings)``。

    调用方负责在外部 ``await db.commit()`` 或 ``await db.flush()``。
    """
    warnings: list[str] = []
    resolved_course_id: uuid.UUID | None = (
        problem.course_id if effective_course_id is _UNSET else effective_course_id  # type: ignore[assignment]
    )
    resolved_set_id: uuid.UUID | None = problem_set_id or problem.problem_set_id
    kp_list = extract_problem_concept_names(problem.knowledge_points)

    # 必须在 db.add(practice_result) / db.add(wa) / update_quiz_result 之前只读判定证据模式
    # 仅课程上下文需要判定概念证据模式，独立题目集上下文直接用 "fresh"
    concept_evidence_mode = (
        await classify_problem_evidence_mode(
            db, user_id=user_id, problem=problem, course_id=resolved_course_id
        )
        if (resolved_course_id is not None and kp_list)
        else "fresh"
    )

    if practice_result is not None:
        db.add(practice_result)

    # D15: 仅作者本人首答时将 AI 草稿题升格为 in_bank，避免非作者学习公开题集/公开课时篡改作者题库
    if is_owner:
        promote_staging_problem_if_needed(problem)

    wa: WrongAnswer | None = None
    if not is_correct:
        wa = WrongAnswer(
            user_id=user_id,
            problem_id=problem.id,
            course_id=resolved_course_id,
            problem_set_id=resolved_set_id,
            user_answer=user_answer,
            correct_answer=problem.correct_answer,
            explanation=problem.explanation,
            error_category=error_category,
            error_detail=error_detail if error_category else None,
            knowledge_points=problem.knowledge_points,
        )
        db.add(wa)

    from database import safe_nested_transaction

    # 仅在存在主写操作时先 flush 确保 SQLite 外层事务已激活，再对 best-effort 副作用启用 SAVEPOINT
    has_primary_write = isinstance(db, AsyncSession) and bool(db.new or db.dirty or db.deleted)
    if has_primary_write:
        await db.flush()

    try:
        from services.practice.problem_repo import resolve_effective_content_node_id
        from services.progress.tracker import apply_problem_fsrs_review, update_quiz_result

        if has_primary_write:
            async with safe_nested_transaction(db):
                if resolved_course_id is not None:
                    effective_node_id = await resolve_effective_content_node_id(
                        db, resolved_course_id, problem
                    )
                    await update_quiz_result(
                        db,
                        user_id,
                        resolved_course_id,
                        effective_node_id,
                        is_correct=is_correct,
                        error_category=error_category,
                        problem_id=problem.id,
                        problem_set_id=resolved_set_id,
                    )
                else:
                    # P6: 工坊独立刷题静默写入题目级 FSRS（course_id=NULL），不触碰课程级 LearningProgress
                    await apply_problem_fsrs_review(
                        db,
                        user_id,
                        None,
                        problem.id,
                        is_correct=is_correct,
                        problem_set_id=resolved_set_id,
                    )
        else:
            if resolved_course_id is not None:
                effective_node_id = await resolve_effective_content_node_id(
                    db, resolved_course_id, problem
                )
                await update_quiz_result(
                    db,
                    user_id,
                    resolved_course_id,
                    effective_node_id,
                    is_correct=is_correct,
                    error_category=error_category,
                    problem_id=problem.id,
                    problem_set_id=resolved_set_id,
                )
            else:
                await apply_problem_fsrs_review(
                    db,
                    user_id,
                    None,
                    problem.id,
                    is_correct=is_correct,
                    problem_set_id=resolved_set_id,
                )
    except (SQLAlchemyError, ValueError, TypeError):
        if not has_primary_write and isinstance(db, AsyncSession):
            await db.rollback()
        logger.exception("Progress update failed (best-effort) for problem %s", problem.id)
        warnings.append("progress_update_failed")

    if resolved_course_id is not None and kp_list:
        try:
            if has_primary_write:
                async with safe_nested_transaction(db):
                    await record_problem_concept_evidence(
                        db,
                        user_id=user_id,
                        problem=problem,
                        is_correct=is_correct,
                        evidence_mode=concept_evidence_mode,
                        course_id=resolved_course_id,
                    )
            else:
                await record_problem_concept_evidence(
                    db,
                    user_id=user_id,
                    problem=problem,
                    is_correct=is_correct,
                    evidence_mode=concept_evidence_mode,
                    course_id=resolved_course_id,
                )
        except (SQLAlchemyError, ValueError, KeyError, TypeError):
            if not has_primary_write and isinstance(db, AsyncSession):
                await db.rollback()
            logger.exception("Concept mastery update failed for problem %s", problem.id)
            warnings.append("concept_mastery_update_failed")

    if emit_analytics and resolved_course_id is not None:
        try:
            from services.analytics.events import emit_quiz_answered

            if has_primary_write:
                async with safe_nested_transaction(db):
                    await emit_quiz_answered(
                        db,
                        user_id=user_id,
                        course_id=resolved_course_id,
                        quiz_id=str(problem.id),
                        score=1.0 if is_correct else 0.0,
                        correct=is_correct,
                        agent_name=agent_name,
                        answers={"user_answer": user_answer, "error_category": error_category},
                    )
            else:
                await emit_quiz_answered(
                    db,
                    user_id=user_id,
                    course_id=resolved_course_id,
                    quiz_id=str(problem.id),
                    score=1.0 if is_correct else 0.0,
                    correct=is_correct,
                    agent_name=agent_name,
                    answers={"user_answer": user_answer, "error_category": error_category},
                )
        except (SQLAlchemyError, ValueError, TypeError):
            if not has_primary_write and isinstance(db, AsyncSession):
                await db.rollback()
            logger.exception("Learning event emission failed (best-effort) for problem %s", problem.id)
            warnings.append("analytics_event_failed")

    return wa, warnings
