"""今日复习队列只读编排引擎（Phase 2B / L2 热点 2 拆分）。

严格遵守 D3 铁律：
- 本模块 **100% 纯只读**，绝不修改任何 ``problem_srs`` / ``learning_progress`` 排期记录；
- 7 步单向流水线编排，保证 ``due``、``upcoming``、``cards``、``counts``、``by_course``、``est_minutes``
  与 ``budget`` 口径严格自洽，无脱节、无过早 SQL 截断。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import math
from typing import Any, Literal
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.datetime_utils import as_utc
from libs.schedule_clock import normalize_cutoff_hour, study_day_for
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from services.practice.source_policy import (
    extract_note_coverage,
    is_daily_eligible_priority,
    problem_source_category,
    problem_source_weight,
)
from services.review.concept_queue import (
    ConceptQueueSelection,
    collect_concept_queue_entries,
    is_concept_scheduling_enabled,
)
from services.spaced_repetition.flashcard_store import (
    FLASHCARD_ASSET_TYPES,
    iter_active_cards,
    parse_card_due,
    parse_flashcard_asset,
)
from services.practice.question_types import DEFAULT_EST_SECONDS, get_est_seconds
from services.sprint import SprintInfo, rank_key, sprint_info

_DEFAULT_BUDGET = DEFAULT_EST_SECONDS
CARD_BUDGET_SECONDS = 25

# A problem counts as "overdue" (not merely due) once it has been waiting
# more than a day past its scheduled review.
OVERDUE_THRESHOLD = timedelta(hours=24)

# Never-reviewed cards have no schedule at all, so they would all be "due" the
# moment they are generated. Cap how many enter one day's queue; the rest are
# reported in ``counts.cards_held_back`` rather than silently dropped.
DEFAULT_NEW_CARD_LIMIT = 20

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


@dataclass
class _QueueEntry:
    sort_key: tuple
    item: dict[str, Any]
    card_payload: dict[str, Any] | None
    bucket: Literal["due", "upcoming"]
    due_ts: float
    concept_key: tuple[str, str] | None = None


def _lateness(next_review: datetime | None, now: datetime) -> tuple[bool, float]:
    if next_review is None:
        return False, 0.0
    delta = now - next_review
    seconds = delta.total_seconds()
    return seconds > OVERDUE_THRESHOLD.total_seconds(), max(0.0, seconds / 86400.0)


def _safe_float(value: Any) -> float:
    """Card FSRS numbers come from JSON written by the LLM path."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _clean_concept_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw_items = [raw]
    elif isinstance(raw, list):
        raw_items = raw
    else:
        return []
    cleaned: list[str] = []
    for entry in raw_items:
        text = str(entry or "").strip()
        if text and text.lower() not in _PLACEHOLDER_CONCEPTS:
            cleaned.append(text)
    return cleaned


def _resolve_problem_concept_bucket(
    problem: PracticeProblem,
    course_id_str: str,
    meta: dict[str, Any],
) -> tuple[tuple[str, str], str | None]:
    """为单道题目生成同课程内安全规范化的概念桶键与可读标签。"""
    kp_list = _clean_concept_list(problem.knowledge_points)
    if kp_list:
        label = kp_list[0]
        return (course_id_str, f"kp:{label.lower()}"), label

    raw_cc = meta.get("core_concept")
    if isinstance(raw_cc, str):
        cc = raw_cc.strip()
        if cc and cc.lower() not in _PLACEHOLDER_CONCEPTS:
            return (course_id_str, f"cc:{cc.lower()}"), cc

    if problem.content_node_id is not None:
        return (course_id_str, f"node:{problem.content_node_id}"), None

    return (course_id_str, f"id:{problem.id}"), None


def _entry_bucket_key(item: dict[str, Any]) -> str:
    """统一队列条目的分桶键（独立题集用 set:<id>，课程用 <course_id>，防 None 塌缩）。"""
    if item.get("source_type") == "problem_set" and item.get("problem_set_id"):
        return f"set:{item['problem_set_id']}"
    return str(item["course_id"])


