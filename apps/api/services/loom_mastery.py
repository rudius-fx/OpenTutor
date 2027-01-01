"""LOOM mastery — concept mastery tracking, BKT updates, and bidirectional FIRe propagation.

作为 ``ConceptMastery`` 表的唯一业务写者（M1c 单写者收口），统一管理：
- BKT（题型敏感 guess/slip）掌握度更新
- 双时钟 FSRS 概念排期（``due_date`` 本地日粒度真相 + ``learning_step`` / ``retry_at`` 会话重试通道）
- P3 防活锁证据分级（``fresh`` / ``repeat`` / ``degraded`` + 连续 3 次降级标 ``needs_variant``）
- 概念级退场阀（``easy`` 独立同日防护 / ``suspend`` / ``resume``）
- 双向 FIRe 传播、LOOM 巩固、概念合并/删除与 ``LearningProgress`` 派生镜像同步
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from libs.exceptions import NotFoundError, ValidationError
from libs.schedule_clock import (
    due_date_from_scheduled_days,
    study_day_cutoff_utc,
    study_day_for,
)
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptMastery, KnowledgeEdge, KnowledgeNode
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.practice.source_policy import (
    extract_note_coverage,
    is_daily_eligible_priority,
)

logger = logging.getLogger(__name__)

EvidenceMode = Literal["fresh", "repeat", "degraded", "flashcard"]
ConceptSrsAction = Literal["easy", "suspend", "resume", "reschedule"]

_PLACEHOLDER_CONCEPTS = frozenset(
    {
        "",
        "n/a",
        "na",
        "none",
        "null",
        "unknown",
        "general",
        "general concept",
        "main concept",
        "concept",
        "topic",
    }
)

# ── BKT Parameters (pyBKT paper) ──
BKT_PARAMS: dict[str, tuple[float, float]] = {
    "mc": (0.25, 0.10),            # MCQ: 25% chance of guessing correctly (1/4 options)
    "tf": (0.50, 0.10),            # True/False: 50% chance of guessing
    "short_answer": (0.05, 0.10),  # Written response (short answer / calculation / free response)
    "free_response": (0.05, 0.10), # Legacy alias
    "calculation": (0.05, 0.10),   # Legacy alias
    "fill_blank": (0.10, 0.10),    # Fill-in-blank: low guess probability
    "matching": (0.15, 0.10),      # Legacy alias
    "select_all": (0.10, 0.10),    # Select all: low guess probability
    "coding": (0.05, 0.10),        # Coding: very low guess probability
}
BKT_DEFAULT_PARAMS = (0.15, 0.10)  # Default: moderate guess
BKT_P_LEARN = 0.10                 # Learning transition probability per practice

# ── FIRe Parameters ──
FIRE_BOOST_PER_DEPTH = 0.05   # 5% mastery boost per FIRe propagation level (correct)
FIRE_DOUBT_PER_DEPTH = 0.03   # 3% mastery reduction per depth level (incorrect, GKT-inspired)

# ── Consolidation Parameters (LOOM paper) ──
CONSOLIDATION_THRESHOLD = 0.85            # All prereqs must exceed this mastery
CONSOLIDATION_PARENT_BOOST = 0.1          # Mastery boost for parent concept
CONSOLIDATION_STABILITY_MULTIPLIER = 1.5  # Extend review interval for mastered prereqs

# ── P3 防活锁与会话重试常量 ──
DEGRADED_NEEDS_VARIANT_THRESHOLD = 3
LEARNING_STEP_MINUTES = {1: 1, 2: 10}


# ── Helpers ──

def _bkt_update(prior: float, correct: bool, question_type: str | None = None) -> float:
    """Bayesian Knowledge Tracing mastery update with question-type-aware guess/slip."""
    guess, slip = BKT_PARAMS.get(question_type or "", BKT_DEFAULT_PARAMS)
    prior = max(0.001, min(0.999, prior))

    if correct:
        posterior = prior * (1 - slip) / (prior * (1 - slip) + (1 - prior) * guess)
    else:
        posterior = prior * slip / (prior * slip + (1 - prior) * (1 - guess))

    updated = posterior + (1 - posterior) * BKT_P_LEARN
    return max(0.0, min(1.0, updated))


def extract_problem_concept_names(raw: Any) -> list[str]:
    """清洗并按 canonical 名去重保序提取题目的知识点名称列表。"""
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, list):
        items = raw
    else:
        return []

    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item or "").strip()
        if not text or text.lower() in _PLACEHOLDER_CONCEPTS:
            continue
        canon = canonicalize_concept_name(text)
        if not canon or canon in seen:
            continue
        seen.add(canon)
        out.append(text)
    return out


async def resolve_knowledge_node(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    concept_name: str | None = None,
    concept_id: uuid.UUID | None = None,
) -> KnowledgeNode | None:
    """确定性查找概念节点：优先 concept_id，其次 canonical_name，再兜底 lower(name)，杜绝 MultipleResultsFound。"""
    if concept_id is not None:
        res = await db.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.id == concept_id,
                KnowledgeNode.course_id == course_id,
            )
        )
        return res.scalars().first()

    if not concept_name or not concept_name.strip():
        return None

    canon = canonicalize_concept_name(concept_name)
    if canon:
        res = await db.execute(
            select(KnowledgeNode)
            .where(
                KnowledgeNode.course_id == course_id,
                KnowledgeNode.canonical_name == canon,
            )
            .order_by(KnowledgeNode.created_at.asc(), KnowledgeNode.id.asc())
        )
        node = res.scalars().first()
        if node is not None:
            return node

    res = await db.execute(
        select(KnowledgeNode)
        .where(
            KnowledgeNode.course_id == course_id,
            func.lower(KnowledgeNode.name) == concept_name.strip().lower(),
        )
        .order_by(KnowledgeNode.created_at.asc(), KnowledgeNode.id.asc())
    )
    return res.scalars().first()


async def _get_or_create_mastery(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    knowledge_node_id: uuid.UUID,
    initial_mastery_score: float = 0.0,
) -> ConceptMastery:
    result = await db.execute(
        select(ConceptMastery).where(
            ConceptMastery.user_id == user_id,
            ConceptMastery.knowledge_node_id == knowledge_node_id,
        )
    )
    mastery = result.scalar_one_or_none()
    if mastery is None:
        mastery = ConceptMastery(
            user_id=user_id,
            knowledge_node_id=knowledge_node_id,
            mastery_score=initial_mastery_score,
            practice_count=0,
            correct_count=0,
            wrong_count=0,
            stability_days=1.0,
            fsrs_difficulty=5.0,
            learning_step=0,
            degraded_evidence_streak=0,
            needs_variant=False,
            review_suspended=False,
        )
        db.add(mastery)
    return mastery


def _is_problem_eligible_for_concept(
    problem: PracticeProblem,
    *,
    is_suspended: bool = False,
    shielded_problem_ids: Any = None,
) -> bool:
    if problem.is_archived:
        return False
    if is_suspended:
        return False
    if shielded_problem_ids and problem.id in shielded_problem_ids:
        return False
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    coverage = extract_note_coverage(meta)
    if coverage is not None and coverage.get("status") == "out_of_scope":
        return False
    return True


async def classify_problem_evidence_mode(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem: PracticeProblem,
    course_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> EvidenceMode:
    """写前只读判定本次作答的证据模式（fresh / repeat / degraded）。

    必须在 ``db.add(PracticeResult)``、``db.add(WrongAnswer)`` 和 ``update_quiz_result`` 之前调用，
    以避免刚写入的冷却时间或新错题污染本次判定。
    """
    from services.practice.problem_repo import course_visible_problem_filter

    now_dt = as_utc(now) if now is not None else datetime.now(timezone.utc)
    srs = (
        await db.execute(
            select(ProblemSRS).where(
                ProblemSRS.user_id == user_id,
                ProblemSRS.problem_id == problem.id,
            )
        )
    ).scalars().first()

    if srs is None or srs.next_review_at is None or as_utc(srs.next_review_at) <= now_dt:
        return "fresh"

    # 当前题处于冷却中：进一步检查主概念下是否还有其他非冷却题或未掌握错题
    kp_list = extract_problem_concept_names(problem.knowledge_points)
    if not kp_list:
        return "repeat"

    primary_canon = canonicalize_concept_name(kp_list[0])
    if not primary_canon:
        return "repeat"

    target_course_id = course_id or problem.course_id
    if target_course_id is None:
        return "repeat"

    # 轻列投影先筛选命中当前主概念的候选题目，避免水化整课大文本题干与全课 SRS/shield
    course_problem_rows = (
        await db.execute(
            select(
                PracticeProblem.id,
                PracticeProblem.knowledge_points,
                PracticeProblem.problem_metadata,
            ).where(
                course_visible_problem_filter(target_course_id),
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).all()

    matched_candidate_pids: list[uuid.UUID] = []
    for cand_id, cand_raw_kps, cand_raw_meta in course_problem_rows:
        meta = cand_raw_meta if isinstance(cand_raw_meta, dict) else {}
        coverage = extract_note_coverage(meta)
        if coverage is not None and coverage.get("status") == "out_of_scope":
            continue
        cand_kps = extract_problem_concept_names(cand_raw_kps)
        if any(canonicalize_concept_name(k) == primary_canon for k in cand_kps):
            matched_candidate_pids.append(cand_id)

    if not matched_candidate_pids:
        return "degraded"

    srs_by_pid: dict[uuid.UUID, ProblemSRS] = {}
    all_srs_rows = (
        await db.execute(
            select(ProblemSRS).where(
                ProblemSRS.user_id == user_id,
                ProblemSRS.problem_id.in_(matched_candidate_pids),
            )
        )
    ).scalars().all()
    srs_by_pid = {row.problem_id: row for row in all_srs_rows}

    from services.practice.exam_shield import compute_exam_shield_context

    shield_ctx = await compute_exam_shield_context(
        db,
        user_id=user_id,
        is_guest=False,
        problem_ids=matched_candidate_pids,
        course_ids=[target_course_id],
    )

    concept_problem_ids: list[uuid.UUID] = []
    for cand_id in matched_candidate_pids:
        cand_srs = srs_by_pid.get(cand_id)
        if cand_srs is not None and cand_srs.review_suspended:
            continue
        if cand_id in shield_ctx.shielded_problem_ids:
            continue
        concept_problem_ids.append(cand_id)

    if not concept_problem_ids:
        return "degraded"

    # 存在未掌握错题 → 属于 repeat（错题重做忽略冷却，但不算降级原题）
    has_unmastered_wa = (
        await db.execute(
            select(WrongAnswer.id).where(
                WrongAnswer.user_id == user_id,
                WrongAnswer.problem_id.in_(concept_problem_ids),
                WrongAnswer.mastered.is_(False),
            )
        )
    ).first() is not None
    if has_unmastered_wa:
        return "repeat"

    # 检查概念下是否有其他非冷却题
    for pid in concept_problem_ids:
        row = srs_by_pid.get(pid)
        if row is None or row.next_review_at is None or as_utc(row.next_review_at) <= now_dt:
            return "repeat"

    # 该概念下所有可用活跃题都在冷却中 → 降级原题路径
    return "degraded"


# ── Core Mastery & Dual-Clock Scheduling Update ──

async def _resolve_scheduling_prefs_for_course(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None,
) -> tuple[str, int, float]:
    """解析用户日切时钟与课程/全局目标保持率（兼容单测中的 AsyncMock 会话）。"""
    from config import settings
    from libs.schedule_clock import normalize_cutoff_hour
    from models.course import Course
    from services.spaced_repetition.retention import (
        DEFAULT_DESIRED_RETENTION,
        resolve_user_scheduling_prefs,
    )

    if not isinstance(db, AsyncSession):
        return (
            settings.schedule_timezone,
            normalize_cutoff_hour(settings.day_cutoff_hour),
            DEFAULT_DESIRED_RETENTION,
        )

    course = None
    if course_id is not None:
        course = (
            await db.execute(select(Course).where(Course.id == course_id))
        ).scalars().first()
    prefs = await resolve_user_scheduling_prefs(db, user_id, course=course)
    return prefs.schedule_timezone, prefs.day_cutoff_hour, prefs.desired_retention


def _compute_due_for_review(
    *,
    now_dt: datetime,
    updated_card: Any,
    review_log: Any,
    rating: int,
    tz_name: str,
    cutoff_hour: int,
    desired_retention: float,
) -> tuple[date, datetime, int]:
    """按目标保持率换算复习间隔并同步生成 (due_date, next_review_at, sched_days)。

    仅在 rating > 1 且非 learning 状态时应用 desired_retention 换算；
    当换算天数与 FSRS 默认 scheduled_days 不同时，同步更新 next_review_at 与 due_date 一致。
    """
    from services.spaced_repetition.retention import scheduled_days_for_retention

    raw_sched_days = (
        review_log.scheduled_days
        if isinstance(getattr(review_log, "scheduled_days", None), int)
        else 1
    )
    card_state = getattr(updated_card, "state", None)
    stability = getattr(updated_card, "stability", None)

    if (
        rating > 1
        and card_state != "learning"
        and isinstance(stability, (int, float))
        and stability > 0
    ):
        sched_days = scheduled_days_for_retention(float(stability), desired_retention)
    else:
        sched_days = raw_sched_days

    due_d = due_date_from_scheduled_days(
        now_dt,
        sched_days,
        tz_name=tz_name,
        cutoff_hour=cutoff_hour,
    )
    if sched_days != raw_sched_days:
        next_review_at = study_day_cutoff_utc(
            due_d,
            tz_name=tz_name,
            cutoff_hour=cutoff_hour,
        )
    else:
        next_review_at = updated_card.due

    return due_d, next_review_at, sched_days


async def update_concept_mastery(
    db: AsyncSession,
    user_id: uuid.UUID,
    concept_name: str,
    course_id: uuid.UUID,
    correct: bool,
    question_type: str | None = None,
    *,
    concept_id: uuid.UUID | None = None,
    advance_schedule: bool = True,
    evidence_mode: EvidenceMode = "fresh",
    rating_override: int | None = None,
    now: datetime | None = None,
) -> ConceptMastery | None:
    """Update mastery score and dual-clock FSRS schedule for a concept."""
    node = await resolve_knowledge_node(
        db,
        course_id=course_id,
        concept_name=concept_name,
        concept_id=concept_id,
    )
    if not node:
        return None

    mastery = await _get_or_create_mastery(
        db,
        user_id=user_id,
        knowledge_node_id=node.id,
    )

    now_dt = as_utc(now) if now is not None else datetime.now(timezone.utc)
    tz_name, cutoff_hour, desired_retention = await _resolve_scheduling_prefs_for_course(
        db, user_id, course_id,
    )
    today = study_day_for(now_dt, tz_name=tz_name, cutoff_hour=cutoff_hour)

    # Update counters & BKT mastery
    prev_practice_count = mastery.practice_count if isinstance(mastery.practice_count, int) else 0
    prev_wrong_count = mastery.wrong_count if isinstance(mastery.wrong_count, int) else 0
    prev_learning_step = mastery.learning_step if isinstance(mastery.learning_step, int) else 0

    mastery.practice_count = prev_practice_count + 1
    if correct:
        mastery.correct_count = (mastery.correct_count if isinstance(mastery.correct_count, int) else 0) + 1
    else:
        mastery.wrong_count = prev_wrong_count + 1

    mastery.mastery_score = _bkt_update(
        mastery.mastery_score if isinstance(mastery.mastery_score, (int, float)) else 0.0,
        correct,
        question_type,
    )

    if advance_schedule:
        from services.spaced_repetition.fsrs import FSRSCard, review_card as fsrs_review

        raw_diff = getattr(mastery, "fsrs_difficulty", None)
        cur_diff = float(raw_diff) if isinstance(raw_diff, (int, float)) and raw_diff > 0 else 5.0
        raw_stab = getattr(mastery, "stability_days", None)
        cur_stab = float(raw_stab) if isinstance(raw_stab, (int, float)) and raw_stab > 0 else 1.0

        fsrs_card = FSRSCard(
            difficulty=cur_diff,
            stability=cur_stab,
            reps=prev_practice_count,
            lapses=prev_wrong_count,
            last_review=mastery.last_practiced_at if isinstance(mastery.last_practiced_at, datetime) else None,
            state="review" if prev_practice_count > 0 else "new",
        )

        if not correct:
            # 首次答错进入阶梯：先执行 FSRS rating=1 衰减 stability 并更新 difficulty；
            # 阶梯内再次答错：不重复扣减 stability，仅推进重试间隔 1m -> 10m。
            if prev_learning_step == 0:
                updated_card, _ = fsrs_review(fsrs_card, 1, now_dt)
                mastery.stability_days = updated_card.stability
                mastery.fsrs_difficulty = updated_card.difficulty
                next_step = 1
            else:
                next_step = 2

            retry_minutes = LEARNING_STEP_MINUTES.get(next_step, 10)
            retry_at = now_dt + timedelta(minutes=retry_minutes)
            mastery.learning_step = next_step
            mastery.retry_at = retry_at
            # 归属到 retry_at 所在逻辑学习日，杜绝 03:55 答错跨 04:00 日切误报逾期
            mastery.due_date = study_day_for(retry_at, tz_name=tz_name, cutoff_hour=cutoff_hour)
            mastery.next_review_at = retry_at
            mastery.last_practiced_at = now_dt
            mastery.degraded_evidence_streak = 0
            # 注意：保留既有 needs_variant 标记不被清空
        elif evidence_mode == "degraded" and rating_override is None:
            # P3 降级原题答对：不推进 FSRS stability/difficulty，次日再审并累计降级计数
            next_due_date = today + timedelta(days=1)
            mastery.due_date = next_due_date
            mastery.next_review_at = study_day_cutoff_utc(
                next_due_date, tz_name=tz_name, cutoff_hour=cutoff_hour,
            )
            mastery.last_practiced_at = now_dt
            mastery.learning_step = 0
            mastery.retry_at = None
            streak = (mastery.degraded_evidence_streak or 0) + 1
            mastery.degraded_evidence_streak = streak
            if streak >= DEGRADED_NEEDS_VARIANT_THRESHOLD:
                mastery.needs_variant = True
        else:
            rating = (
                rating_override
                if rating_override is not None
                else (2 if evidence_mode == "repeat" else 3)
            )
            updated_card, review_log = fsrs_review(fsrs_card, rating, now_dt)
            mastery.stability_days = updated_card.stability
            mastery.fsrs_difficulty = (
                updated_card.difficulty
                if isinstance(getattr(updated_card, "difficulty", None), (int, float))
                else cur_diff
            )
            due_d, next_rev_at, _ = _compute_due_for_review(
                now_dt=now_dt,
                updated_card=updated_card,
                review_log=review_log,
                rating=rating,
                tz_name=tz_name,
                cutoff_hour=cutoff_hour,
                desired_retention=desired_retention,
            )
            mastery.due_date = due_d
            mastery.next_review_at = next_rev_at
            mastery.last_practiced_at = now_dt
            mastery.learning_step = 0
            mastery.retry_at = None
            mastery.degraded_evidence_streak = 0

    # Bidirectional FIRe & LOOM consolidation
    await _fire_propagate(db, user_id, node.id, course_id, correct)
    await _consolidate_mastered_concepts(db, user_id, course_id, node.id)

    # Sync concept mastery → LearningProgress (strictly datetime-only, never due_date)
    await _sync_to_learning_progress(
        db, user_id, course_id, mastery, content_node_id=node.content_node_id,
    )

    await db.flush()
    return mastery


async def record_problem_concept_evidence(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem: PracticeProblem,
    is_correct: bool,
    evidence_mode: EvidenceMode = "fresh",
    rating_override: int | None = None,
    course_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> list[ConceptMastery]:
    """统一题目作答概念证据入口：一题多概念时仅主概念（index 0）推进排期，其余只更新 mastery。"""
    target_course_id = course_id or problem.course_id
    if target_course_id is None:
        return []
    kp_list = extract_problem_concept_names(problem.knowledge_points)
    if not kp_list:
        return []

    updated: list[ConceptMastery] = []
    for idx, kp in enumerate(kp_list):
        mastery = await update_concept_mastery(
            db,
            user_id,
            kp,
            target_course_id,
            correct=is_correct,
            question_type=problem.question_type,
            advance_schedule=(idx == 0),
            evidence_mode=evidence_mode,
            rating_override=rating_override if idx == 0 else None,
            now=now,
        )
        if mastery is not None:
            updated.append(mastery)
    return updated


async def apply_concept_srs_action(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    concept_id: uuid.UUID,
    action: ConceptSrsAction,
    due_date: date | None = None,
    offset_days: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """概念级复习退场阀（easy 独立同日防护 / suspend / resume / reschedule 手动调期），不提交事务。"""
    if action not in {"easy", "suspend", "resume", "reschedule"}:
        raise ValidationError(
            f"Unsupported concept SRS action '{action}'. Expected easy, suspend, resume, or reschedule."
        )

    node = await resolve_knowledge_node(db, course_id=course_id, concept_id=concept_id)
    if node is None:
        raise NotFoundError("Concept", concept_id)

    now_dt = as_utc(now) if now is not None else datetime.now(timezone.utc)
    tz_name, cutoff_hour, desired_retention = await _resolve_scheduling_prefs_for_course(
        db, user_id, course_id,
    )
    mastery = await _get_or_create_mastery(
        db,
        user_id=user_id,
        knowledge_node_id=node.id,
    )

    if action == "reschedule":
        if (due_date is None) == (offset_days is None):
            raise ValidationError(
                "Provide exactly one of due_date or offset_days when action is 'reschedule'."
            )
        today = study_day_for(now_dt, tz_name=tz_name, cutoff_hour=cutoff_hour)
        if offset_days is not None:
            if offset_days < 0 or offset_days > 365:
                raise ValidationError("offset_days must be between 0 and 365.")
            target_date = today + timedelta(days=offset_days)
        else:
            assert due_date is not None
            delta_days = (due_date - today).days
            if delta_days < 0 or delta_days > 365:
                raise ValidationError("due_date must be between today and 365 days in the future.")
            target_date = due_date

        mastery.review_suspended = False
        mastery.suspended_at = None
        mastery.learning_step = 0
        mastery.retry_at = None
        mastery.due_date = target_date
        mastery.next_review_at = study_day_cutoff_utc(
            target_date, tz_name=tz_name, cutoff_hour=cutoff_hour,
        )
        await _sync_to_learning_progress(
            db, user_id, course_id, mastery, content_node_id=node.content_node_id,
        )
        await db.flush()
        return {
            "concept_id": str(node.id),
            "action": "reschedule",
            "review_suspended": False,
            "skipped_same_day": False,
            "due_date": mastery.due_date.isoformat() if mastery.due_date else None,
            "next_review_at": as_utc(mastery.next_review_at).isoformat() if mastery.next_review_at else None,
            "stability_days": round(mastery.stability_days or 0.0, 3),
        }

    if action == "suspend":
        mastery.review_suspended = True
        mastery.suspended_at = now_dt
        await db.flush()
        return {
            "concept_id": str(node.id),
            "action": "suspend",
            "review_suspended": True,
            "skipped_same_day": False,
            "due_date": mastery.due_date.isoformat() if mastery.due_date else None,
            "next_review_at": as_utc(mastery.next_review_at).isoformat() if mastery.next_review_at else None,
            "stability_days": round(mastery.stability_days or 0.0, 3),
        }

    if action == "resume":
        mastery.review_suspended = False
        mastery.suspended_at = None
        await db.flush()
        return {
            "concept_id": str(node.id),
            "action": "resume",
            "review_suspended": False,
            "skipped_same_day": False,
            "due_date": mastery.due_date.isoformat() if mastery.due_date else None,
            "next_review_at": as_utc(mastery.next_review_at).isoformat() if mastery.next_review_at else None,
            "stability_days": round(mastery.stability_days or 0.0, 3),
        }

    # action == "easy"
    mastery.review_suspended = False
    mastery.suspended_at = None

    same_day = (
        (mastery.practice_count or 0) > 0
        and mastery.last_practiced_at is not None
        and (now_dt - as_utc(mastery.last_practiced_at)) < timedelta(days=1)
    )
    if same_day:
        await db.flush()
        return {
            "concept_id": str(node.id),
            "action": "easy",
            "review_suspended": False,
            "skipped_same_day": True,
            "due_date": mastery.due_date.isoformat() if mastery.due_date else None,
            "next_review_at": as_utc(mastery.next_review_at).isoformat() if mastery.next_review_at else None,
            "stability_days": round(mastery.stability_days or 0.0, 3),
        }

    from services.spaced_repetition.fsrs import FSRSCard, review_card as fsrs_review

    prev_reps = mastery.practice_count or 0
    fsrs_card = FSRSCard(
        difficulty=mastery.fsrs_difficulty if (mastery.fsrs_difficulty or 0.0) > 0 else 5.0,
        stability=mastery.stability_days if (mastery.stability_days or 0.0) > 0 else 1.0,
        reps=prev_reps,
        lapses=mastery.wrong_count or 0,
        last_review=mastery.last_practiced_at,
        state="review" if prev_reps > 0 else "new",
    )
    updated_card, review_log = fsrs_review(fsrs_card, 4, now_dt)
    mastery.practice_count = prev_reps + 1
    mastery.correct_count = (mastery.correct_count or 0) + 1
    mastery.mastery_score = _bkt_update(mastery.mastery_score or 0.0, True, "short_answer")
    mastery.stability_days = updated_card.stability
    mastery.fsrs_difficulty = updated_card.difficulty
    due_d, next_rev_at, _ = _compute_due_for_review(
        now_dt=now_dt,
        updated_card=updated_card,
        review_log=review_log,
        rating=4,
        tz_name=tz_name,
        cutoff_hour=cutoff_hour,
        desired_retention=desired_retention,
    )
    mastery.due_date = due_d
    mastery.next_review_at = next_rev_at
    mastery.last_practiced_at = now_dt
    mastery.learning_step = 0
    mastery.retry_at = None
    mastery.degraded_evidence_streak = 0

    await _sync_to_learning_progress(
        db, user_id, course_id, mastery, content_node_id=node.content_node_id,
    )
    await db.flush()
    return {
        "concept_id": str(node.id),
        "action": "easy",
        "review_suspended": False,
        "skipped_same_day": False,
        "due_date": mastery.due_date.isoformat() if mastery.due_date else None,
        "next_review_at": as_utc(mastery.next_review_at).isoformat() if mastery.next_review_at else None,
        "stability_days": round(mastery.stability_days or 0.0, 3),
    }


async def record_lector_review_outcome(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    concept_id: uuid.UUID,
    recalled_correctly: bool,
    now: datetime | None = None,
) -> ConceptMastery | None:
    """供 services.lector.record_review_outcome 委托的单写者入口（无存量 mastery 直接返回，答错不触发父概念巩固）。"""
    result = await db.execute(
        select(ConceptMastery).where(
            ConceptMastery.user_id == user_id,
            ConceptMastery.knowledge_node_id == concept_id,
        )
    )
    mastery = result.scalar_one_or_none()
    if mastery is None:
        logger.warning(
            "record_review_outcome: no ConceptMastery for user=%s concept=%s",
            user_id, concept_id,
        )
        return None

    from services.spaced_repetition.fsrs import FSRSCard, review_card as fsrs_review

    now_dt = as_utc(now) if now is not None else datetime.now(timezone.utc)
    fsrs_rating = 3 if recalled_correctly else 1
    prev_reps = mastery.practice_count if isinstance(mastery.practice_count, int) else 0
    prev_wrong = mastery.wrong_count if isinstance(mastery.wrong_count, int) else 0
    raw_diff = getattr(mastery, "fsrs_difficulty", None)
    cur_diff = float(raw_diff) if isinstance(raw_diff, (int, float)) and raw_diff > 0 else 5.0
    raw_stab = getattr(mastery, "stability_days", None)
    cur_stab = float(raw_stab) if isinstance(raw_stab, (int, float)) and raw_stab > 0 else 1.0

    fsrs_card = FSRSCard(
        difficulty=cur_diff,
        stability=cur_stab,
        reps=prev_reps,
        lapses=prev_wrong,
        last_review=mastery.last_practiced_at if isinstance(mastery.last_practiced_at, datetime) else None,
        state="review" if prev_reps > 0 else "new",
    )
    updated_card, review_log = fsrs_review(fsrs_card, fsrs_rating, now_dt)

    mastery.stability_days = updated_card.stability
    mastery.fsrs_difficulty = (
        updated_card.difficulty
        if isinstance(getattr(updated_card, "difficulty", None), (int, float))
        else cur_diff
    )
    mastery.last_practiced_at = now_dt
    mastery.practice_count = prev_reps + 1

    node_result = await db.execute(select(KnowledgeNode).where(KnowledgeNode.id == concept_id))
    node = node_result.scalar_one_or_none()
    tz_name, cutoff_hour, desired_retention = await _resolve_scheduling_prefs_for_course(
        db, user_id, node.course_id if node else None,
    )

    if recalled_correctly:
        mastery.correct_count = (mastery.correct_count if isinstance(mastery.correct_count, int) else 0) + 1
        cur_score = mastery.mastery_score if isinstance(mastery.mastery_score, (int, float)) else 0.0
        mastery.mastery_score = min(1.0, cur_score + 0.1 * (1.0 - cur_score))
        mastery.learning_step = 0
        mastery.retry_at = None
        due_d, next_rev_at, _ = _compute_due_for_review(
            now_dt=now_dt,
            updated_card=updated_card,
            review_log=review_log,
            rating=fsrs_rating,
            tz_name=tz_name,
            cutoff_hour=cutoff_hour,
            desired_retention=desired_retention,
        )
        mastery.due_date = due_d
        mastery.next_review_at = next_rev_at
    else:
        mastery.wrong_count = prev_wrong + 1
        cur_score = mastery.mastery_score if isinstance(mastery.mastery_score, (int, float)) else 0.0
        mastery.mastery_score = max(0.0, cur_score - 0.1)
        raw_step = getattr(mastery, "learning_step", 0)
        prev_step = raw_step if isinstance(raw_step, int) else 0
        next_step = 1 if prev_step == 0 else 2
        retry_at = now_dt + timedelta(minutes=LEARNING_STEP_MINUTES.get(next_step, 10))
        mastery.learning_step = next_step
        mastery.retry_at = retry_at
        mastery.due_date = study_day_for(retry_at, tz_name=tz_name, cutoff_hour=cutoff_hour)
        mastery.next_review_at = retry_at

    if node and recalled_correctly:
        await _consolidate_mastered_concepts(db, user_id, node.course_id, concept_id)

    await db.flush()
    return mastery


async def record_concept_review_rating(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    concept_id: uuid.UUID,
    rating: str,
    course_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """供 LECTOR 手动评分路由委托的统一单写者入口（again/hard/good/easy）。"""
    from libs.exceptions import NotFoundError

    rating_map = {"again": 1, "hard": 2, "good": 3, "easy": 4}
    if rating not in rating_map:
        raise ValidationError(
            f"Invalid rating '{rating}'. Must be one of: again, hard, good, easy"
        )
    fsrs_rating = rating_map[rating]
    now_dt = as_utc(now) if now is not None else datetime.now(timezone.utc)

    node_stmt = select(KnowledgeNode).where(KnowledgeNode.id == concept_id)
    if course_id is not None:
        node_stmt = node_stmt.where(KnowledgeNode.course_id == course_id)
    node = (await db.execute(node_stmt)).scalars().first()
    if node is None:
        raise NotFoundError("Concept", concept_id)
    mastery = await _get_or_create_mastery(
        db,
        user_id=user_id,
        knowledge_node_id=concept_id,
        initial_mastery_score=0.3,
    )

    from services.spaced_repetition.fsrs import FSRSCard, review_card as fsrs_review

    prev_reps = mastery.practice_count or 0
    prev_wrong = mastery.wrong_count or 0
    fsrs_card = FSRSCard(
        difficulty=mastery.fsrs_difficulty if (mastery.fsrs_difficulty or 0.0) > 0 else 5.0,
        stability=mastery.stability_days if (mastery.stability_days or 0.0) > 0 else 1.0,
        reps=prev_reps,
        lapses=prev_wrong,
        last_review=mastery.last_practiced_at,
        state="review" if prev_reps > 0 else "new",
    )
    updated_card, review_log = fsrs_review(fsrs_card, fsrs_rating, now_dt)

    mastery.stability_days = updated_card.stability
    mastery.fsrs_difficulty = updated_card.difficulty
    mastery.last_practiced_at = now_dt
    mastery.practice_count = prev_reps + 1

    tz_name, cutoff_hour, desired_retention = await _resolve_scheduling_prefs_for_course(
        db, user_id, node.course_id if node else None,
    )
    effective_sched_days = review_log.scheduled_days

    if fsrs_rating == 1:
        mastery.wrong_count = prev_wrong + 1
        mastery.mastery_score = max(0.0, (mastery.mastery_score or 0.0) - 0.15)
        next_step = 1 if (mastery.learning_step or 0) == 0 else 2
        retry_at = now_dt + timedelta(minutes=LEARNING_STEP_MINUTES.get(next_step, 10))
        mastery.learning_step = next_step
        mastery.retry_at = retry_at
        mastery.due_date = study_day_for(retry_at, tz_name=tz_name, cutoff_hour=cutoff_hour)
        mastery.next_review_at = retry_at
    else:
        mastery.correct_count = (mastery.correct_count or 0) + 1
        boost = {2: 0.05, 3: 0.12, 4: 0.2}[fsrs_rating]
        mastery.mastery_score = min(1.0, (mastery.mastery_score or 0.0) + boost)
        mastery.learning_step = 0
        mastery.retry_at = None
        due_d, next_rev_at, effective_sched_days = _compute_due_for_review(
            now_dt=now_dt,
            updated_card=updated_card,
            review_log=review_log,
            rating=fsrs_rating,
            tz_name=tz_name,
            cutoff_hour=cutoff_hour,
            desired_retention=desired_retention,
        )
        mastery.due_date = due_d
        mastery.next_review_at = next_rev_at

    if node is not None:
        await _sync_to_learning_progress(
            db, user_id, node.course_id, mastery, content_node_id=node.content_node_id,
        )

    await db.flush()
    return {
        "concept_id": str(concept_id),
        "rating": rating,
        "new_mastery": round(mastery.mastery_score, 3),
        "stability_days": round(mastery.stability_days, 2),
        "scheduled_days": effective_sched_days,
        "due_date": mastery.due_date.isoformat() if mastery.due_date else None,
        "next_review_at": as_utc(mastery.next_review_at).isoformat() if mastery.next_review_at else None,
    }


async def seed_pretest_concept_mastery(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    concept_id: uuid.UUID,
    estimated_mastery: float,
) -> bool:
    """供 CAT 诊断前测委托的单写者入口：仅初始化未练习过的概念掌握度，不覆盖真实作答数据。"""
    result = await db.execute(
        select(ConceptMastery).where(
            ConceptMastery.user_id == user_id,
            ConceptMastery.knowledge_node_id == concept_id,
        )
    )
    record = result.scalars().first()
    if record is not None:
        if (record.practice_count or 0) == 0:
            record.mastery_score = estimated_mastery
            return True
        return False

    new_record = ConceptMastery(
        user_id=user_id,
        knowledge_node_id=concept_id,
        mastery_score=estimated_mastery,
        practice_count=0,
        correct_count=0,
        wrong_count=0,
        stability_days=0.0,
        fsrs_difficulty=5.0,
        learning_step=0,
        degraded_evidence_streak=0,
        needs_variant=False,
        review_suspended=False,
    )
    db.add(new_record)
    return True


async def merge_concept_masteries(
    db: AsyncSession,
    *,
    target_id: uuid.UUID,
    involved_ids: list[uuid.UUID],
) -> int:
    """供 concept_manager.merge_concepts 委托的单写者合并入口，完整聚合包括 M1c 新增 8 列。"""
    all_masteries = (
        await db.execute(
            select(ConceptMastery).where(ConceptMastery.knowledge_node_id.in_(involved_ids))
        )
    ).scalars().all()
    mastery_by_user: dict[uuid.UUID, list[ConceptMastery]] = {}
    for row in all_masteries:
        mastery_by_user.setdefault(row.user_id, []).append(row)

    masteries_merged = 0
    for _uid, rows in mastery_by_user.items():
        target_row = next((r for r in rows if r.knowledge_node_id == target_id), None)
        source_rows = [r for r in rows if r.knowledge_node_id != target_id]
        if not source_rows:
            continue

        if target_row is None:
            keeper = source_rows[0]
            rest = source_rows[1:]
        else:
            keeper = target_row
            rest = source_rows

        all_group = [keeper, *rest]
        total_practice = sum(r.practice_count or 0 for r in all_group)
        total_correct = sum(r.correct_count or 0 for r in all_group)
        total_wrong = sum(r.wrong_count or 0 for r in all_group)
        if total_practice > 0:
            weighted_score = (
                sum((r.mastery_score or 0.0) * (r.practice_count or 0) for r in all_group)
                / total_practice
            )
            weighted_difficulty = (
                sum(
                    (r.fsrs_difficulty if (r.fsrs_difficulty or 0.0) > 0 else 5.0)
                    * (r.practice_count or 0)
                    for r in all_group
                )
                / total_practice
            )
        else:
            weighted_score = max(r.mastery_score or 0.0 for r in all_group)
            weighted_difficulty = max(
                (r.fsrs_difficulty if (r.fsrs_difficulty or 0.0) > 0 else 5.0)
                for r in all_group
            )

        max_stability = max(r.stability_days or 0.0 for r in all_group)
        practiced_times = [as_utc(r.last_practiced_at) for r in all_group if r.last_practiced_at is not None]
        review_times = [as_utc(r.next_review_at) for r in all_group if r.next_review_at is not None]
        due_dates = [r.due_date for r in all_group if r.due_date is not None]
        retry_times = [as_utc(r.retry_at) for r in all_group if r.retry_at is not None]
        max_learning_step = max(r.learning_step or 0 for r in all_group)
        max_degraded_streak = max(r.degraded_evidence_streak or 0 for r in all_group)
        any_needs_variant = any(bool(r.needs_variant) for r in all_group)
        all_suspended = all(bool(r.review_suspended) for r in all_group)
        suspended_times = [as_utc(r.suspended_at) for r in all_group if r.suspended_at is not None]

        # 先删多余行 flush 再改绑 keeper，防止唯一约束冲突
        for extra in rest:
            await db.delete(extra)
        await db.flush()

        keeper.knowledge_node_id = target_id
        keeper.practice_count = total_practice
        keeper.correct_count = total_correct
        keeper.wrong_count = total_wrong
        keeper.mastery_score = max(0.0, min(1.0, weighted_score))
        keeper.stability_days = max_stability
        keeper.last_practiced_at = max(practiced_times) if practiced_times else None
        keeper.next_review_at = min(review_times) if review_times else None
        keeper.due_date = min(due_dates) if due_dates else None
        keeper.retry_at = min(retry_times) if retry_times else None
        keeper.learning_step = max_learning_step
        keeper.fsrs_difficulty = max(1.0, min(10.0, weighted_difficulty))
        keeper.degraded_evidence_streak = max_degraded_streak
        keeper.needs_variant = any_needs_variant
        keeper.review_suspended = all_suspended
        keeper.suspended_at = min(suspended_times) if (all_suspended and suspended_times) else None
        masteries_merged += 1

    await db.flush()
    return masteries_merged


async def delete_concept_masteries_for_node(
    db: AsyncSession,
    *,
    concept_id: uuid.UUID,
) -> int:
    """供 concept_manager.delete_concept 委托的单写者删除入口。"""
    res = await db.execute(
        sa_delete(ConceptMastery).where(ConceptMastery.knowledge_node_id == concept_id)
    )
    return int(res.rowcount or 0)


async def upsert_backfilled_concept_mastery(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    knowledge_node_id: uuid.UUID,
    practice_count: int,
    correct_count: int,
    wrong_count: int,
    mastery_score: float,
    stability_days: float,
    fsrs_difficulty: float,
    last_practiced_at: datetime | None,
    next_review_at: datetime | None,
    due_date: date | None,
) -> Literal["created", "updated_due_date", "unchanged"]:
    """供 scripts/backfill_concept_mastery.py 委托的幂等回填入口（不覆盖已有更高进度）。"""
    existing = (
        await db.execute(
            select(ConceptMastery).where(
                ConceptMastery.user_id == user_id,
                ConceptMastery.knowledge_node_id == knowledge_node_id,
            )
        )
    ).scalars().first()

    if existing is None:
        row = ConceptMastery(
            user_id=user_id,
            knowledge_node_id=knowledge_node_id,
            mastery_score=max(0.0, min(1.0, mastery_score)),
            practice_count=max(0, practice_count),
            correct_count=max(0, correct_count),
            wrong_count=max(0, wrong_count),
            stability_days=max(0.0, stability_days),
            fsrs_difficulty=max(1.0, min(10.0, fsrs_difficulty)),
            last_practiced_at=last_practiced_at,
            next_review_at=next_review_at,
            due_date=due_date,
            learning_step=0,
            degraded_evidence_streak=0,
            needs_variant=False,
            review_suspended=False,
        )
        db.add(row)
        return "created"

    changed = False
    if existing.due_date is None and due_date is not None:
        existing.due_date = due_date
        changed = True
    if existing.next_review_at is None and next_review_at is not None:
        existing.next_review_at = next_review_at
        changed = True
    if existing.last_practiced_at is None and last_practiced_at is not None:
        existing.last_practiced_at = last_practiced_at
        changed = True
    if (existing.stability_days or 0.0) <= 0.0 and stability_days > 0.0:
        existing.stability_days = stability_days
        changed = True
    if (existing.practice_count or 0) == 0 and practice_count > 0:
        existing.practice_count = practice_count
        existing.correct_count = correct_count
        existing.wrong_count = wrong_count
        existing.mastery_score = max(existing.mastery_score or 0.0, min(1.0, mastery_score))
        changed = True

    return "updated_due_date" if changed else "unchanged"


# ── Bidirectional FIRe: Fractional Implicit Repetitions (GKT + FIRe) ──

async def _fire_propagate(
    db: AsyncSession,
    user_id: uuid.UUID,
    practiced_node_id: uuid.UUID,
    course_id: uuid.UUID,
    correct: bool,
    max_depth: int = 3,
) -> None:
    """Bidirectional FIRe: 一次性加载本课先修边图并在内存 BFS，批量更新祖先概念掌握度（零 N+1）。"""
    edge_rows = (
        await db.execute(
            select(KnowledgeEdge.source_id, KnowledgeEdge.target_id)
            .join(KnowledgeNode, KnowledgeNode.id == KnowledgeEdge.source_id)
            .where(
                KnowledgeNode.course_id == course_id,
                KnowledgeEdge.relation_type == "prerequisite",
            )
        )
    ).all()
    if not edge_rows:
        return

    adj: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for src_id, tgt_id in edge_rows:
        adj[src_id].append(tgt_id)

    initial_targets = adj.get(practiced_node_id)
    if not initial_targets:
        return

    visited: set[uuid.UUID] = {practiced_node_id}
    queue: deque[tuple[uuid.UUID, int]] = deque((t, 1) for t in initial_targets)
    reached_depths: list[tuple[uuid.UUID, int]] = []

    while queue:
        prereq_id, depth = queue.popleft()
        if prereq_id in visited or depth > max_depth:
            continue
        visited.add(prereq_id)
        reached_depths.append((prereq_id, depth))
        if depth < max_depth:
            for deeper_target in adj.get(prereq_id, ()):
                if deeper_target not in visited:
                    queue.append((deeper_target, depth + 1))

    if not reached_depths:
        return

    target_ids = [pid for pid, _ in reached_depths]
    mastery_rows = (
        await db.execute(
            select(ConceptMastery).where(
                ConceptMastery.user_id == user_id,
                ConceptMastery.knowledge_node_id.in_(target_ids),
            )
        )
    ).scalars().all()
    mastery_by_nid = {m.knowledge_node_id: m for m in mastery_rows}

    for prereq_id, depth in reached_depths:
        prereq_mastery = mastery_by_nid.get(prereq_id)
        if not prereq_mastery:
            continue
        fraction = 1.0 / (depth + 1)
        if correct:
            boost = fraction * FIRE_BOOST_PER_DEPTH
            prereq_mastery.mastery_score = min(1.0, prereq_mastery.mastery_score + boost)
        else:
            doubt = fraction * FIRE_DOUBT_PER_DEPTH
            prereq_mastery.mastery_score = max(0.0, prereq_mastery.mastery_score - doubt)


# ── LOOM Concept Consolidation ──

async def _consolidate_mastered_concepts(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    updated_node_id: uuid.UUID,
) -> None:
    """Consolidate mastered prerequisite groups (LOOM paper, arXiv 2511.21037) — 批量 SQL 零 N+1。"""
    parent_edges = await db.execute(
        select(KnowledgeEdge.source_id).where(
            KnowledgeEdge.target_id == updated_node_id,
            KnowledgeEdge.relation_type == "prerequisite",
        )
    )
    parent_ids = list(dict.fromkeys(parent_edges.scalars().all()))
    if not parent_ids:
        return

    all_prereq_rows = (
        await db.execute(
            select(KnowledgeEdge.source_id, KnowledgeEdge.target_id).where(
                KnowledgeEdge.source_id.in_(parent_ids),
                KnowledgeEdge.relation_type == "prerequisite",
            )
        )
    ).all()
    prereqs_by_parent: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    all_node_ids: set[uuid.UUID] = set(parent_ids)
    for src_id, tgt_id in all_prereq_rows:
        prereqs_by_parent[src_id].append(tgt_id)
        all_node_ids.add(tgt_id)

    mastery_rows = (
        await db.execute(
            select(ConceptMastery).where(
                ConceptMastery.user_id == user_id,
                ConceptMastery.knowledge_node_id.in_(list(all_node_ids)),
            )
        )
    ).scalars().all()
    mastery_by_nid = {m.knowledge_node_id: m for m in mastery_rows}

    for parent_id in parent_ids:
        prereq_ids = prereqs_by_parent.get(parent_id)
        if not prereq_ids:
            continue
        mastery_list = [mastery_by_nid[pid] for pid in prereq_ids if pid in mastery_by_nid]
        if len(mastery_list) < len(prereq_ids):
            continue
        if not all(m.mastery_score >= CONSOLIDATION_THRESHOLD for m in mastery_list):
            continue

        pm = mastery_by_nid.get(parent_id)
        if pm:
            pm.mastery_score = min(1.0, pm.mastery_score + CONSOLIDATION_PARENT_BOOST)
            logger.info(
                "Consolidated: parent concept %s boosted to %.3f (all prereqs mastered)",
                parent_id, pm.mastery_score,
            )

        for m in mastery_list:
            if m.stability_days and m.stability_days > 0:
                m.stability_days *= CONSOLIDATION_STABILITY_MULTIPLIER


# ── Mastery Sync: ConceptMastery → LearningProgress ──

async def _sync_to_learning_progress(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    concept_mastery: ConceptMastery,
    content_node_id: uuid.UUID | None = None,
) -> None:
    """Upsert the LearningProgress row for this concept's content node.

    严格仅比较 ``next_review_at``（经 ``as_utc`` 规范化后的 aware datetime），
    绝不使用日粒度 ``due_date``（``date``）参与比较，避免 TypeError 导致答题主事务 500 回滚。
    """
    try:
        from services.progress.tracker import get_or_create_progress

        progress = await get_or_create_progress(db, user_id, course_id, content_node_id)

        if concept_mastery.stability_days and concept_mastery.stability_days > 0:
            current_stability = progress.fsrs_stability or concept_mastery.stability_days
            progress.fsrs_stability = current_stability * 0.85 + concept_mastery.stability_days * 0.15

        if isinstance(concept_mastery.next_review_at, datetime):
            cm_next = as_utc(concept_mastery.next_review_at)
            prog_next = (
                as_utc(progress.next_review_at)
                if isinstance(progress.next_review_at, datetime)
                else None
            )
            if prog_next is None or cm_next < prog_next:
                progress.next_review_at = cm_next

        if concept_mastery.mastery_score is not None:
            current = progress.mastery_score or 0.0
            delta = (concept_mastery.mastery_score - current) * 0.15
            progress.mastery_score = max(0.0, min(1.0, current + delta))
    except (SQLAlchemyError, OSError, TypeError) as e:
        logger.warning("ConceptMastery → LearningProgress sync failed: %s", e)


async def reschedule_course_concepts_after_exam(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    spread_days: int,
    tz_name: str,
    cutoff_hour: int,
    now: datetime | None = None,
) -> int:
    """P4 考后平滑分散概念轨到期日（严格收口在 ConceptMastery 单写者模块）。

    - 仅作用于未暂停（``review_suspended=False``）且当前到期日落在 ``<= today + spread_days`` 的概念；
    - 兼容历史 ``due_date IS NULL`` 但 ``next_review_at IS NOT NULL`` 的记录；
    - 按 ``stability_days`` 升序（越薄弱越靠前）均匀分散到 ``[today + 1d, today + spread_days]``；
    - 绝不拉早原本更晚的到期日，绝不改写 ``stability_days`` / ``fsrs_difficulty`` / ``mastery_score``；
    - 同步更新双时钟 ``due_date`` 与 ``next_review_at``，并清空会话重试通道 ``learning_step`` / ``retry_at``。
    """
    now_utc = as_utc(now) if now is not None else datetime.now(timezone.utc)
    safe_spread = max(3, min(30, int(spread_days)))
    today = study_day_for(now_utc, tz_name=tz_name, cutoff_hour=cutoff_hour)
    horizon_date = today + timedelta(days=safe_spread)

    rows = (
        await db.execute(
            select(ConceptMastery, KnowledgeNode)
            .join(KnowledgeNode, ConceptMastery.knowledge_node_id == KnowledgeNode.id)
            .where(
                ConceptMastery.user_id == user_id,
                KnowledgeNode.course_id == course_id,
                ConceptMastery.review_suspended.is_(False),
            )
        )
    ).all()

    candidates: list[tuple[ConceptMastery, KnowledgeNode, date]] = []
    for mastery, node in rows:
        eff_due = mastery.due_date
        if eff_due is None and mastery.next_review_at is not None:
            eff_due = study_day_for(
                as_utc(mastery.next_review_at),
                tz_name=tz_name,
                cutoff_hour=cutoff_hour,
            )
        if eff_due is None:
            continue
        if eff_due <= horizon_date:
            candidates.append((mastery, node, eff_due))

    candidates.sort(
        key=lambda item: (
            float(item[0].stability_days or 0.0),
            item[2],
            str(item[0].id),
        )
    )

    total = len(candidates)
    if total == 0:
        return 0

    changed = 0
    for idx, (mastery, node, old_due_date) in enumerate(candidates):
        offset_days = 1 + (idx * safe_spread) // total
        offset_days = min(safe_spread, max(1, offset_days))
        target_date = today + timedelta(days=offset_days)
        final_date = max(old_due_date, target_date)
        final_next_at = study_day_cutoff_utc(
            final_date,
            tz_name=tz_name,
            cutoff_hour=cutoff_hour,
        )

        did_change = (
            mastery.due_date != final_date
            or mastery.learning_step != 0
            or mastery.retry_at is not None
        )
        if did_change:
            mastery.due_date = final_date
            mastery.next_review_at = final_next_at
            mastery.learning_step = 0
            mastery.retry_at = None
            await _sync_to_learning_progress(
                db,
                user_id,
                course_id,
                mastery,
                content_node_id=node.content_node_id,
            )
            changed += 1

    if changed > 0:
        await db.flush()
    return changed
