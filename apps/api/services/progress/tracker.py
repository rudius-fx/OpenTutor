"""Learning progress tracker service.

Tracks progress at course -> chapter -> knowledge point granularity.
Updates mastery scores based on quiz results and study time.

The mastery model uses recent-answer weighting plus layer-based gap inference:
- Recent answers weighted higher than old ones (0.95^i decay)
- Wrong answers weighted 1.3x vs correct answers 1.0x (asymmetric)
- Gap type inferred from difficulty-layer progression
"""

import uuid
import logging
import inspect
from datetime import datetime, timezone

from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError, InvalidRequestError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from models.progress import LearningProgress
from models.practice import PracticeResult, PracticeProblem
from services.spaced_repetition.fsrs import FSRSCard, review_card
from services.learning_science.knowledge_tracer import (
    compute_mastery_adaptive,
    compute_mastery_from_sequence,
)

logger = logging.getLogger(__name__)

_DECAY_FACTOR = 0.95
_WRONG_WEIGHT = 1.3
_CORRECT_WEIGHT = 1.0
_RECENT_RESULTS_LIMIT = 20

from libs.datetime_utils import utcnow as _utcnow

# Backward-compat re-exports (moved to analytics.py)
from services.progress.analytics import get_course_progress, get_error_pattern_summary  # noqa: F401


async def get_or_create_progress(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = None,
) -> LearningProgress:
    """Get or create a progress entry for a content node."""
    query = select(LearningProgress).where(
        LearningProgress.user_id == user_id,
        LearningProgress.course_id == course_id,
    )
    if content_node_id:
        query = query.where(LearningProgress.content_node_id == content_node_id)
    else:
        query = query.where(LearningProgress.content_node_id.is_(None))

    result = await db.execute(query.limit(1))
    progress = result.scalars().first()
    if progress is not None:
        return progress

    progress = LearningProgress(
        user_id=user_id,
        course_id=course_id,
        content_node_id=content_node_id,
    )
    try:
        # Savepoint so a unique-constraint race does not roll back the caller's turn.
        async with db.begin_nested():
            add_result = db.add(progress)
            if inspect.isawaitable(add_result):
                await add_result
            await db.flush()
    except IntegrityError:
        try:
            db.expunge(progress)
        except InvalidRequestError:
            pass
        result = await db.execute(query.limit(1))
        existing = result.scalars().first()
        if existing is None:
            raise
        return existing

    return progress


async def update_study_time(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
    minutes: int,
) -> LearningProgress:
    """Record study time for a content node."""
    progress = await get_or_create_progress(db, user_id, course_id, content_node_id)
    progress.time_spent_minutes += minutes
    progress.last_studied_at = _utcnow()
    if progress.status == "not_started":
        progress.status = "in_progress"
    return progress


