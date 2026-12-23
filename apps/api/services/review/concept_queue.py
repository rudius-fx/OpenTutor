"""M1c 概念驱动今日队列只读选择器与影子对账（100% 只读，绝不写库）。

核心职责：
1. 按课程级 ``Course.metadata_["concept_scheduling_enabled"]`` 或全局 ``settings.concept_scheduling_enabled``
   判定课程是否启用概念驱动调度；
2. 基于本地 04:00 日切时钟与两段式谓词（``due_date <= today AND (retry_at IS NULL OR retry_at <= now)``）
   筛选到期与即将到期概念；
3. 按 P3 确定性 4 级优先级为每个概念挑选代表题（未掌握错题 > 非冷却题 > 降级原题 > 无可用题观测），
   并支持跨概念同题去重后的次优候选回退（不误计 ``concepts_without_problem``）；
4. 提供 ``build_shadow_diff`` 只读影子对账，便于灰度开启前对比题目轨与概念轨队列差异。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Literal
import uuid

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.datetime_utils import as_utc
from libs.schedule_clock import (
    horizon_study_day,
    normalize_cutoff_hour,
    overdue_days_for_date,
    study_day_cutoff_utc,
    study_day_for,
)
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptAnchor, ConceptMastery, KnowledgeNode
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.loom_mastery import extract_problem_concept_names
from services.practice.source_policy import (
    extract_note_coverage,
    is_daily_eligible_priority,
    problem_source_category,
    problem_source_weight,
)
from services.practice.question_types import get_est_seconds, get_question_type_spec
from services.sprint import SprintInfo, rank_key


def is_concept_scheduling_enabled(course: Course) -> bool:
    """判定单门课程是否启用概念驱动调度（课程 metadata 覆盖优先于全局开关）。"""
    meta = course.metadata_ if isinstance(course.metadata_, dict) else {}
    raw = meta.get("concept_scheduling_enabled")
    if isinstance(raw, bool):
        return raw
    return bool(settings.concept_scheduling_enabled)


@dataclass
class ConceptQueueSelection:
    """概念轨只读收集结果（直接合入 queue_builder Step 2–7）。"""

    entries: list[dict[str, Any]]
    suspended_excluded: int = 0
    out_of_scope_excluded: int = 0
    concepts_due: int = 0
    concepts_upcoming: int = 0
    concepts_without_problem: int = 0
    problems_without_concept: int = 0
    cooldown_conflicts: int = 0
    deduplicated_by_shared_problem: int = 0
    needs_variant_count: int = 0
    concept_stuck_max_days: int = 0


def _effective_due_date(
    cm: ConceptMastery,
    *,
    tz_name: str | None = None,
    cutoff_hour: int | None = None,
) -> date | None:
    if cm.due_date is not None:
        return cm.due_date
    if cm.next_review_at is not None:
        return study_day_for(cm.next_review_at, tz_name=tz_name, cutoff_hour=cutoff_hour)
    return None


def _pick_representative_problem(
    available: list[PracticeProblem],
    *,
    srs_by_pid: dict[uuid.UUID, ProblemSRS],
    unmastered_wa_pids: set[uuid.UUID],
    now: datetime,
) -> tuple[PracticeProblem, Literal["wrong_answer", "fresh", "degraded_cooldown"]]:
    """在候选池中按 P3 确定性优先级选出 1 道代表题。"""
    # 1. 有未掌握错题（忽略冷却）
    wa_candidates = [p for p in available if p.id in unmastered_wa_pids]
    if wa_candidates:
        wa_candidates.sort(
            key=lambda p: (
                -problem_source_weight(p.source, p.problem_metadata),
                0 if p.parent_problem_id is not None else 1,
                str(p.id),
            )
        )
        return wa_candidates[0], "wrong_answer"

    # 2. 非冷却题（无 ProblemSRS 或 next_review_at <= now）
    fresh_candidates: list[PracticeProblem] = []
    cooldown_candidates: list[PracticeProblem] = []
    for p in available:
        srs = srs_by_pid.get(p.id)
        if srs is None or srs.next_review_at is None or as_utc(srs.next_review_at) <= now:
            fresh_candidates.append(p)
        else:
            cooldown_candidates.append(p)

    if fresh_candidates:
        def _fresh_key(p: PracticeProblem) -> tuple:
            srs = srs_by_pid.get(p.id)
            last_rev = as_utc(srs.last_reviewed_at).timestamp() if (srs and srs.last_reviewed_at) else -1.0
            return (
                -problem_source_weight(p.source, p.problem_metadata),
                0 if p.parent_problem_id is not None else 1,
                last_rev,
                str(p.id),
            )

        fresh_candidates.sort(key=_fresh_key)
        return fresh_candidates[0], "fresh"

    # 3. 降级原题（全部在冷却中，选最快结束冷却的一题）
    cooldown_candidates.sort(
        key=lambda p: (
            as_utc(srs_by_pid[p.id].next_review_at).timestamp()
            if (p.id in srs_by_pid and srs_by_pid[p.id].next_review_at is not None)
            else 0.0,
            str(p.id),
        )
    )
    return cooldown_candidates[0], "degraded_cooldown"


async def collect_concept_queue_entries(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    courses: list[Course],
    now: datetime,
    ahead_hours: int,
    exclude_suspended: bool,
    exclude_out_of_scope: bool,
    sprint_lookup: Callable[[Course, date], SprintInfo],
    tz_name: str | None = None,
    cutoff_hour: int | None = None,
) -> ConceptQueueSelection:
    """为启用了概念调度的课程只读构建待合并队列条目与观测指标。"""
    selection = ConceptQueueSelection(entries=[])
    if not courses:
        return selection

    course_by_id = {c.id: c for c in courses}
    course_ids = list(course_by_id.keys())
    today = study_day_for(now, tz_name=tz_name, cutoff_hour=cutoff_hour)
    horizon_day = horizon_study_day(now, ahead_hours, tz_name=tz_name, cutoff_hour=cutoff_hour)
    horizon_dt = now + timedelta(hours=max(0, ahead_hours))

    # 1. 查询课程下所有概念节点 + 用户 ConceptMastery + 多锚点
    nodes = (
        await db.execute(
            select(KnowledgeNode).where(KnowledgeNode.course_id.in_(course_ids))
        )
    ).scalars().all()
    if not nodes:
        return selection

    node_by_id = {n.id: n for n in nodes}
    node_ids = list(node_by_id.keys())

    mastery_rows = (
        await db.execute(
            select(ConceptMastery).where(
                ConceptMastery.user_id == user_id,
                ConceptMastery.knowledge_node_id.in_(node_ids),
            )
        )
    ).scalars().all()

    anchors = (
        await db.execute(
            select(ConceptAnchor).where(ConceptAnchor.knowledge_node_id.in_(node_ids))
        )
    ).scalars().all()
    anchor_nodes_by_kn: dict[uuid.UUID, set[uuid.UUID]] = {}
    for anchor in anchors:
        anchor_nodes_by_kn.setdefault(anchor.knowledge_node_id, set()).add(anchor.content_node_id)
    for node in nodes:
        if node.content_node_id is not None:
            anchor_nodes_by_kn.setdefault(node.id, set()).add(node.content_node_id)

    # 2. 一次性查询目标课程所有未归档可见题目（含已挂载题集 + 实时可读性 + 排除单题隐藏）、冷却态 ProblemSRS、未掌握 WrongAnswer
    from models.problem_set import CourseProblemBinding, CourseProblemSet, ProblemSet
    from services.practice.problem_repo import effective_problem_content_node_id

    mount_rows = (
        await db.execute(
            select(CourseProblemSet.course_id, CourseProblemSet.problem_set_id)
            .join(ProblemSet, ProblemSet.id == CourseProblemSet.problem_set_id)
            .where(
                CourseProblemSet.course_id.in_(course_ids),
                ProblemSet.is_archived.is_(False),
                or_(
                    ProblemSet.owner_id == user_id,
                    ProblemSet.visibility.in_(("internal_public", "guest_public")),
                ),
            )
        )
    ).all()
    courses_by_set: dict[uuid.UUID, list[uuid.UUID]] = {}
    mounted_set_ids: set[uuid.UUID] = set()
    for m_cid, m_psid in mount_rows:
        mounted_set_ids.add(m_psid)
        courses_by_set.setdefault(m_psid, []).append(m_cid)

    binding_rows = (
        await db.execute(
            select(CourseProblemBinding).where(CourseProblemBinding.course_id.in_(course_ids))
        )
    ).scalars().all()
    binding_by_pair: dict[tuple[uuid.UUID, uuid.UUID], CourseProblemBinding] = {
        (b.course_id, b.problem_id): b for b in binding_rows
    }

    prob_filters = [
        and_(PracticeProblem.course_id.in_(course_ids), PracticeProblem.problem_set_id.is_(None))
    ]
    if mounted_set_ids:
        prob_filters.append(PracticeProblem.problem_set_id.in_(list(mounted_set_ids)))
    problems = (
        await db.execute(
            select(PracticeProblem).where(
                or_(*prob_filters),
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).scalars().all()

    problem_ids = [p.id for p in problems]
    srs_by_pid: dict[uuid.UUID, ProblemSRS] = {}
    unmastered_wa_pids: set[uuid.UUID] = set()
    if problem_ids:
        srs_rows = (
            await db.execute(
                select(ProblemSRS).where(
                    ProblemSRS.user_id == user_id,
                    ProblemSRS.problem_id.in_(problem_ids),
                )
            )
        ).scalars().all()
        srs_by_pid = {row.problem_id: row for row in srs_rows}

        wa_rows = (
            await db.execute(
                select(WrongAnswer.problem_id).where(
                    WrongAnswer.user_id == user_id,
                    WrongAnswer.problem_id.in_(problem_ids),
                    WrongAnswer.mastered.is_(False),
                )
            )
        ).scalars().all()
        unmastered_wa_pids = set(wa_rows)

    # 3. 建立 (course_id, canonical_concept) -> eligible problems 与 (course_id, effective_content_node_id) 兜底映射
    known_canonicals_by_course: dict[uuid.UUID, set[str]] = {}
    for node in nodes:
        canon = node.canonical_name or canonicalize_concept_name(node.name)
        if canon:
            known_canonicals_by_course.setdefault(node.course_id, set()).add(canon)

    from services.practice.exam_shield import compute_exam_shield_context

    shield_ctx = await compute_exam_shield_context(
        db,
        user_id=user_id,
        is_guest=False,
        problem_ids=[p.id for p in problems],
        course_ids=list(course_by_id.keys()),
    )

    problems_by_canon: dict[tuple[uuid.UUID, str], list[PracticeProblem]] = {}
    problems_by_cnode: dict[tuple[uuid.UUID, uuid.UUID], list[PracticeProblem]] = {}
    for p in problems:
        if not get_question_type_spec(p.question_type).supports_auto_grading:
            continue
        meta = p.problem_metadata if isinstance(p.problem_metadata, dict) else {}
        if shield_ctx.is_shielded(p.id):
            continue
        p_srs = srs_by_pid.get(p.id)
        if exclude_suspended and bool(p_srs is not None and p_srs.review_suspended):
            selection.suspended_excluded += 1
            continue
        coverage = extract_note_coverage(meta)
        if exclude_out_of_scope and coverage is not None and coverage.get("status") == "out_of_scope":
            selection.out_of_scope_excluded += 1
            continue

        target_cids: list[uuid.UUID] = []
        if p.problem_set_id is not None and p.problem_set_id in courses_by_set:
            target_cids = list(courses_by_set[p.problem_set_id])
        elif p.course_id is not None and p.course_id in course_by_id:
            target_cids = [p.course_id]

        kps = extract_problem_concept_names(p.knowledge_points)
        for cid in target_cids:
            binding = binding_by_pair.get((cid, p.id))
            if binding is not None and binding.is_hidden:
                continue
            eff_nid = effective_problem_content_node_id(cid, p, binding)
            matched_any_concept = False
            course_canons = known_canonicals_by_course.get(cid, set())
            for kp in kps:
                canon = canonicalize_concept_name(kp)
                if canon:
                    problems_by_canon.setdefault((cid, canon), []).append(p)
                    if canon in course_canons:
                        matched_any_concept = True
            if not kps and eff_nid is not None:
                problems_by_cnode.setdefault((cid, eff_nid), []).append(p)
            if not matched_any_concept and (not kps or eff_nid is None):
                selection.problems_without_concept += 1

    # 4. 筛选 due / upcoming 概念并按优先级排序
    due_or_upcoming: list[tuple[ConceptMastery, KnowledgeNode, Course, date, Literal["due", "upcoming"], bool, int]] = []
    for cm in mastery_rows:
        node = node_by_id.get(cm.knowledge_node_id)
        if node is None:
            continue
        course = course_by_id.get(node.course_id)
        if course is None:
            continue
        if cm.needs_variant:
            selection.needs_variant_count += 1
        if exclude_suspended and cm.review_suspended:
            selection.suspended_excluded += 1
            continue

        eff_due = _effective_due_date(cm, tz_name=tz_name, cutoff_hour=cutoff_hour)
        if eff_due is None:
            continue

        retry_at = as_utc(cm.retry_at) if cm.retry_at is not None else None
        is_due = eff_due <= today and (retry_at is None or retry_at <= now)
        is_upcoming = (not is_due) and (
            (eff_due <= horizon_day and (retry_at is None or retry_at <= horizon_dt))
            or (retry_at is not None and retry_at <= horizon_dt)
        )
        if not is_due and not is_upcoming:
            continue

        bucket: Literal["due", "upcoming"] = "due" if is_due else "upcoming"
        is_overdue, overdue_days = overdue_days_for_date(eff_due, today)
        if is_due:
            selection.concepts_due += 1
            if overdue_days > selection.concept_stuck_max_days:
                selection.concept_stuck_max_days = overdue_days
        else:
            selection.concepts_upcoming += 1

        due_or_upcoming.append((cm, node, course, eff_due, bucket, is_overdue, overdue_days))

    # 确定性优先级：due 优先于 upcoming，逾期天数降序，stability 升序，concept_id 升序
    due_or_upcoming.sort(
        key=lambda row: (
            0 if row[4] == "due" else 1,
            -row[6],
            float(row[0].stability_days or 0.0),
            str(row[1].id),
        )
    )

    used_problem_ids: set[uuid.UUID] = set()

    for cm, node, course, eff_due, bucket, is_overdue, overdue_days in due_or_upcoming:
        canon = node.canonical_name or canonicalize_concept_name(node.name)
        pool: list[PracticeProblem] = list(problems_by_canon.get((course.id, canon), []))
        if not pool:
            # 兜底：匹配挂在同内容节点/锚点下但无 knowledge_points 的题目
            seen_ids: set[uuid.UUID] = set()
            for cnode_id in anchor_nodes_by_kn.get(node.id, set()):
                for candidate in problems_by_cnode.get((course.id, cnode_id), []):
                    if candidate.id not in seen_ids:
                        seen_ids.add(candidate.id)
                        pool.append(candidate)

        if not pool:
            if bucket == "due":
                selection.concepts_without_problem += 1
            continue

        available = [p for p in pool if p.id not in used_problem_ids]
        if not available:
            if bucket == "due":
                selection.deduplicated_by_shared_problem += 1
            continue

        chosen, selection_mode = _pick_representative_problem(
            available,
            srs_by_pid=srs_by_pid,
            unmastered_wa_pids=unmastered_wa_pids,
            now=now,
        )
        used_problem_ids.add(chosen.id)
        if bucket == "due" and selection_mode == "degraded_cooldown":
            selection.cooldown_conflicts += 1

        info = sprint_lookup(course, today)
        srs = srs_by_pid.get(chosen.id)
        retry_at = as_utc(cm.retry_at) if cm.retry_at is not None else None
        if retry_at is not None and study_day_for(retry_at, tz_name=tz_name, cutoff_hour=cutoff_hour) <= today:
            when = retry_at
        else:
            when = study_day_cutoff_utc(eff_due, tz_name=tz_name, cutoff_hour=cutoff_hour)

        reviews = cm.practice_count or 0
        accuracy = (cm.correct_count / reviews) if reviews else None
        stability = round(cm.stability_days or 0.0, 3)
        difficulty = round(cm.fsrs_difficulty or 5.0, 2)

        item: dict[str, Any] = {
            "kind": "problem",
            "problem_id": str(chosen.id),
            "course_id": str(course.id),
            "course_name": course.name,
            "content_node_id": str(chosen.content_node_id) if chosen.content_node_id else None,
            "question_type": chosen.question_type,
            "question": chosen.question,
            "options": chosen.options,
            "knowledge_points": chosen.knowledge_points or [node.name],
            "fsrs_state": "relearning" if (cm.learning_step or 0) > 0 else ("review" if reviews > 0 else "new"),
            "fsrs_stability": stability,
            "fsrs_difficulty": difficulty,
            "fsrs_reps": reviews,
            "fsrs_lapses": cm.wrong_count or 0,
            "due_at": when.isoformat(),
            "last_reviewed_at": (
                as_utc(cm.last_practiced_at).isoformat() if cm.last_practiced_at else None
            ),
            "overdue": is_overdue,
            "overdue_days": float(overdue_days),
            "total_reviews": reviews,
            "total_correct": cm.correct_count or 0,
            "accuracy": accuracy,
            "est_seconds": get_est_seconds(chosen.question_type),
            "source_category": problem_source_category(chosen.source),
            "source_weight": problem_source_weight(chosen.source, chosen.problem_metadata),
            "review_suspended": bool(cm.review_suspended),
            "collapsed_count": 0,
            "concept_label": node.name,
            # M1c 概念驱动附加字段
            "concept_id": str(node.id),
            "concept_name": node.name,
            "concept_due_date": eff_due.isoformat(),
            "selection_mode": selection_mode,
            "learning_step": cm.learning_step or 0,
            "problem_in_cooldown": bool(
                srs is not None and srs.next_review_at is not None and as_utc(srs.next_review_at) > now
            ),
            "sprint": info.active,
            "days_to_exam": info.days_left,
        }

        sort_key = rank_key(info, when, stability) + (0,)
        selection.entries.append(
            {
                "sort_key": sort_key,
                "item": item,
                "bucket": bucket,
                "due_ts": when.timestamp(),
                "concept_key": (str(course.id), f"concept:{node.id}"),
            }
        )

    return selection


async def build_shadow_diff(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
    limit: int = 200,
    ahead_hours: int = 0,
    sprint: bool = True,
    budget_minutes: int | None = None,
    max_per_concept: int | None = None,
    course_quota: bool = False,
    exclude_suspended: bool = True,
    exclude_out_of_scope: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """只读影子对账：同时运行题目轨与概念轨队列，输出差异报告与观测指标（100% 只读）。"""
    from services.review.queue_builder import build_today_queue
    from services.spaced_repetition.retention import resolve_user_scheduling_prefs

    now_dt = as_utc(now) if now is not None else datetime.now(timezone.utc)
    prefs = await resolve_user_scheduling_prefs(db, user_id)
    common_kwargs: dict[str, Any] = {
        "user_id": user_id,
        "limit": limit,
        "course_id": course_id,
        "ahead_hours": ahead_hours,
        "new_cards": 0,
        "sprint": sprint,
        "budget_minutes": budget_minutes,
        "max_per_concept": max_per_concept,
        "course_quota": course_quota,
        "exclude_suspended": exclude_suspended,
        "exclude_out_of_scope": exclude_out_of_scope,
        "now": now_dt,
    }

    problem_q = await build_today_queue(db, scheduling_mode="problem", **common_kwargs)
    concept_q = await build_today_queue(db, scheduling_mode="concept", **common_kwargs)

    problem_ids = [
        item["problem_id"] for item in problem_q["due"] if item.get("kind") == "problem"
    ]
    concept_problem_ids = [
        item["problem_id"] for item in concept_q["due"] if item.get("kind") == "problem"
    ]
    concept_ids = [
        item.get("concept_id")
        for item in concept_q["due"]
        if item.get("kind") == "problem" and item.get("concept_id")
    ]

    p_set = set(problem_ids)
    c_set = set(concept_problem_ids)

    return {
        "generated_at": now_dt.isoformat(),
        "study_day": study_day_for(
            now_dt, tz_name=prefs.schedule_timezone, cutoff_hour=prefs.day_cutoff_hour,
        ).isoformat(),
        "day_cutoff_hour": prefs.day_cutoff_hour,
        "timezone": prefs.schedule_timezone,
        "global_concept_scheduling_enabled": settings.concept_scheduling_enabled,
        "problem_queue": {
            "due_count": len(problem_ids),
            "overdue_count": problem_q["counts"]["overdue"],
            "problem_ids": problem_ids,
        },
        "concept_queue": {
            "due_count": len(concept_problem_ids),
            "overdue_count": concept_q["counts"]["overdue"],
            "problem_ids": concept_problem_ids,
            "concept_ids": concept_ids,
        },
        "diff": {
            "overlap_count": len(p_set & c_set),
            "overlap_problem_ids": sorted(p_set & c_set),
            "only_in_problem_queue": sorted(p_set - c_set),
            "only_in_concept_queue": sorted(c_set - p_set),
        },
        "observability": concept_q.get("observability", {}),
    }