def _serialize_problem(
    srs: ProblemSRS,
    problem: PracticeProblem,
    course: Course | None,
    now: datetime,
    *,
    is_suspended: bool,
    concept_label: str | None,
    problem_set: Any | None = None,
) -> dict[str, Any]:
    next_review = as_utc(srs.next_review_at) if srs.next_review_at else None
    overdue, overdue_days = _lateness(next_review, now)

    reviews = srs.total_reviews or 0
    # D11: "no evidence" is null, never 0.
    accuracy = (srs.total_correct / reviews) if reviews else None
    is_standalone_set = course is None and problem_set is not None

    return {
        "kind": "problem",
        "source_type": "problem_set" if is_standalone_set else "course",
        "problem_id": str(problem.id),
        "course_id": str(course.id) if course is not None else None,
        "problem_set_id": (
            str(problem_set.id)
            if problem_set is not None
            else (str(problem.problem_set_id) if problem.problem_set_id else None)
        ),
        "course_name": course.name if course is not None else (problem_set.title if problem_set is not None else ""),
        "content_node_id": str(problem.content_node_id) if problem.content_node_id else None,
        "question_type": problem.question_type,
        "question": problem.question,
        "options": problem.options,
        "knowledge_points": problem.knowledge_points or [],
        "fsrs_state": srs.fsrs_state,
        "fsrs_stability": round(srs.fsrs_stability or 0.0, 3),
        "fsrs_difficulty": round(srs.fsrs_difficulty or 0.0, 2),
        "fsrs_reps": srs.fsrs_reps,
        "fsrs_lapses": srs.fsrs_lapses,
        "due_at": next_review.isoformat() if next_review else None,
        "last_reviewed_at": (
            as_utc(srs.last_reviewed_at).isoformat() if srs.last_reviewed_at else None
        ),
        "overdue": overdue,
        "overdue_days": round(overdue_days, 2),
        "total_reviews": reviews,
        "total_correct": srs.total_correct or 0,
        "accuracy": accuracy,
        "est_seconds": get_est_seconds(problem.question_type),
        "source_category": problem_source_category(problem.source),
        "source_weight": problem_source_weight(problem.source, problem.problem_metadata),
        "review_suspended": is_suspended,
        "collapsed_count": 0,
        "concept_label": concept_label,
    }


def _serialize_card(
    card: dict[str, Any],
    *,
    batch: GeneratedAsset,
    course: Course,
    index: int,
    due_at: datetime | None,
    now: datetime,
) -> dict[str, Any]:
    """Queue item for a flashcard."""
    overdue, overdue_days = _lateness(due_at, now)
    concepts = card.get("knowledge_points") or card.get("concepts") or []
    if isinstance(concepts, str):
        concepts = [concepts]
    fsrs = card.get("fsrs")
    if not isinstance(fsrs, dict):
        fsrs = {}

    return {
        "kind": "card",
        "card_key": f"{batch.batch_id}:{index}",
        "batch_id": str(batch.batch_id),
        "card_index": index,
        "course_id": str(course.id),
        "course_name": course.name,
        "question_type": "flashcard",
        "question": card.get("front") or "",
        "knowledge_points": concepts,
        "new": due_at is None,
        "fsrs_state": fsrs.get("state") or ("new" if due_at is None else "review"),
        "fsrs_stability": round(_safe_float(fsrs.get("stability")), 3),
        "fsrs_difficulty": round(_safe_float(fsrs.get("difficulty")), 2),
        "due_at": due_at.isoformat() if due_at else None,
        "overdue": overdue,
        "overdue_days": round(overdue_days, 2),
        "accuracy": None,
        "est_seconds": CARD_BUDGET_SECONDS,
    }


def _collapse_due_problems_by_concept(
    due_entries: list[_QueueEntry],
    max_per_concept: int,
) -> tuple[list[_QueueEntry], int]:
    """同课程同知识点到期题目按代表题折叠（错题 > 导入原题 1.5x > AI 题 > 逾期/低稳定性）。"""
    cards: list[_QueueEntry] = []
    buckets: dict[tuple[str, str], list[_QueueEntry]] = {}

    for entry in due_entries:
        if entry.item.get("kind") != "problem" or entry.concept_key is None:
            cards.append(entry)
            continue
        buckets.setdefault(entry.concept_key, []).append(entry)

    kept_problems: list[_QueueEntry] = []
    collapsed_total = 0

    for bucket in buckets.values():
        if len(bucket) <= max_per_concept:
            kept_problems.extend(bucket)
            continue

        bucket.sort(
            key=lambda e: (
                0
                if (
                    (e.item.get("fsrs_lapses") or 0) > 0
                    or (e.item.get("accuracy") is not None and e.item["accuracy"] < 1.0)
                )
                else 1,
                -float(e.item.get("source_weight") or 1.0),
                e.due_ts,
                float(e.item.get("fsrs_stability") or 0.0),
                e.sort_key,
            )
        )
        kept = bucket[:max_per_concept]
        dropped = len(bucket) - len(kept)
        if dropped > 0:
            kept[0].item["collapsed_count"] = dropped
            collapsed_total += dropped
        kept_problems.extend(kept)

    merged = cards + kept_problems
    # 折叠后严格恢复步骤 2 的 sort_key 顺序（避免关闭 course_quota 时队列乱序）
    merged.sort(key=lambda e: e.sort_key)
    return merged, collapsed_total


def _interleave_by_course_quota(
    due_entries: list[_QueueEntry],
    sprint_by_course: dict[str, SprintInfo],
) -> list[_QueueEntry]:
    """多课程加权轮转配额（冲刺课 2:1 普通课），直接复用各桶队首 sort_key 规避 None 比较。"""
    buckets: dict[str, list[_QueueEntry]] = {}
    for entry in due_entries:
        cid = _entry_bucket_key(entry.item)
        buckets.setdefault(cid, []).append(entry)

    if len(buckets) < 2:
        return due_entries

    ordered_course_ids = sorted(
        buckets.keys(),
        key=lambda cid: (buckets[cid][0].sort_key, cid),
    )
    cursors = {cid: 0 for cid in ordered_course_ids}
    interleaved: list[_QueueEntry] = []

    while True:
        progressed = False
        for cid in ordered_course_ids:
            bucket = buckets[cid]
            pos = cursors[cid]
            if pos >= len(bucket):
                continue
            info = sprint_by_course.get(cid)
            quota = 2 if (info is not None and info.active) else 1
            take_end = min(pos + quota, len(bucket))
            interleaved.extend(bucket[pos:take_end])
            cursors[cid] = take_end
            progressed = True
        if not progressed:
            break

    return interleaved