async def update_quiz_result(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
    is_correct: bool,
    error_category: str | None = None,
    problem_id: uuid.UUID | None = None,
    problem_set_id: uuid.UUID | None = None,
) -> LearningProgress:
    """Update progress based on quiz result.

    Uses weighted decay:
    - Recent results weighted higher (0.95^i decay)
    - Wrong answers weighted 1.3x vs correct 1.0x (asymmetric)
    - Gap type inferred from difficulty layer performance
    """
    progress = await get_or_create_progress(db, user_id, course_id, content_node_id)
    progress.quiz_attempts += 1
    if is_correct:
        progress.quiz_correct += 1

    # Mastery from two models: weighted decay + BKT probabilistic
    weighted_mastery = await _compute_weighted_mastery(db, user_id, course_id, content_node_id)
    bkt_mastery = await _compute_bkt_mastery(db, user_id, course_id, content_node_id)

    if weighted_mastery is not None and bkt_mastery is not None:
        progress.mastery_score = (
            bkt_mastery * 0.5
            + weighted_mastery * 0.2
            + min(progress.time_spent_minutes / 60, 1.0) * 0.3
        )
    elif weighted_mastery is not None:
        progress.mastery_score = weighted_mastery * 0.7 + min(progress.time_spent_minutes / 60, 1.0) * 0.3
    elif bkt_mastery is not None:
        progress.mastery_score = bkt_mastery * 0.7 + min(progress.time_spent_minutes / 60, 1.0) * 0.3
    else:
        quiz_mastery = progress.quiz_correct / max(progress.quiz_attempts, 1)
        progress.mastery_score = quiz_mastery * 0.7 + min(progress.time_spent_minutes / 60, 1.0) * 0.3

    gap_type = await _infer_gap_type(db, user_id, course_id, content_node_id)
    if gap_type:
        progress.gap_type = gap_type

    try:
        from models.mastery_snapshot import MasterySnapshot
        snap = MasterySnapshot(
            user_id=user_id,
            course_id=course_id,
            content_node_id=content_node_id,
            mastery_score=progress.mastery_score,
            gap_type=progress.gap_type,
        )
        add_result = db.add(snap)
        if inspect.isawaitable(add_result):
            await add_result
    except (ValueError, RuntimeError, OSError, SQLAlchemyError):
        logger.exception("Mastery snapshot failed (best-effort)")

    # FSRS 双轨：先题目级（本 fork 新增，problem_srs），再知识点级（上游原样，learning_progress）。
    # 题目轨是独立函数、自带容错，失败不会影响知识点轨和答题主流程。
    if problem_id is not None:
        await _apply_problem_fsrs_review(
            db,
            user_id,
            course_id,
            problem_id,
            is_correct,
            problem_set_id=problem_set_id,
        )
    _apply_fsrs_review(progress, is_correct)

    if progress.mastery_score >= 0.8 and progress.quiz_attempts >= 3:
        progress.status = "mastered"
    elif progress.quiz_attempts > 0:
        progress.status = "reviewed"

    return progress


async def _apply_problem_fsrs_review(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None,
    problem_id: uuid.UUID,
    is_correct: bool,
    now: datetime | None = None,
    *,
    rating: int | None = None,
    problem_set_id: uuid.UUID | None = None,
) -> None:
    """题目级 FSRS 复习（本 fork 新增，见 docs/handoff/HANDOFF.md §4 / D12）。

    ``problem_srs`` 以 ``(user_id, problem_id)`` 为键，是「哪道题该回来复习」的唯一来源。
    上游只有知识点级的 ``learning_progress``：同一知识点下的不同题共用一组 stability，
    ``content_node_id`` 为 NULL 时整门课的题会挤进同一行，互相污染。

    与上游 ``_apply_fsrs_review`` 刻意保持为两个独立函数：上游函数签名与行为一字不改，
    便于合并 upstream、也让上游单测保持有效。

    尽力而为：查询/计算异常只记日志，不抛出，不让答题主流程 500。
    """
    effective_rating = rating if rating in (1, 2, 3, 4) else (3 if is_correct else 1)
    now = now or _utcnow()
    try:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        from models.problem_srs import ProblemSRS

        # Atomic "insert if absent". A read-then-insert races when the same
        # problem is submitted twice concurrently: the second INSERT hits
        # uq_problem_srs_user_problem, and because the offending INSERT only
        # materialises at the *next* flush/commit (outside this try), the
        # IntegrityError used to escape and roll back the entire answer record.
        # ON CONFLICT DO NOTHING makes the winner irrelevant: both requests
        # then read the same row and update it.
        await db.execute(
            sqlite_insert(ProblemSRS)
            .values(
                id=uuid.uuid4(),
                user_id=user_id,
                problem_id=problem_id,
                course_id=course_id,
                problem_set_id=problem_set_id,
                fsrs_difficulty=5.0,
                fsrs_stability=0.0,
                fsrs_reps=0,
                fsrs_lapses=0,
                fsrs_state="new",
                total_reviews=0,
                total_correct=0,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "problem_id"])
        )

        srs = (
            await db.execute(
                select(ProblemSRS).where(
                    ProblemSRS.user_id == user_id,
                    ProblemSRS.problem_id == problem_id,
                )
            )
        ).scalar_one_or_none()
        if srs is None:
            # Should be unreachable after the upsert; bail out without touching
            # anything rather than raising into the caller.
            logger.warning("problem_srs row missing right after upsert (user=%s problem=%s)", user_id, problem_id)
            return

        # 更新时顺手补齐缺失的 problem_set_id，仅在传入非空 course_id 且当前为空时补填，绝不用 None 擦除既有课程归属
        if problem_set_id is not None and srs.problem_set_id is None:
            srs.problem_set_id = problem_set_id
        if course_id is not None and srs.course_id is None:
            srs.course_id = course_id

        problem_card = FSRSCard(
            difficulty=srs.fsrs_difficulty,
            stability=srs.fsrs_stability,
            reps=srs.fsrs_reps,
            lapses=srs.fsrs_lapses,
            last_review=srs.last_reviewed_at,
            due=srs.next_review_at,
            state=srs.fsrs_state,
        )
        updated, _log = review_card(problem_card, effective_rating, now)

        srs.fsrs_difficulty = updated.difficulty
        srs.fsrs_stability = updated.stability
        srs.fsrs_reps = updated.reps
        srs.fsrs_lapses = updated.lapses
        srs.fsrs_state = updated.state
        srs.next_review_at = updated.due
        srs.last_reviewed_at = now
        srs.last_rating = effective_rating
        srs.total_reviews = (srs.total_reviews or 0) + 1
        if is_correct:
            srs.total_correct = (srs.total_correct or 0) + 1
    except (SQLAlchemyError, ValueError, TypeError):
        logger.exception("Per-problem FSRS update failed (best-effort)")


# 公开别名：供 services.practice.srs_actions 等跨包调用方复用，避免跨包私有导入
apply_problem_fsrs_review = _apply_problem_fsrs_review


def _apply_fsrs_review(progress: LearningProgress, is_correct: bool) -> None:
    """Apply FSRS review to update spaced repetition fields.

    Elapsed time comes from last_reviewed_at. last_studied_at also moves when
    the student reads without reviewing, so using it as the last review made
    every study session look like a same-day review. Rows written before
    last_reviewed_at existed fall back to last_studied_at once.
    """
    last_review = getattr(progress, "last_reviewed_at", None) or progress.last_studied_at
    card = FSRSCard(
        difficulty=progress.fsrs_difficulty,
        stability=progress.fsrs_stability,
        reps=progress.fsrs_reps,
        lapses=progress.fsrs_lapses,
        last_review=last_review,
        due=progress.next_review_at,
        state=progress.fsrs_state,
    )
    rating = 3 if is_correct else 1
    now = _utcnow()
    updated_card, _log = review_card(card, rating, now)
    progress.fsrs_difficulty = updated_card.difficulty
    progress.fsrs_stability = updated_card.stability
    progress.fsrs_reps = updated_card.reps
    progress.fsrs_lapses = updated_card.lapses
    progress.fsrs_state = updated_card.state
    progress.next_review_at = updated_card.due
    progress.interval_days = max(1, round(updated_card.stability)) if updated_card.stability > 0 else 0
    progress.last_reviewed_at = now
    progress.last_studied_at = now