def _clip_by_time_budget(
    due_entries: list[_QueueEntry],
    budget_minutes: int,
) -> tuple[list[_QueueEntry], int]:
    """按每日时间预算裁剪 due 队列，保底至少保留第 1 项。"""
    if not due_entries:
        return [], 0

    budget_seconds = budget_minutes * 60
    kept: list[_QueueEntry] = []
    used_seconds = 0
    deferred = 0

    for entry in due_entries:
        est = int(entry.item.get("est_seconds") or _DEFAULT_BUDGET)
        if not kept or used_seconds + est <= budget_seconds:
            kept.append(entry)
            used_seconds += est
        else:
            deferred += 1

    return kept, deferred


async def build_today_queue(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    limit: int = 200,
    course_id: uuid.UUID | None = None,
    problem_set_id: uuid.UUID | None = None,
    ahead_hours: int = 0,
    new_cards: int = DEFAULT_NEW_CARD_LIMIT,
    sprint: bool = True,
    budget_minutes: int | None = None,
    max_per_concept: int | None = None,
    course_quota: bool = False,
    exclude_suspended: bool = True,
    exclude_out_of_scope: bool = True,
    scheduling_mode: Literal["auto", "problem", "concept"] = "auto",
    now: datetime | None = None,
) -> dict[str, Any]:
    """只读编排今日复习队列（7 步单向流水线，支持课程挂载轨 + 主动开启的独立题集轨）。"""
    from sqlalchemy import or_
    from libs.exceptions import ValidationError
    from models.problem_set import (
        CourseProblemBinding,
        CourseProblemSet,
        ProblemSet,
        UserProblemSetPreference,
    )
    from services.spaced_repetition.retention import resolve_user_scheduling_prefs

    if course_id is not None and problem_set_id is not None:
        raise ValidationError("Cannot specify both course_id and problem_set_id.")

    now = as_utc(now) if now is not None else datetime.now(timezone.utc)
    horizon = now + timedelta(hours=ahead_hours)
    today_date = now.date()

    if isinstance(db, AsyncSession):
        user_prefs = await resolve_user_scheduling_prefs(db, user_id)
        tz_name = user_prefs.schedule_timezone
        cutoff_hour = user_prefs.day_cutoff_hour
    else:
        tz_name = settings.schedule_timezone
        cutoff_hour = normalize_cutoff_hour(settings.day_cutoff_hour)

    study_day = study_day_for(now, tz_name=tz_name, cutoff_hour=cutoff_hour)

    # --- Step 0: 加载作用域（单题集模式跳过全部课程与闪卡查询；全局/课程模式按 P6 严格隔离） ---
    from models.knowledge_graph import ConceptMastery, KnowledgeNode
    from models.user_flashcard_srs import UserFlashcardSRS
    from services.course_access import get_course_visibility
    from services.spaced_repetition.user_flashcard_srs import (
        load_user_flashcard_srs_map,
        overlay_user_fsrs_on_card,
    )

    active_courses: list[Course] = []
    concept_courses: list[Course] = []
    problem_course_ids: list[uuid.UUID] = []
    problem_rows: list[tuple[ProblemSRS, PracticeProblem, Course]] = []
    standalone_set_rows: list[tuple[ProblemSRS, PracticeProblem, ProblemSet]] = []
    asset_rows: list[Any] = []
    covered_mounted_set_ids: set[uuid.UUID] = set()
    emitted_problem_ids: set[uuid.UUID] = set()

    if problem_set_id is not None:
        # 单题集模式：仅加载该可读未归档题集下的到期题目，跳过所有课程与闪卡
        target_ps = (
            await db.execute(
                select(ProblemSet).where(
                    ProblemSet.id == problem_set_id,
                    ProblemSet.is_archived.is_(False),
                    or_(
                        ProblemSet.owner_id == user_id,
                        ProblemSet.visibility.in_(("internal_public", "guest_public")),
                    ),
                )
            )
        ).scalar_one_or_none()
        if target_ps is not None:
            s_rows = (
                await db.execute(
                    select(ProblemSRS, PracticeProblem)
                    .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
                    .where(
                        ProblemSRS.user_id == user_id,
                        PracticeProblem.problem_set_id == target_ps.id,
                        ProblemSRS.next_review_at.isnot(None),
                        ProblemSRS.next_review_at <= horizon,
                        PracticeProblem.is_archived.is_(False),
                    )
                    .order_by(ProblemSRS.next_review_at.asc(), ProblemSRS.fsrs_stability.asc())
                )
            ).all()
            for srs, prob in s_rows:
                standalone_set_rows.append((srs, prob, target_ps))
        effective_mode: Literal["concept", "problem", "mixed"] = "problem"
        fc_srs_map: dict[Any, Any] = {}
    else:
        all_course_stmt = select(Course)
        if course_id is not None:
            all_course_stmt = all_course_stmt.where(Course.id == course_id)
        all_candidate_courses = list((await db.execute(all_course_stmt)).scalars().all())
        readable_courses = [
            c
            for c in all_candidate_courses
            if c.user_id == user_id or get_course_visibility(c) in ("internal_public", "guest_public")
        ]

        if course_id is not None:
            active_courses = readable_courses
        else:
            own_ids = {c.id for c in readable_courses if c.user_id == user_id}
            public_ids = [c.id for c in readable_courses if c.user_id != user_id]
            engaged_public_ids: set[uuid.UUID] = set()
            if public_ids:
                # P6 隔离铁律：移除 PracticeResult JOIN PracticeProblem.course_id 分支，
                # 避免用户在工坊刷原公开课升格的题集时误把他人公开课拉入今日队列
                p_srs_cids = (
                    await db.execute(
                        select(ProblemSRS.course_id).where(
                            ProblemSRS.user_id == user_id,
                            ProblemSRS.course_id.in_(public_ids),
                        )
                    )
                ).scalars().all()
                fc_srs_cids = (
                    await db.execute(
                        select(UserFlashcardSRS.course_id).where(
                            UserFlashcardSRS.user_id == user_id,
                            UserFlashcardSRS.course_id.in_(public_ids),
                        )
                    )
                ).scalars().all()
                cm_cids = (
                    await db.execute(
                        select(KnowledgeNode.course_id)
                        .join(ConceptMastery, ConceptMastery.knowledge_node_id == KnowledgeNode.id)
                        .where(
                            ConceptMastery.user_id == user_id,
                            KnowledgeNode.course_id.in_(public_ids),
                        )
                    )
                ).scalars().all()
                engaged_public_ids = {cid for cid in (*p_srs_cids, *fc_srs_cids, *cm_cids) if cid is not None}
            active_courses = [
                c for c in readable_courses if c.id in own_ids or c.id in engaged_public_ids
            ]

        active_course_ids = [c.id for c in active_courses]
        course_by_id = {c.id: c for c in active_courses}

        for c in active_courses:
            use_concept = (
                scheduling_mode == "concept"
                or (scheduling_mode == "auto" and is_concept_scheduling_enabled(c))
            )
            if use_concept:
                concept_courses.append(c)
            else:
                problem_course_ids.append(c.id)

        if concept_courses and problem_course_ids:
            effective_mode = "mixed"
        elif concept_courses:
            effective_mode = "concept"
        else:
            effective_mode = "problem"

        # --- Step 1: 只读查询 + 前置过滤（轨道 A1 自有课挂载+直连兜底 / 轨道 A2 历史公开课直连 / 轨道 B 独立开启题集） ---
        if problem_course_ids:
            own_problem_cids = [cid for cid in problem_course_ids if course_by_id[cid].user_id == user_id]
            public_problem_cids = [cid for cid in problem_course_ids if course_by_id[cid].user_id != user_id]

            # 轨道 A1：用户自有课程 — 挂载可读未归档题集（实时可见性复检 + 排除单题隐藏）∪ 历史直连兜底
            if own_problem_cids:
                mount_rows = (
                    await db.execute(
                        select(CourseProblemSet.course_id, CourseProblemSet.problem_set_id)
                        .join(ProblemSet, CourseProblemSet.problem_set_id == ProblemSet.id)
                        .where(
                            CourseProblemSet.course_id.in_(own_problem_cids),
                            ProblemSet.is_archived.is_(False),
                            or_(
                                ProblemSet.owner_id == user_id,
                                ProblemSet.visibility.in_(("internal_public", "guest_public")),
                            ),
                        )
                        .order_by(CourseProblemSet.sort_order.asc(), CourseProblemSet.created_at.asc())
                    )
                ).all()
                courses_by_set: dict[uuid.UUID, list[uuid.UUID]] = {}
                for m_cid, m_psid in mount_rows:
                    covered_mounted_set_ids.add(m_psid)
                    courses_by_set.setdefault(m_psid, []).append(m_cid)

                hidden_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
                if covered_mounted_set_ids:
                    h_rows = (
                        await db.execute(
                            select(CourseProblemBinding.course_id, CourseProblemBinding.problem_id).where(
                                CourseProblemBinding.course_id.in_(own_problem_cids),
                                CourseProblemBinding.is_hidden.is_(True),
                            )
                        )
                    ).all()
                    hidden_pairs = {(cid, pid) for cid, pid in h_rows}

                    mounted_srs_rows = (
                        await db.execute(
                            select(ProblemSRS, PracticeProblem)
                            .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
                            .where(
                                ProblemSRS.user_id == user_id,
                                PracticeProblem.problem_set_id.in_(list(covered_mounted_set_ids)),
                                ProblemSRS.next_review_at.isnot(None),
                                ProblemSRS.next_review_at <= horizon,
                                PracticeProblem.is_archived.is_(False),
                            )
                            .order_by(ProblemSRS.next_review_at.asc(), ProblemSRS.fsrs_stability.asc())
                        )
                    ).all()
                    for srs, prob in mounted_srs_rows:
                        if prob.id in emitted_problem_ids or prob.problem_set_id is None:
                            continue
                        chosen_cid: uuid.UUID | None = None
                        for cand_cid in courses_by_set.get(prob.problem_set_id, []):
                            if (cand_cid, prob.id) not in hidden_pairs:
                                chosen_cid = cand_cid
                                break
                        if chosen_cid is not None:
                            emitted_problem_ids.add(prob.id)
                            problem_rows.append((srs, prob, course_by_id[chosen_cid]))

                # 直连兜底：兼容未建 CourseProblemSet 的历史/单测数据（如 tests/test_today_queue.py）
                direct_own_rows = (
                    await db.execute(
                        select(ProblemSRS, PracticeProblem, Course)
                        .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
                        .join(Course, ProblemSRS.course_id == Course.id)
                        .where(
                            ProblemSRS.user_id == user_id,
                            ProblemSRS.course_id.in_(own_problem_cids),
                            PracticeProblem.course_id == ProblemSRS.course_id,
                            ProblemSRS.next_review_at.isnot(None),
                            ProblemSRS.next_review_at <= horizon,
                            PracticeProblem.is_archived.is_(False),
                        )
                        .order_by(ProblemSRS.next_review_at.asc(), ProblemSRS.fsrs_stability.asc())
                    )
                ).all()
                for srs, prob, c_obj in direct_own_rows:
                    if prob.id in emitted_problem_ids:
                        continue
                    if (c_obj.id, prob.id) in hidden_pairs:
                        continue
                    emitted_problem_ids.add(prob.id)
                    problem_rows.append((srs, prob, c_obj))

            # 轨道 A2：历史他人公开课 — 严禁按 CourseProblemSet 扩展，仅查显式绑定该课的 ProblemSRS
            if public_problem_cids:
                pub_rows = (
                    await db.execute(
                        select(ProblemSRS, PracticeProblem, Course)
                        .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
                        .join(Course, ProblemSRS.course_id == Course.id)
                        .where(
                            ProblemSRS.user_id == user_id,
                            ProblemSRS.course_id.in_(public_problem_cids),
                            PracticeProblem.course_id == ProblemSRS.course_id,
                            ProblemSRS.next_review_at.isnot(None),
                            ProblemSRS.next_review_at <= horizon,
                            PracticeProblem.is_archived.is_(False),
                        )
                        .order_by(ProblemSRS.next_review_at.asc(), ProblemSRS.fsrs_stability.asc())
                    )
                ).all()
                for srs, prob, c_obj in pub_rows:
                    if prob.id in emitted_problem_ids:
                        continue
                    emitted_problem_ids.add(prob.id)
                    problem_rows.append((srs, prob, c_obj))

        # 轨道 B：未挂载到自有课、但用户主动开启「加入今日复习」的独立题集（仅全局首页模式）
        if course_id is None:
            opted_sets = list(
                (
                    await db.execute(
                        select(ProblemSet)
                        .join(
                            UserProblemSetPreference,
                            UserProblemSetPreference.problem_set_id == ProblemSet.id,
                        )
                        .where(
                            UserProblemSetPreference.user_id == user_id,
                            UserProblemSetPreference.include_in_today_queue.is_(True),
                            ProblemSet.is_archived.is_(False),
                            or_(
                                ProblemSet.owner_id == user_id,
                                ProblemSet.visibility.in_(("internal_public", "guest_public")),
                            ),
                        )
                    )
                ).scalars().all()
            )
            opted_unmounted = [ps for ps in opted_sets if ps.id not in covered_mounted_set_ids]
            if opted_unmounted:
                ps_by_id = {ps.id: ps for ps in opted_unmounted}
                set_srs_rows = (
                    await db.execute(
                        select(ProblemSRS, PracticeProblem)
                        .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
                        .where(
                            ProblemSRS.user_id == user_id,
                            PracticeProblem.problem_set_id.in_(list(ps_by_id.keys())),
                            ProblemSRS.next_review_at.isnot(None),
                            ProblemSRS.next_review_at <= horizon,
                            PracticeProblem.is_archived.is_(False),
                        )
                        .order_by(ProblemSRS.next_review_at.asc(), ProblemSRS.fsrs_stability.asc())
                    )
                ).all()
                for srs, prob in set_srs_rows:
                    if prob.id in emitted_problem_ids or prob.problem_set_id is None:
                        continue
                    ps_obj = ps_by_id.get(prob.problem_set_id)
                    if ps_obj is not None:
                        emitted_problem_ids.add(prob.id)
                        standalone_set_rows.append((srs, prob, ps_obj))

        if active_course_ids:
            asset_stmt = (
                select(GeneratedAsset, Course)
                .join(Course, GeneratedAsset.course_id == Course.id)
                .where(
                    GeneratedAsset.user_id == Course.user_id,
                    GeneratedAsset.course_id.in_(active_course_ids),
                    GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
                    GeneratedAsset.is_archived.is_(False),
                )
            )
            asset_rows = list((await db.execute(asset_stmt)).all())

        fc_srs_map = await load_user_flashcard_srs_map(
            db,
            user_id=user_id,
            batch_ids=[asset.batch_id for asset, _course in asset_rows],
        )

    sprint_by_course: dict[str, SprintInfo] = {}
    sprint_names: dict[str, str | None] = {}

    def sprint_of(course: Course, ref_date: date | None = None) -> SprintInfo:
        key = str(course.id)
        info = sprint_by_course.get(key)
        if info is None:
            info = sprint_info(course.metadata_ if sprint else None, ref_date or today_date)
            sprint_by_course[key] = info
        sprint_names[key] = course.name
        return info

    all_entries: list[_QueueEntry] = []
    suspended_excluded = 0
    out_of_scope_excluded = 0

    concept_selection = ConceptQueueSelection(entries=[])
    if concept_courses:
        concept_selection = await collect_concept_queue_entries(
            db,
            user_id=user_id,
            courses=concept_courses,
            now=now,
            ahead_hours=ahead_hours,
            exclude_suspended=exclude_suspended,
            exclude_out_of_scope=exclude_out_of_scope,
            sprint_lookup=sprint_of,
            tz_name=tz_name,
            cutoff_hour=cutoff_hour,
        )
        suspended_excluded += concept_selection.suspended_excluded
        out_of_scope_excluded += concept_selection.out_of_scope_excluded
        for c_entry in concept_selection.entries:
            all_entries.append(
                _QueueEntry(
                    sort_key=c_entry["sort_key"],
                    item=c_entry["item"],
                    card_payload=None,
                    bucket=c_entry["bucket"],
                    due_ts=c_entry["due_ts"],
                    concept_key=c_entry["concept_key"],
                )
            )

    for srs, problem, course in problem_rows:
        meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
        if not is_daily_eligible_priority(problem.source, meta):
            continue
        is_suspended = bool(getattr(srs, "review_suspended", False))
        if exclude_suspended and is_suspended:
            suspended_excluded += 1
            continue

        coverage = extract_note_coverage(meta)
        is_out_of_scope = coverage is not None and coverage.get("status") == "out_of_scope"
        if exclude_out_of_scope and is_out_of_scope:
            out_of_scope_excluded += 1
            continue

        # 仅在过滤通过后再注册冲刺状态，避免已暂停/超纲题目误点亮冲刺横幅
        info = sprint_of(course)
        cid_str = str(course.id)
        concept_key, concept_label = _resolve_problem_concept_bucket(problem, cid_str, meta)
        item = _serialize_problem(
            srs,
            problem,
            course,
            now,
            is_suspended=is_suspended,
            concept_label=concept_label,
        )
        item["sprint"] = info.active
        item["days_to_exam"] = info.days_left
        next_review = as_utc(srs.next_review_at) if srs.next_review_at else None
        bucket: Literal["due", "upcoming"] = (
            "upcoming" if (next_review is not None and next_review > now) else "due"
        )
        when = next_review or now
        sort_key = rank_key(info, when, item["fsrs_stability"]) + (0,)
        all_entries.append(
            _QueueEntry(
                sort_key=sort_key,
                item=item,
                card_payload=None,
                bucket=bucket,
                due_ts=when.timestamp(),
                concept_key=concept_key,
            )
        )

    # 轨道 B：处理独立题目集到期题目（使用 set:<id> 独立桶键 + 非冲刺 SprintInfo 防塌缩）
    neutral_sprint = sprint_info(None, today_date)
    for srs, problem, ps_obj in standalone_set_rows:
        meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
        if not is_daily_eligible_priority(problem.source, meta):
            continue
        is_suspended = bool(getattr(srs, "review_suspended", False))
        if exclude_suspended and is_suspended:
            suspended_excluded += 1
            continue

        coverage = extract_note_coverage(meta)
        is_out_of_scope = coverage is not None and coverage.get("status") == "out_of_scope"
        if exclude_out_of_scope and is_out_of_scope:
            out_of_scope_excluded += 1
            continue

        bucket_key = f"set:{ps_obj.id}"
        concept_key, concept_label = _resolve_problem_concept_bucket(problem, bucket_key, meta)
        item = _serialize_problem(
            srs,
            problem,
            None,
            now,
            is_suspended=is_suspended,
            concept_label=concept_label,
            problem_set=ps_obj,
        )
        item["sprint"] = False
        item["days_to_exam"] = None
        next_review = as_utc(srs.next_review_at) if srs.next_review_at else None
        bucket = "upcoming" if (next_review is not None and next_review > now) else "due"
        when = next_review or now
        sort_key = rank_key(neutral_sprint, when, item["fsrs_stability"]) + (0,)
        all_entries.append(
            _QueueEntry(
                sort_key=sort_key,
                item=item,
                card_payload=None,
                bucket=bucket,
                due_ts=when.timestamp(),
                concept_key=concept_key,
            )
        )

    new_candidates: list[tuple[tuple[str, str, int], dict[str, Any], dict[str, Any], datetime, SprintInfo]] = []
    for asset, course in asset_rows:
        if parse_flashcard_asset(asset) is None:
            continue

        # 有效闪卡资产保持既有注册行为（即使卡片都排在未来，冲刺横幅也能展示该课程）
        info = sprint_of(course)
        for index, raw_card in iter_active_cards(asset):
            card = overlay_user_fsrs_on_card(
                raw_card, fc_srs_map.get((asset.batch_id, index))
            )
            due_at = parse_card_due(card)
            if due_at is not None and due_at > horizon:
                continue

            payload = {
                "course_id": str(course.id),
                **card,
                "batch_id": str(asset.batch_id),
                "card_index": index,
            }
            if due_at is None:
                new_candidates.append(
                    (
                        (course.name or "", str(asset.batch_id), index),
                        _serialize_card(
                            card, batch=asset, course=course, index=index, due_at=None, now=now
                        ),
                        payload,
                        now,
                        info,
                    )
                )
                continue

            item = _serialize_card(
                card, batch=asset, course=course, index=index, due_at=due_at, now=now
            )
            item["sprint"] = info.active
            item["days_to_exam"] = info.days_left
            card_bucket: Literal["due", "upcoming"] = "upcoming" if due_at > now else "due"
            sort_key = rank_key(info, due_at, item["fsrs_stability"]) + (1,)
            all_entries.append(
                _QueueEntry(
                    sort_key=sort_key,
                    item=item,
                    card_payload=payload,
                    bucket=card_bucket,
                    due_ts=due_at.timestamp(),
                )
            )

    new_candidates.sort(key=lambda entry: entry[0])
    admit_new_count = max(0, new_cards)
    for _key, item, payload, when, info in new_candidates[:admit_new_count]:
        item["sprint"] = info.active
        item["days_to_exam"] = info.days_left
        sort_key = rank_key(info, when, item["fsrs_stability"]) + (1,)
        all_entries.append(
            _QueueEntry(
                sort_key=sort_key,
                item=item,
                card_payload=payload,
                bucket="due",
                due_ts=when.timestamp(),
            )
        )
    cards_held_back = max(0, len(new_candidates) - admit_new_count)

    # --- Step 2: 合并双轨、排序与拆桶 ----------------------------------------
    all_entries.sort(key=lambda entry: entry.sort_key)
    due_entries = [entry for entry in all_entries if entry.bucket == "due"]
    upcoming_entries = [entry for entry in all_entries if entry.bucket == "upcoming"]
    raw_due_total = len(due_entries)

    # --- Step 3: （可选）due 题目同知识点防雪崩折叠 ----------------------------
    collapsed_by_concept = 0
    if max_per_concept is not None and max_per_concept >= 1:
        due_entries, collapsed_by_concept = _collapse_due_problems_by_concept(
            due_entries,
            max_per_concept,
        )

    # --- Step 4: （可选）due 多课公平配额 ------------------------------------
    if course_quota:
        due_entries = _interleave_by_course_quota(due_entries, sprint_by_course)

    # --- Step 5: （可选）due 每日时间预算裁剪 ---------------------------------
    deferred_by_budget = 0
    if budget_minutes is not None and budget_minutes > 0:
        due_entries, deferred_by_budget = _clip_by_time_budget(due_entries, budget_minutes)

    # --- Step 6: 应用 limit 裁剪 --------------------------------------------
    has_new_strategy = (
        max_per_concept is not None
        or bool(course_quota)
        or budget_minutes is not None
    )
    if not has_new_strategy:
        # 100% 兼容旧版语义：仅对题目轨总数施加 limit（优先保留最早到期的题目），不影响闪卡
        problem_entries = [
            e for e in (due_entries + upcoming_entries) if e.item.get("kind") == "problem"
        ]
        if len(problem_entries) > limit:
            problem_entries_by_due = sorted(
                problem_entries,
                key=lambda e: (e.due_ts, float(e.item.get("fsrs_stability") or 0.0)),
            )
            allowed_problem_ids = {
                e.item["problem_id"] for e in problem_entries_by_due[:limit]
            }
            due_entries = [
                e
                for e in due_entries
                if e.item.get("kind") != "problem" or e.item["problem_id"] in allowed_problem_ids
            ]
            upcoming_entries = [
                e
                for e in upcoming_entries
                if e.item.get("kind") != "problem" or e.item["problem_id"] in allowed_problem_ids
            ]
    else:
        if len(due_entries) > limit:
            deferred_by_budget += len(due_entries) - limit
            due_entries = due_entries[:limit]

    # --- Step 7: 最终一次性派生聚合（100% 自洽，零脱节） -----------------------
    due = [entry.item for entry in due_entries]
    upcoming = [entry.item for entry in upcoming_entries]
    cards_payload = [
        entry.card_payload
        for entry in (due_entries + upcoming_entries)
        if entry.card_payload is not None
    ]

    by_course: dict[str, dict[str, Any]] = {}
    course_est_seconds: dict[str, int] = {}

    def course_bucket(
        cid: str,
        name: str | None,
        *,
        source_type: str = "course",
        problem_set_id_str: str | None = None,
    ) -> dict[str, Any]:
        info = sprint_by_course.get(cid)
        entry = by_course.setdefault(
            cid,
            {
                "course_id": cid,
                "course_name": name,
                "source_type": source_type,
                "problem_set_id": problem_set_id_str,
                "due": 0,
                "overdue": 0,
                "upcoming": 0,
                "cards_due": 0,
                "est_minutes": 0,
                "sprint": info.active if info is not None else False,
                "days_to_exam": info.days_left if info is not None else None,
            },
        )
        return entry

    for entry in due_entries:
        item = entry.item
        cid_str = _entry_bucket_key(item)
        cb = course_bucket(
            cid_str,
            item.get("course_name"),
            source_type=item.get("source_type") or "course",
            problem_set_id_str=item.get("problem_set_id") if item.get("source_type") == "problem_set" else None,
        )
        course_est_seconds[cid_str] = course_est_seconds.get(cid_str, 0) + int(item.get("est_seconds") or 0)
        if item["kind"] == "problem":
            cb["due"] += 1
            if item.get("overdue"):
                cb["overdue"] += 1
        else:
            cb["cards_due"] += 1

    for entry in upcoming_entries:
        item = entry.item
        cid_str = _entry_bucket_key(item)
        cb = course_bucket(
            cid_str,
            item.get("course_name"),
            source_type=item.get("source_type") or "course",
            problem_set_id_str=item.get("problem_set_id") if item.get("source_type") == "problem_set" else None,
        )
        course_est_seconds[cid_str] = course_est_seconds.get(cid_str, 0) + int(item.get("est_seconds") or 0)
        if item["kind"] == "problem":
            cb["upcoming"] += 1
        else:
            cb["cards_due"] += 1
            cb["upcoming"] += 1

    for cid_str, cb in by_course.items():
        sec = course_est_seconds.get(cid_str, 0)
        cb["est_minutes"] = int(math.ceil(sec / 60.0)) if sec else 0

    problem_due = [item for item in due if item["kind"] == "problem"]
    card_due = [item for item in due if item["kind"] == "card"]
    est_seconds = sum(int(item["est_seconds"]) for item in due + upcoming)

    return {
        "generated_at": now.isoformat(),
        "counts": {
            "due": len(problem_due),
            "overdue": sum(1 for item in problem_due if item["overdue"]),
            "upcoming": len([item for item in upcoming if item["kind"] == "problem"]),
            "cards_due": len(card_due),
            "cards_new": sum(1 for item in card_due if item.get("new")),
            "cards_held_back": cards_held_back,
            "total_due": len(due),
            "collapsed_by_concept": collapsed_by_concept,
            "deferred_by_budget": deferred_by_budget,
            "suspended_excluded": suspended_excluded,
            "out_of_scope_excluded": out_of_scope_excluded,
            "raw_due_total": raw_due_total,
        },
        "budget": {
            "budget_minutes": budget_minutes,
            "max_per_concept": max_per_concept,
            "course_quota": course_quota,
            "raw_due_total": raw_due_total,
            "collapsed_by_concept": collapsed_by_concept,
            "deferred_by_budget": deferred_by_budget,
            "suspended_excluded": suspended_excluded,
            "out_of_scope_excluded": out_of_scope_excluded,
        },
        "est_minutes": int(math.ceil(est_seconds / 60.0)) if est_seconds else 0,
        "due": due,
        "upcoming": upcoming,
        "cards": cards_payload,
        "cards_implemented": True,
        "sprint": {
            "enabled": sprint,
            "active": any(info.active for info in sprint_by_course.values()),
            "courses": [
                {
                    "course_id": cid,
                    "course_name": sprint_names.get(cid),
                    "exam_date": info.exam_date.isoformat() if info.exam_date else None,
                    "days_to_exam": info.days_left,
                    "window_days": info.window_days,
                }
                for cid, info in sorted(sprint_by_course.items())
                if info.active
            ],
        },
        "by_course": sorted(
            by_course.values(),
            key=lambda entry: (
                -entry["due"] - entry["cards_due"],
                -entry["overdue"],
                entry["course_name"] or "",
            ),
        ),
        "observability": {
            "scheduling_mode": effective_mode,
            "study_day": study_day.isoformat(),
            "day_cutoff_hour": cutoff_hour,
            "timezone": tz_name,
            "concepts_due": concept_selection.concepts_due,
            "concepts_upcoming": concept_selection.concepts_upcoming,
            "concepts_without_problem": concept_selection.concepts_without_problem,
            "problems_without_concept": concept_selection.problems_without_concept,
            "cooldown_conflicts": concept_selection.cooldown_conflicts,
            "deduplicated_by_shared_problem": concept_selection.deduplicated_by_shared_problem,
            "needs_variant_count": concept_selection.needs_variant_count,
            "concept_stuck_max_days": concept_selection.concept_stuck_max_days,
            "queue_empty_alert": bool(concept_selection.concepts_due > 0 and len(problem_due) == 0),
        },
    }