async def _compute_weighted_mastery(
    db: AsyncSession, user_id: uuid.UUID, course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
) -> float | None:
    """Compute mastery using weighted decay over recent results."""
    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        left_join_course_binding,
    )

    query = left_join_course_binding(
        select(PracticeResult).join(PracticeProblem, PracticeResult.problem_id == PracticeProblem.id),
        course_id,
    ).where(
        PracticeResult.user_id == user_id,
        course_visible_problem_filter(course_id, include_hidden=True),
    ).order_by(PracticeResult.answered_at.desc()).limit(_RECENT_RESULTS_LIMIT)
    if content_node_id:
        query = query.where(effective_content_node_expr(course_id) == content_node_id)

    result = await db.execute(query)
    results = result.scalars().all()
    if not results:
        return None

    weighted_correct = 0.0
    total_weight = 0.0
    for i, pr in enumerate(results):
        decay = _DECAY_FACTOR ** i
        if pr.is_correct:
            w = _CORRECT_WEIGHT * decay
            weighted_correct += w
        else:
            w = _WRONG_WEIGHT * decay
        total_weight += w

    return weighted_correct / total_weight if total_weight > 0 else None


async def _compute_bkt_mastery(
    db: AsyncSession, user_id: uuid.UUID, course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
) -> float | None:
    """Compute mastery using Bayesian Knowledge Tracing over the answer sequence."""
    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        left_join_course_binding,
    )

    query = left_join_course_binding(
        select(PracticeResult.is_correct, PracticeProblem.question_type).join(
            PracticeProblem, PracticeResult.problem_id == PracticeProblem.id
        ),
        course_id,
    ).where(
        PracticeResult.user_id == user_id,
        course_visible_problem_filter(course_id, include_hidden=True),
    ).order_by(PracticeResult.answered_at.desc()).limit(_RECENT_RESULTS_LIMIT)
    if content_node_id:
        query = query.where(effective_content_node_expr(course_id) == content_node_id)

    result = await db.execute(query)
    rows = list(reversed(result.all()))
    if not rows:
        return None

    results_seq = [bool(correct) for correct, _ in rows]
    q_types = [qt for _, qt in rows if qt]
    question_type = max(set(q_types), key=q_types.count) if q_types else None
    concept = str(content_node_id) if content_node_id else f"course:{course_id}"
    return compute_mastery_adaptive(
        results_seq, concept, user_id, course_id, question_type,
    )


async def _infer_gap_type(
    db: AsyncSession, user_id: uuid.UUID, course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
) -> str | None:
    """Infer gap type from difficulty layer performance.

    Layer progression diagnosis:
    - Layer 1 fail -> fundamental_gap
    - Layer 1 pass, Layer 2 fail -> transfer_gap
    - Layer 2 pass, Layer 3 fail -> trap_vulnerability
    - All pass -> mastered
    """
    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        left_join_course_binding,
    )

    query = left_join_course_binding(
        select(PracticeProblem.difficulty_layer, PracticeResult.is_correct).join(
            PracticeProblem, PracticeResult.problem_id == PracticeProblem.id
        ),
        course_id,
    ).where(
        PracticeResult.user_id == user_id,
        course_visible_problem_filter(course_id, include_hidden=True),
        PracticeProblem.difficulty_layer.isnot(None),
    )
    if content_node_id:
        query = query.where(effective_content_node_expr(course_id) == content_node_id)

    result = await db.execute(query)
    rows = result.all()
    if not rows:
        return None

    layer_stats: dict[int, dict] = {}
    for layer, correct in rows:
        if layer not in layer_stats:
            layer_stats[layer] = {"attempts": 0, "correct": 0}
        layer_stats[layer]["attempts"] += 1
        if correct:
            layer_stats[layer]["correct"] += 1

    pass_threshold = 0.7

    def layer_passes(layer: int) -> bool | None:
        stats = layer_stats.get(layer)
        if not stats or stats["attempts"] < 2:
            return None
        return (stats["correct"] / stats["attempts"]) >= pass_threshold

    l1 = layer_passes(1)
    l2 = layer_passes(2)
    l3 = layer_passes(3)

    if l1 is False:
        return "fundamental_gap"
    if l1 is True and l2 is False:
        return "transfer_gap"
    if l2 is True and l3 is False:
        return "trap_vulnerability"
    if l1 is True and l2 is True and l3 is True:
        return "mastered"
    return None
