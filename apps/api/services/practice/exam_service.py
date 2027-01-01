"""D20 模拟考试领域服务：手动组卷、限时计时、整卷交卷判分与成绩复盘。

核心约束：
1. 复用 ``QuizRound(kind="exam")`` 与 ``QuizRoundItem``，零 DB Schema 变更；
2. 开放 ``past_exam`` / ``predicted`` / ``mock`` 等全部五级来源，强制排除归档、诊断、不可自动判分与 AI ``staging`` 题；
3. 防泄题（D23）：``start`` / ``active`` 仅返回白名单题面字段，严禁返回 ``correct_answer`` / ``explanation``；
4. 两阶段交卷：阶段 A 只读判分（空白题直判错不调 LLM），阶段 B 短事务条件原子更新 ``QuizRound``、
   ``QuizRoundItem``、``PracticeResult``、``WrongAnswer``、``ProblemSRS`` 与 ``ConceptMastery``（经单写者）。
"""

from __future__ import annotations

import logging
import random
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from libs.exceptions import ConflictError, NotFoundError, ValidationError
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.ingestion import WrongAnswer
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_set import ProblemSet
from models.quiz_round import QuizRound, QuizRoundItem
from models.user import User
from services.course_access import get_course_for_read_or_404
from services.practice.problem_repo import course_visible_problem_filter
from services.problem_sets.access import get_problem_set_for_read_or_404
from services.content.subtree import resolve_allowed_node_ids
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.loom_mastery import (
    classify_problem_evidence_mode,
    extract_problem_concept_names,
    record_problem_concept_evidence,
)
from services.practice.exam_papers import (
    ASSET_TYPE_EXAM_ROUND_META,
    get_exam_paper_asset_or_404,
    is_exam_paper_eligible_problem,
)
from services.practice.grading import grade_problem_answer
from services.practice.question_types import (
    expand_question_types_aliases,
    get_question_type_spec,
    normalize_question_type,
)
from services.practice.quiz_rounds import (
    DEFAULT_ROUND_TTL_DAYS,
    abandon_quiz_round,
    expire_stale_rounds,
    is_gradable_problem,
)
from services.practice.source_policy import (
    SOURCE_PRIORITY_ORDER,
    SourcePriority,
    normalize_source_label,
    problem_bank_status,
    problem_source_label,
    problem_source_priority,
    promote_staging_problem_if_needed,
)
from services.progress.tracker import update_quiz_result

logger = logging.getLogger(__name__)

EXAM_GRACE_SECONDS = 300
_TIMED_EXAM_MAX_SPAN = timedelta(hours=12)
_PRIORITY_RANK = {p: idx for idx, p in enumerate(SOURCE_PRIORITY_ORDER)}


async def _authorize_exam_round_or_404(
    db: AsyncSession,
    round_obj: QuizRound,
    user: User,
) -> None:
    """按轮次作用域校验读权限（兼容课程模考与独立题目集套卷模考）。"""
    if round_obj.course_id is not None:
        await get_course_for_read_or_404(db, round_obj.course_id, user=user)
        return
    if round_obj.problem_set_id is not None:
        await get_problem_set_for_read_or_404(db, round_obj.problem_set_id, user)
        return
    raise NotFoundError("Exam round not found")


def _derive_time_limit_minutes(round_obj: QuizRound) -> int | None:
    """根据 created_at 与 expires_at 差值推导是否限时考试（<=12h 视为限时，7d TTL 为不限时）。"""
    if round_obj.expires_at is None or round_obj.created_at is None:
        return None
    span = as_utc(round_obj.expires_at) - as_utc(round_obj.created_at)
    if timedelta(seconds=0) < span <= _TIMED_EXAM_MAX_SPAN:
        return max(1, round(span.total_seconds() / 60.0))
    return None


def _compute_elapsed_seconds(round_obj: QuizRound) -> int | None:
    if round_obj.created_at is None or round_obj.completed_at is None:
        return None
    delta = (as_utc(round_obj.completed_at) - as_utc(round_obj.created_at)).total_seconds()
    return max(0, int(delta))


def _compute_timed_out(round_obj: QuizRound, ref_time: datetime | None = None) -> bool:
    if _derive_time_limit_minutes(round_obj) is None or round_obj.expires_at is None:
        return False
    check_dt = as_utc(ref_time) if ref_time is not None else (
        as_utc(round_obj.completed_at) if round_obj.completed_at is not None else datetime.now(timezone.utc)
    )
    return check_dt > as_utc(round_obj.expires_at)


async def _load_single_round_meta(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
) -> GeneratedAsset | None:
    """并发安全读取单场考试的 exam_round_meta（按更新时间倒序取最新 1 条，永不抛 MultipleResultsFound）。"""
    return (
        await db.execute(
            select(GeneratedAsset)
            .where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == ASSET_TYPE_EXAM_ROUND_META,
                GeneratedAsset.batch_id == round_id,
                GeneratedAsset.is_archived.is_(False),
            )
            .order_by(GeneratedAsset.updated_at.desc(), GeneratedAsset.created_at.desc())
            .limit(1)
        )
    ).scalars().first()


async def _load_round_meta_map(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_ids: list[uuid.UUID],
) -> dict[uuid.UUID, GeneratedAsset]:
    """单条 IN 查询批量加载多场考试的 exam_round_meta（零 N+1）。"""
    if not round_ids:
        return {}
    rows = (
        await db.execute(
            select(GeneratedAsset)
            .where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == ASSET_TYPE_EXAM_ROUND_META,
                GeneratedAsset.batch_id.in_(round_ids),
                GeneratedAsset.is_archived.is_(False),
            )
            .order_by(GeneratedAsset.updated_at.desc(), GeneratedAsset.created_at.desc())
        )
    ).scalars().all()
    out: dict[uuid.UUID, GeneratedAsset] = {}
    for row in rows:
        out.setdefault(row.batch_id, row)
    return out


async def _load_candidate_exam_problems(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    content_node_ids: list[uuid.UUID] | None = None,
    concept_ids: list[uuid.UUID] | None = None,
    question_types: list[str] | None = None,
    difficulty_layers: list[int] | None = None,
    source_priorities: list[SourcePriority] | None = None,
    source_labels: list[str] | None = None,
    unanswered_only: bool = False,
) -> list[PracticeProblem]:
    """按多条件加载可用于模拟考试的正式可判题目列表。"""
    from services.practice.problem_repo import (
        effective_content_node_expr,
        left_join_course_binding,
    )

    stmt = left_join_course_binding(select(PracticeProblem), course_id).where(
        course_visible_problem_filter(course_id),
        PracticeProblem.is_archived.is_(False),
        PracticeProblem.is_diagnostic.is_(False),
    )

    if content_node_ids:
        allowed_nodes: set[uuid.UUID] = set()
        for cid in dict.fromkeys(content_node_ids):
            subtree = await resolve_allowed_node_ids(
                db, course_id, cid, include_descendants=True
            )
            if subtree:
                allowed_nodes.update(subtree)
        if not allowed_nodes:
            return []
        stmt = stmt.where(effective_content_node_expr(course_id).in_(list(allowed_nodes)))

    if question_types:
        qtypes = [qt.strip() for qt in question_types if qt and qt.strip()]
        if qtypes:
            expanded_qtypes = expand_question_types_aliases(qtypes)
            if expanded_qtypes:
                stmt = stmt.where(PracticeProblem.question_type.in_(expanded_qtypes))

    if difficulty_layers:
        stmt = stmt.where(PracticeProblem.difficulty_layer.in_(difficulty_layers))

    rows = (
        await db.execute(
            stmt.order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
        )
    ).scalars().all()

    if not rows:
        return []

    target_canonicals: set[str] | None = None
    if concept_ids:
        k_rows = (
            await db.execute(
                select(KnowledgeNode.name, KnowledgeNode.canonical_name).where(
                    KnowledgeNode.course_id == course_id,
                    KnowledgeNode.id.in_(list(dict.fromkeys(concept_ids))),
                )
            )
        ).all()
        target_canonicals = {
            canonicalize_concept_name(canon or name)
            for name, canon in k_rows
            if canonicalize_concept_name(canon or name)
        }
        if not target_canonicals:
            return []

    priority_set = set(source_priorities) if source_priorities else None
    label_set = (
        {normalize_source_label(x).lower() for x in source_labels if normalize_source_label(x)}
        if source_labels
        else None
    )

    filtered: list[PracticeProblem] = []
    for prob in rows:
        if not is_gradable_problem(prob):
            continue
        if problem_bank_status(prob.source, prob.problem_metadata) != "in_bank":
            continue
        prio = problem_source_priority(prob.source, prob.problem_metadata)
        if priority_set is not None and prio not in priority_set:
            continue
        if label_set is not None:
            p_lbl = problem_source_label(prob.problem_metadata)
            if not p_lbl or p_lbl.lower() not in label_set:
                continue
        if target_canonicals is not None:
            kps = extract_problem_concept_names(prob.knowledge_points)
            if not any(canonicalize_concept_name(kp) in target_canonicals for kp in kps):
                continue
        filtered.append(prob)

    if unanswered_only and filtered:
        pids = [p.id for p in filtered]
        answered_ids = set(
            (
                await db.execute(
                    select(PracticeResult.problem_id)
                    .where(
                        PracticeResult.user_id == user_id,
                        PracticeResult.problem_id.in_(pids),
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        filtered = [p for p in filtered if p.id not in answered_ids]

    return filtered


def _select_problems_for_exam(
    candidates: list[PracticeProblem],
    *,
    total_count: int,
    difficulty_quotas: dict[str, int] | None = None,
) -> list[PracticeProblem]:
    """按五级来源优先级分层随机抽题；若提供难度配额则优先按层满足配额。"""
    if not candidates:
        return []

    # 同优先级内打散随机，跨优先级保持真题 > 押题 > 模拟题 > 练习题 > AI 题
    buckets: dict[int, list[PracticeProblem]] = defaultdict(list)
    for prob in candidates:
        prio = problem_source_priority(prob.source, prob.problem_metadata)
        buckets[_PRIORITY_RANK.get(prio, 99)].append(prob)

    ordered: list[PracticeProblem] = []
    for rank in sorted(buckets.keys()):
        group = buckets[rank]
        random.shuffle(group)
        ordered.extend(group)

    if difficulty_quotas:
        selected: list[PracticeProblem] = []
        selected_ids: set[uuid.UUID] = set()
        for lvl_str in ("1", "2", "3"):
            quota = int(difficulty_quotas.get(lvl_str, 0) or 0)
            if quota <= 0:
                continue
            lvl = int(lvl_str)
            picked = [
                p for p in ordered
                if (p.difficulty_layer or 1) == lvl and p.id not in selected_ids
            ][:quota]
            for p in picked:
                selected.append(p)
                selected_ids.add(p.id)
        if selected:
            return selected[: max(1, total_count)]

    return ordered[: max(1, total_count)]


async def _load_chapter_titles(
    db: AsyncSession,
    course_id: uuid.UUID,
    node_ids: set[uuid.UUID],
) -> dict[uuid.UUID, str]:
    if not node_ids:
        return {}
    rows = (
        await db.execute(
            select(CourseContentTree.id, CourseContentTree.title).where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.id.in_(node_ids),
            )
        )
    ).all()
    return {nid: title for nid, title in rows}


async def _serialize_active_exam(
    db: AsyncSession,
    round_obj: QuizRound,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """序列化进行中模拟考试（严格白名单，绝不返回 correct_answer / explanation）。"""
    ref_now = as_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    rows = (
        await db.execute(
            select(QuizRoundItem, PracticeProblem)
            .join(PracticeProblem, QuizRoundItem.problem_id == PracticeProblem.id)
            .where(QuizRoundItem.round_id == round_obj.id)
            .order_by(QuizRoundItem.order_index.asc(), QuizRoundItem.id.asc())
        )
    ).all()

    from services.practice.problem_repo import (
        effective_problem_content_node_id,
        load_course_problem_bindings,
    )

    bindings_by_pid = (
        await load_course_problem_bindings(db, round_obj.course_id, [p.id for _, p in rows])
        if round_obj.course_id is not None
        else {}
    )
    eff_node_by_pid = {
        p.id: (
            effective_problem_content_node_id(round_obj.course_id, p, bindings_by_pid.get(p.id))
            if round_obj.course_id is not None
            else None
        )
        for _, p in rows
    }
    node_ids = {nid for nid in eff_node_by_pid.values() if nid is not None}
    chapter_titles = (
        await _load_chapter_titles(db, round_obj.course_id, node_ids)
        if round_obj.course_id is not None
        else {}
    )
    live_pid_set = {prob.id for _, prob in rows}

    # 读取并按当前存活 QuizRoundItem 动态过滤大题快照与总分
    meta_asset = await _load_single_round_meta(db, user_id=round_obj.user_id, round_id=round_obj.id)
    meta_content = meta_asset.content if (meta_asset and isinstance(meta_asset.content, dict)) else {}
    raw_sections = meta_content.get("sections") if isinstance(meta_content.get("sections"), list) else []
    item_points_raw = meta_content.get("item_points") if isinstance(meta_content.get("item_points"), dict) else {}

    active_sections: list[dict[str, Any]] = []
    sec_by_pid: dict[uuid.UUID, tuple[str, str, float]] = {}
    computed_total_points: float | None = None
    if raw_sections:
        total_pts_acc = 0.0
        for s_idx, sec in enumerate(raw_sections, start=1):
            if not isinstance(sec, dict):
                continue
            sid = str(sec.get("id") or f"sec-{s_idx}")
            stitle = str(sec.get("title") or f"Section {s_idx}")
            sqtype = normalize_question_type(str(sec.get("question_type") or "mc"))
            spts = round(float(sec.get("points_per_question", 1.0) or 1.0), 2)
            kept_pids: list[uuid.UUID] = []
            for raw_pid in sec.get("problem_ids") or []:
                try:
                    pid = uuid.UUID(str(raw_pid))
                except ValueError:
                    continue
                if pid in live_pid_set:
                    kept_pids.append(pid)
                    pts_val = round(float(item_points_raw.get(str(pid), spts)), 2)
                    sec_by_pid[pid] = (sid, stitle, pts_val)
                    total_pts_acc += pts_val
            if kept_pids:
                active_sections.append(
                    {
                        "id": sid,
                        "title": stitle,
                        "question_type": sqtype,
                        "points_per_question": spts,
                        "problem_ids": kept_pids,
                    }
                )
        computed_total_points = round(total_pts_acc, 2)

    time_limit_minutes = _derive_time_limit_minutes(round_obj)
    remaining_seconds: int | None = None
    is_overtime = False
    if time_limit_minutes is not None and round_obj.expires_at is not None:
        raw_rem = int((as_utc(round_obj.expires_at) - ref_now).total_seconds())
        remaining_seconds = max(0, raw_rem)
        is_overtime = raw_rem <= 0

    items = [
        {
            "problem_id": prob.id,
            "order_index": item.order_index,
            "question_type": normalize_question_type(prob.question_type),
            "question": prob.question,
            "options": prob.options if isinstance(prob.options, dict) else None,
            "difficulty_layer": prob.difficulty_layer,
            "source_priority": problem_source_priority(prob.source, prob.problem_metadata),
            "source_label": problem_source_label(prob.problem_metadata),
            "knowledge_points": extract_problem_concept_names(prob.knowledge_points),
            "content_node_id": eff_node_by_pid.get(prob.id),
            "chapter_title": chapter_titles.get(eff_node_by_pid[prob.id]) if eff_node_by_pid.get(prob.id) else None,
            "section_id": sec_by_pid[prob.id][0] if prob.id in sec_by_pid else None,
            "section_title": sec_by_pid[prob.id][1] if prob.id in sec_by_pid else None,
            "max_points": sec_by_pid[prob.id][2] if prob.id in sec_by_pid else None,
        }
        for item, prob in rows
    ]

    raw_paper_id = meta_content.get("paper_id")
    paper_id = uuid.UUID(str(raw_paper_id)) if raw_paper_id else round_obj.section_id

    return {
        "id": round_obj.id,
        "course_id": round_obj.course_id,
        "problem_set_id": round_obj.problem_set_id,
        "section_id": round_obj.section_id,
        "kind": "exam",
        "status": "in_progress",
        "paper_id": paper_id,
        "paper_title": meta_content.get("paper_title"),
        "total_points": computed_total_points,
        "sections": active_sections,
        "created_at": as_utc(round_obj.created_at),
        "expires_at": as_utc(round_obj.expires_at) if round_obj.expires_at is not None else None,
        "time_limit_minutes": time_limit_minutes,
        "remaining_seconds": remaining_seconds,
        "is_overtime": is_overtime,
        "total_count": len(items),
        "items": items,
    }


def _build_breakdown(counts: dict[str, list[int]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key, (total, correct) in counts.items():
        acc = round((correct / total) * 100.0, 1) if total > 0 else 0.0
        out.append({"key": key, "total": total, "correct": correct, "accuracy": acc})
    return out


async def _serialize_exam_report(
    db: AsyncSession,
    round_obj: QuizRound,
    *,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """序列化已完成或已放弃模拟考试的完整成绩单与逐题复盘。"""
    rows = (
        await db.execute(
            select(QuizRoundItem, PracticeProblem)
            .join(PracticeProblem, QuizRoundItem.problem_id == PracticeProblem.id)
            .where(QuizRoundItem.round_id == round_obj.id)
            .order_by(QuizRoundItem.order_index.asc(), QuizRoundItem.id.asc())
        )
    ).all()

    meta_asset = await _load_single_round_meta(db, user_id=round_obj.user_id, round_id=round_obj.id)
    meta_content = meta_asset.content if (meta_asset and isinstance(meta_asset.content, dict)) else {}
    raw_sections = meta_content.get("sections") if isinstance(meta_content.get("sections"), list) else []
    item_points_raw = meta_content.get("item_points") if isinstance(meta_content.get("item_points"), dict) else {}
    overrides_raw = meta_content.get("score_overrides") if isinstance(meta_content.get("score_overrides"), dict) else {}
    manual_problem_ids = {
        str(x) for x in (meta_content.get("manual_problem_ids") or []) if x
    }

    sec_info_by_pid: dict[str, tuple[str, str, str, float]] = {}
    for s_idx, sec in enumerate(raw_sections, start=1):
        if not isinstance(sec, dict):
            continue
        sid = str(sec.get("id") or f"sec-{s_idx}")
        stitle = str(sec.get("title") or f"Section {s_idx}")
        sqtype = normalize_question_type(str(sec.get("question_type") or "mc"))
        spts = round(float(sec.get("points_per_question", 1.0) or 1.0), 2)
        for raw_pid in sec.get("problem_ids") or []:
            sec_info_by_pid[str(raw_pid)] = (sid, stitle, sqtype, spts)

    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_diff: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_prio: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_concept: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    sec_scores: dict[str, dict[str, Any]] = {}

    answered_count = 0
    correct_count = 0
    total_points_acc = 0.0
    earned_points_acc = 0.0
    items: list[dict[str, Any]] = []

    for item, prob in rows:
        pid_str = str(prob.id)
        is_answered = item.answered_at is not None and bool((item.user_answer or "").strip())
        if is_answered:
            answered_count += 1
        is_ok = item.is_correct is True
        if is_ok:
            correct_count += 1

        sec_tuple = sec_info_by_pid.get(pid_str)
        max_pts = round(
            float(item_points_raw.get(pid_str, sec_tuple[3] if sec_tuple else 1.0)),
            2,
        )
        is_overridden = pid_str in overrides_raw
        earned_pts = (
            round(float(overrides_raw[pid_str]), 2)
            if is_overridden
            else (max_pts if is_ok else 0.0)
        )
        needs_manual = (
            not is_overridden
            and (
                not get_question_type_spec(prob.question_type).supports_auto_grading
                or pid_str in manual_problem_ids
                or (
                    normalize_question_type(prob.question_type) == "short_answer"
                    and not (prob.correct_answer or "").strip()
                )
            )
        )

        total_points_acc += max_pts
        earned_points_acc += earned_pts

        if sec_tuple is not None:
            sid, stitle, sqtype, _ = sec_tuple
            entry = sec_scores.setdefault(
                sid,
                {
                    "section_id": sid,
                    "title": stitle,
                    "question_type": sqtype,
                    "total_questions": 0,
                    "max_points": 0.0,
                    "earned_points": 0.0,
                },
            )
            entry["total_questions"] += 1
            entry["max_points"] = round(entry["max_points"] + max_pts, 2)
            entry["earned_points"] = round(entry["earned_points"] + earned_pts, 2)

        prio = problem_source_priority(prob.source, prob.problem_metadata)
        kps = extract_problem_concept_names(prob.knowledge_points)
        diff_key = str(prob.difficulty_layer or 1)

        canon_qtype = normalize_question_type(prob.question_type)
        by_type[canon_qtype][0] += 1
        by_diff[diff_key][0] += 1
        by_prio[prio][0] += 1
        if is_ok:
            by_type[canon_qtype][1] += 1
            by_diff[diff_key][1] += 1
            by_prio[prio][1] += 1

        for kp in (kps[:3] if kps else ["Uncategorized"]):
            by_concept[kp][0] += 1
            if is_ok:
                by_concept[kp][1] += 1

        items.append(
            {
                "problem_id": prob.id,
                "order_index": item.order_index,
                "question_type": canon_qtype,
                "question": prob.question,
                "options": prob.options if isinstance(prob.options, dict) else None,
                "difficulty_layer": prob.difficulty_layer,
                "source_priority": prio,
                "source_label": problem_source_label(prob.problem_metadata),
                "knowledge_points": kps,
                "section_id": sec_tuple[0] if sec_tuple else None,
                "section_title": sec_tuple[1] if sec_tuple else None,
                "max_points": max_pts,
                "earned_points": earned_pts,
                "is_score_overridden": is_overridden,
                "needs_manual_grading": needs_manual,
                "user_answer": item.user_answer,
                "is_correct": item.is_correct,
                "answered_at": as_utc(item.answered_at) if item.answered_at is not None else None,
                "correct_answer": prob.correct_answer,
                "explanation": prob.explanation,
            }
        )

    total_count = len(items)
    accuracy = round((correct_count / total_count) * 100.0, 1) if total_count > 0 else 0.0

    ordered_prio = {k: by_prio[k] for k in SOURCE_PRIORITY_ORDER if k in by_prio}
    ordered_diff = {k: by_diff[k] for k in ("1", "2", "3") if k in by_diff}
    by_section = [
        sec_scores[str(sec.get("id") or f"sec-{idx}")]
        for idx, sec in enumerate(raw_sections, start=1)
        if isinstance(sec, dict) and str(sec.get("id") or f"sec-{idx}") in sec_scores
    ]
    has_scoring = meta_asset is not None

    return {
        "id": round_obj.id,
        "course_id": round_obj.course_id,
        "problem_set_id": round_obj.problem_set_id,
        "section_id": round_obj.section_id,
        "kind": "exam",
        "status": round_obj.status,
        "paper_title": meta_content.get("paper_title"),
        "total_points": round(total_points_acc, 2) if has_scoring else None,
        "earned_points": round(earned_points_acc, 2) if has_scoring else None,
        "by_section": by_section,
        "created_at": as_utc(round_obj.created_at),
        "completed_at": as_utc(round_obj.completed_at) if round_obj.completed_at is not None else None,
        "expires_at": as_utc(round_obj.expires_at) if round_obj.expires_at is not None else None,
        "time_limit_minutes": _derive_time_limit_minutes(round_obj),
        "elapsed_seconds": _compute_elapsed_seconds(round_obj),
        "timed_out": _compute_timed_out(round_obj),
        "total_count": total_count,
        "answered_count": answered_count,
        "correct_count": correct_count,
        "accuracy": accuracy,
        "by_question_type": _build_breakdown(dict(by_type)),
        "by_difficulty": _build_breakdown(ordered_diff),
        "by_source_priority": _build_breakdown(ordered_prio),
        "by_concept": sorted(
            _build_breakdown(dict(by_concept)),
            key=lambda x: (x["accuracy"], -x["total"], x["key"]),
        ),
        "items": items,
        "warnings": list(warnings or []),
    }


async def preview_exam_pool(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    content_node_ids: list[uuid.UUID] | None = None,
    concept_ids: list[uuid.UUID] | None = None,
    question_types: list[str] | None = None,
    difficulty_layers: list[int] | None = None,
    source_priorities: list[SourcePriority] | None = None,
    source_labels: list[str] | None = None,
    unanswered_only: bool = False,
) -> dict[str, Any]:
    """预览符合筛选条件的模拟考试题池分布。"""
    candidates = await _load_candidate_exam_problems(
        db,
        user_id=user_id,
        course_id=course_id,
        content_node_ids=content_node_ids,
        concept_ids=concept_ids,
        question_types=question_types,
        difficulty_layers=difficulty_layers,
        source_priorities=source_priorities,
        source_labels=source_labels,
        unanswered_only=unanswered_only,
    )

    by_prio: dict[str, int] = {p: 0 for p in SOURCE_PRIORITY_ORDER}
    by_diff: dict[str, int] = {"1": 0, "2": 0, "3": 0}
    by_type: dict[str, int] = {}

    for prob in candidates:
        prio = problem_source_priority(prob.source, prob.problem_metadata)
        by_prio[prio] = by_prio.get(prio, 0) + 1
        dkey = str(prob.difficulty_layer or 1)
        by_diff[dkey] = by_diff.get(dkey, 0) + 1
        canon_qtype = normalize_question_type(prob.question_type)
        by_type[canon_qtype] = by_type.get(canon_qtype, 0) + 1

    return {
        "course_id": course_id,
        "available_count": len(candidates),
        "by_source_priority": by_prio,
        "by_difficulty": by_diff,
        "by_question_type": by_type,
    }


async def start_exam_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    content_node_ids: list[uuid.UUID] | None = None,
    concept_ids: list[uuid.UUID] | None = None,
    question_types: list[str] | None = None,
    difficulty_layers: list[int] | None = None,
    source_priorities: list[SourcePriority] | None = None,
    source_labels: list[str] | None = None,
    unanswered_only: bool = False,
    total_count: int = 20,
    difficulty_quotas: dict[str, int] | None = None,
    duration_minutes: int | None = 60,
    replace_active_exam: bool = False,
) -> dict[str, Any]:
    """开启一场新的模拟考试（仅 flush，由路由 commit）。"""
    await expire_stale_rounds(
        db,
        user_id=user_id,
        course_id=course_id,
        kind="exam",
        grace_seconds=EXAM_GRACE_SECONDS,
    )

    existing = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.user_id == user_id,
                QuizRound.course_id == course_id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
            ).limit(1)
        )
    ).scalar_one_or_none()

    if existing is not None:
        if not replace_active_exam:
            raise ConflictError(
                "An active exam round already exists for this course; resume or abandon it first."
            )
        existing.status = "abandoned"
        await db.flush()

    candidates = await _load_candidate_exam_problems(
        db,
        user_id=user_id,
        course_id=course_id,
        content_node_ids=content_node_ids,
        concept_ids=concept_ids,
        question_types=question_types,
        difficulty_layers=difficulty_layers,
        source_priorities=source_priorities,
        source_labels=source_labels,
        unanswered_only=unanswered_only,
    )
    selected = _select_problems_for_exam(
        candidates,
        total_count=total_count,
        difficulty_quotas=difficulty_quotas,
    )
    if not selected:
        raise ValidationError("No gradable formal problems match the selected exam filters.")

    now_utc = datetime.now(timezone.utc)
    expires_at = (
        now_utc + timedelta(minutes=int(duration_minutes))
        if duration_minutes is not None
        else now_utc + timedelta(days=DEFAULT_ROUND_TTL_DAYS)
    )

    round_obj = QuizRound(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course_id,
        content_node_id=content_node_ids[0] if content_node_ids and len(content_node_ids) == 1 else None,
        kind="exam",
        status="in_progress",
        created_at=now_utc,
        expires_at=expires_at,
    )
    db.add(round_obj)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "An active exam round already exists for this course; resume or abandon it first."
        ) from exc

    for idx, prob in enumerate(selected):
        db.add(
            QuizRoundItem(
                id=uuid.uuid4(),
                round_id=round_obj.id,
                problem_id=prob.id,
                order_index=idx,
            )
        )
    await db.flush()
    return await _serialize_active_exam(db, round_obj, now_utc=now_utc)


async def get_active_exam_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
) -> tuple[dict[str, Any] | None, bool]:
    """查询当前进行中模拟考试，带 5 分钟宽限期与归档题防死锁清理。"""
    expired = await expire_stale_rounds(
        db,
        user_id=user_id,
        course_id=course_id,
        kind="exam",
        grace_seconds=EXAM_GRACE_SECONDS,
    )
    mutated = expired > 0

    round_obj = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.user_id == user_id,
                QuizRound.course_id == course_id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
            ).limit(1)
        )
    ).scalar_one_or_none()
    if round_obj is None:
        return None, mutated

    # 防御性清理已被软归档的未答项
    archived_item_ids = (
        await db.execute(
            select(QuizRoundItem.id)
            .join(PracticeProblem, QuizRoundItem.problem_id == PracticeProblem.id)
            .where(
                QuizRoundItem.round_id == round_obj.id,
                QuizRoundItem.answered_at.is_(None),
                PracticeProblem.is_archived.is_(True),
            )
        )
    ).scalars().all()
    if archived_item_ids:
        await db.execute(
            sa_delete(QuizRoundItem).where(QuizRoundItem.id.in_(archived_item_ids))
        )
        await db.flush()
        mutated = True

    remaining = (
        await db.execute(
            select(QuizRoundItem.id).where(QuizRoundItem.round_id == round_obj.id).limit(1)
        )
    ).scalar_one_or_none()
    if remaining is None:
        round_obj.status = "abandoned"
        await db.flush()
        return None, True

    return await _serialize_active_exam(db, round_obj), mutated


async def submit_exam_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
    answers: list[dict[str, Any]],
    is_guest: bool = False,
    user: User | None = None,
) -> dict[str, Any]:
    """整卷交卷：先只读判分（不持写锁），后短事务原子落库并更新进度/错题/概念掌握度。

    访客模式下（``is_guest=True``）：
    - 强制零 LLM 判分（``allow_llm=False``，``coding`` 按主观题留待手动调分）；
    - 不提升共享题库的 ``staging`` 状态；
    - 不写入 ``WrongAnswer`` / ``LearningProgress`` / ``ProblemSRS`` / ``ConceptMastery``。
    """
    round_obj = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.id == round_id,
                QuizRound.user_id == user_id,
                QuizRound.kind == "exam",
            )
        )
    ).scalar_one_or_none()
    if round_obj is None:
        raise NotFoundError("Exam round not found")
    if user is not None:
        await _authorize_exam_round_or_404(db, round_obj, user)
    if round_obj.status != "in_progress":
        raise ConflictError(f"Exam round is already {round_obj.status}.")

    # 超过宽限期（expires_at + EXAM_GRACE_SECONDS）禁止延迟交卷，先落库 abandoned 再抛 409
    now_check = datetime.now(timezone.utc)
    if (
        round_obj.expires_at is not None
        and now_check > as_utc(round_obj.expires_at) + timedelta(seconds=EXAM_GRACE_SECONDS)
    ):
        round_obj.status = "abandoned"
        round_obj.completed_at = now_check
        await db.commit()
        raise ConflictError("Exam round has expired beyond the grace period and was abandoned.")

    # 规范化输入：重复 problem_id 以最后一条为准
    answer_map: dict[uuid.UUID, str] = {}
    for entry in answers:
        pid = entry.get("problem_id")
        if pid is not None:
            answer_map[pid] = str(entry.get("user_answer") or "")

    # ── 阶段 A：只读加载并完成全部判分（不持 SQLite 写锁） ──
    rows = (
        await db.execute(
            select(QuizRoundItem, PracticeProblem)
            .join(PracticeProblem, QuizRoundItem.problem_id == PracticeProblem.id)
            .where(QuizRoundItem.round_id == round_obj.id)
            .order_by(QuizRoundItem.order_index.asc(), QuizRoundItem.id.asc())
        )
    ).all()

    graded_by_pid: dict[uuid.UUID, tuple[str, bool, list[str], Any]] = {}
    all_warnings: list[str] = []

    for _, prob in rows:
        raw_ans = answer_map.get(prob.id, "")
        spec = get_question_type_spec(prob.question_type)
        if not spec.supports_auto_grading or (is_guest and spec.requires_llm_grading):
            # 解答题（及访客模式下依赖 LLM 的编程/计算题）跳过自动判分，交卷后由用户手动调分
            graded_by_pid[prob.id] = (raw_ans, False, [], None)
            continue
        if not raw_ans.strip():
            graded_by_pid[prob.id] = ("", False, [], None)
            continue
        outcome = await grade_problem_answer(prob, raw_ans, allow_llm=not is_guest)
        graded_by_pid[prob.id] = (raw_ans, outcome.is_correct, list(outcome.warnings), outcome)
        for w in outcome.warnings:
            if w not in all_warnings:
                all_warnings.append(w)

    # ── 阶段 B：短事务原子收敛整场考试并写入作答/错题/FSRS/概念掌握度 ──
    now_utc = datetime.now(timezone.utc)
    upd = await db.execute(
        QuizRound.__table__.update()
        .where(
            QuizRound.id == round_obj.id,
            QuizRound.status == "in_progress",
        )
        .values(
            status="completed",
            completed_at=now_utc,
        )
    )
    if (upd.rowcount or 0) != 1:
        await db.rollback()
        raise ConflictError("Exam round has already been submitted or abandoned.")

    # 同步内存对象状态
    round_obj.status = "completed"
    round_obj.completed_at = now_utc

    # 重新加载当前仍在卷内的 QuizRoundItem（容忍判分期间极少数被归档项）
    live_rows = (
        await db.execute(
            select(QuizRoundItem, PracticeProblem)
            .join(PracticeProblem, QuizRoundItem.problem_id == PracticeProblem.id)
            .where(QuizRoundItem.round_id == round_obj.id)
            .order_by(QuizRoundItem.order_index.asc(), QuizRoundItem.id.asc())
        )
    ).all()

    from services.practice.attempt_effects import apply_problem_attempt_effects

    # 在循环外一次性判定轮次归属与有效课程作用域，避免重复查询与 course_id=NULL 崩溃
    if round_obj.course_id is not None:
        course_owner_id = (
            await db.execute(select(Course.user_id).where(Course.id == round_obj.course_id))
        ).scalar_one_or_none()
        round_is_owner = course_owner_id == user_id
        effective_course_id: uuid.UUID | None = round_obj.course_id
        effective_set_id: uuid.UUID | None = round_obj.problem_set_id
    else:
        ps_owner_id = (
            (
                await db.execute(
                    select(ProblemSet.owner_id).where(ProblemSet.id == round_obj.problem_set_id)
                )
            ).scalar_one_or_none()
            if round_obj.problem_set_id is not None
            else None
        )
        round_is_owner = ps_owner_id == user_id
        effective_course_id = None
        effective_set_id = round_obj.problem_set_id

    # 批量加载各题所属 ProblemSet.owner_id，按单题归属判定 is_owner，避免课程模考外部挂载题误篡改他人题库
    ps_ids = {prob.problem_set_id for _, prob in live_rows if prob.problem_set_id is not None}
    ps_owner_by_id: dict[uuid.UUID, uuid.UUID] = {}
    if ps_ids:
        ps_owner_rows = (
            await db.execute(
                select(ProblemSet.id, ProblemSet.owner_id).where(ProblemSet.id.in_(list(ps_ids)))
            )
        ).all()
        ps_owner_by_id = {ps_id: owner_id for ps_id, owner_id in ps_owner_rows}

    manual_problem_ids: list[str] = []
    for item, prob in live_rows:
        user_ans, is_correct, _, outcome = graded_by_pid.get(prob.id, ("", False, [], None))
        is_manual_grade = outcome is not None and outcome.judge_mode == "manual"
        if is_manual_grade:
            manual_problem_ids.append(str(prob.id))
        item.user_answer = user_ans
        item.is_correct = is_correct
        item.answered_at = now_utc

        pr = PracticeResult(
            problem_id=prob.id,
            user_id=user_id,
            user_answer=user_ans,
            is_correct=is_correct,
            result_score=outcome.result_score if outcome is not None else None,
            quality_score=outcome.quality_score if outcome is not None else None,
            judge_points=outcome.judge_points if outcome is not None else None,
            judge_mode=outcome.judge_mode if outcome is not None else None,
            ai_explanation=prob.explanation,
            difficulty_layer=prob.difficulty_layer,
        )

        # 访客模式隔离 & manual 模式防污染：仅写入作答记录，绝不修改共享题库或错题/FSRS/概念掌握度
        if is_guest or is_manual_grade:
            db.add(pr)
            continue

        problem_is_owner = (
            ps_owner_by_id.get(prob.problem_set_id) == user_id
            if prob.problem_set_id is not None
            else round_is_owner
        )
        _, effect_warnings = await apply_problem_attempt_effects(
            db,
            user_id=user_id,
            problem=prob,
            user_answer=user_ans,
            is_correct=is_correct,
            practice_result=pr,
            error_category=None,
            error_detail=None,
            agent_name="exam_service",
            emit_analytics=True,
            is_owner=problem_is_owner,
            effective_course_id=effective_course_id,
            problem_set_id=prob.problem_set_id or effective_set_id,
        )
        for warning in effect_warnings:
            if warning not in all_warnings:
                all_warnings.append(warning)

    if manual_problem_ids:
        meta_asset = await _load_single_round_meta(db, user_id=round_obj.user_id, round_id=round_obj.id)
        if meta_asset is None:
            item_pts = {str(it.problem_id): 1.0 for it, _ in live_rows}
            meta_asset = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=round_obj.user_id,
                course_id=round_obj.course_id,
                asset_type=ASSET_TYPE_EXAM_ROUND_META,
                title="Mock Exam",
                content={
                    "paper_id": None,
                    "paper_title": None,
                    "total_points": float(len(live_rows)),
                    "sections": [],
                    "item_points": item_pts,
                    "score_overrides": {},
                    "manual_problem_ids": manual_problem_ids,
                },
                metadata_={},
                batch_id=round_obj.id,
                version=1,
                is_archived=False,
            )
            db.add(meta_asset)
        else:
            existing_content = dict(meta_asset.content) if isinstance(meta_asset.content, dict) else {}
            existing_content["manual_problem_ids"] = manual_problem_ids
            meta_asset.content = existing_content
            meta_asset.version = int(meta_asset.version or 1) + 1

    await db.flush()
    return await _serialize_exam_report(db, round_obj, warnings=all_warnings)


async def list_exam_history(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """查询本课程历史模拟考试记录。"""
    rounds = (
        await db.execute(
            select(QuizRound)
            .where(
                QuizRound.user_id == user_id,
                QuizRound.course_id == course_id,
                QuizRound.kind == "exam",
                QuizRound.status != "in_progress",
            )
            .order_by(QuizRound.completed_at.desc(), QuizRound.created_at.desc())
            .limit(max(1, min(50, limit)))
        )
    ).scalars().all()
    if not rounds:
        return []

    round_ids = [r.id for r in rounds]
    items = (
        await db.execute(select(QuizRoundItem).where(QuizRoundItem.round_id.in_(round_ids)))
    ).scalars().all()
    by_round: dict[uuid.UUID, list[QuizRoundItem]] = defaultdict(list)
    for it in items:
        by_round[it.round_id].append(it)

    meta_by_round = await _load_round_meta_map(db, user_id=user_id, round_ids=round_ids)

    out: list[dict[str, Any]] = []
    for r in rounds:
        r_items = by_round.get(r.id, [])
        total = len(r_items)
        answered = sum(
            1 for it in r_items if it.answered_at is not None and bool((it.user_answer or "").strip())
        )
        correct = sum(1 for it in r_items if it.is_correct is True)
        acc = round((correct / total) * 100.0, 1) if total > 0 else 0.0

        meta_asset = meta_by_round.get(r.id)
        paper_title: str | None = None
        total_points: float | None = None
        earned_points: float | None = None
        if meta_asset is not None and isinstance(meta_asset.content, dict):
            mc = meta_asset.content
            paper_title = mc.get("paper_title")
            item_pts = mc.get("item_points") if isinstance(mc.get("item_points"), dict) else {}
            overrides = mc.get("score_overrides") if isinstance(mc.get("score_overrides"), dict) else {}
            t_pts = 0.0
            e_pts = 0.0
            for it in r_items:
                p_str = str(it.problem_id)
                mp = float(item_pts.get(p_str, 1.0))
                t_pts += mp
                if p_str in overrides:
                    e_pts += float(overrides[p_str])
                elif it.is_correct is True:
                    e_pts += mp
            total_points = round(t_pts, 2)
            earned_points = round(e_pts, 2)

        out.append(
            {
                "id": r.id,
                "course_id": r.course_id,
                "problem_set_id": r.problem_set_id,
                "section_id": r.section_id,
                "status": r.status,
                "paper_title": paper_title,
                "total_points": total_points,
                "earned_points": earned_points,
                "created_at": as_utc(r.created_at),
                "completed_at": as_utc(r.completed_at) if r.completed_at is not None else None,
                "time_limit_minutes": _derive_time_limit_minutes(r),
                "elapsed_seconds": _compute_elapsed_seconds(r),
                "total_count": total,
                "answered_count": answered,
                "correct_count": correct,
                "accuracy": acc,
            }
        )
    return out


async def get_exam_report(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
    user: User | None = None,
) -> dict[str, Any]:
    """查看已结束模拟考试的成绩单与复盘（进行中拒绝，防泄题）。"""
    round_obj = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.id == round_id,
                QuizRound.user_id == user_id,
                QuizRound.kind == "exam",
            )
        )
    ).scalar_one_or_none()
    if round_obj is None:
        raise NotFoundError("Exam round not found")
    if user is not None:
        await _authorize_exam_round_or_404(db, round_obj, user)
    if round_obj.status == "in_progress":
        raise ConflictError("Exam report is only available after the exam is submitted or abandoned.")
    return await _serialize_exam_report(db, round_obj)


async def abandon_exam_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
    user: User | None = None,
) -> dict[str, Any]:
    """放弃进行中的模拟考试（校验 kind == 'exam'）。"""
    round_obj = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.id == round_id,
                QuizRound.user_id == user_id,
                QuizRound.kind == "exam",
            )
        )
    ).scalar_one_or_none()
    if round_obj is None:
        raise NotFoundError("Exam round not found")
    if user is not None:
        await _authorize_exam_round_or_404(db, round_obj, user)
    return await abandon_quiz_round(db, user_id=user_id, round_id=round_id)


async def _build_paper_exam_snapshot(
    db: AsyncSession,
    paper: GeneratedAsset,
) -> tuple[
    uuid.UUID,
    list[PracticeProblem],
    list[dict[str, Any]],
    dict[str, float],
    float,
    dict[uuid.UUID, str],
    dict[str, Any],
]:
    """只读构建试卷的存活有效题快照、大题结构、分值映射与章节标题。"""
    course_id = paper.course_id
    if course_id is None:
        raise NotFoundError("Paper is not bound to a course")

    content = paper.content if isinstance(paper.content, dict) else {}
    raw_sections = content.get("sections") if isinstance(content.get("sections"), list) else []

    all_pids: list[uuid.UUID] = []
    for sec in raw_sections:
        if not isinstance(sec, dict):
            continue
        for raw_pid in sec.get("problem_ids") or []:
            try:
                all_pids.append(uuid.UUID(str(raw_pid)))
            except ValueError:
                continue

    prob_rows = (
        (
            await db.execute(
                select(PracticeProblem).where(
                    course_visible_problem_filter(course_id),
                    PracticeProblem.id.in_(list(dict.fromkeys(all_pids))),
                    PracticeProblem.is_archived.is_(False),
                )
            )
        )
        .scalars()
        .all()
        if all_pids
        else []
    )
    valid_by_id = {p.id: p for p in prob_rows if is_exam_paper_eligible_problem(p)}

    ordered_problems: list[PracticeProblem] = []
    seen_pids: set[uuid.UUID] = set()
    snapshot_sections: list[dict[str, Any]] = []
    item_points: dict[str, float] = {}
    total_points = 0.0

    for idx, sec in enumerate(raw_sections, start=1):
        if not isinstance(sec, dict):
            continue
        pts = round(float(sec.get("points_per_question", 1.0) or 1.0), 2)
        sec_pids: list[str] = []
        for raw_pid in sec.get("problem_ids") or []:
            try:
                pid = uuid.UUID(str(raw_pid))
            except ValueError:
                continue
            if pid in seen_pids or pid not in valid_by_id:
                continue
            seen_pids.add(pid)
            ordered_problems.append(valid_by_id[pid])
            sec_pids.append(str(pid))
            item_points[str(pid)] = pts
            total_points += pts
        if sec_pids:
            snapshot_sections.append(
                {
                    "id": str(sec.get("id") or f"sec-{idx}"),
                    "title": str(sec.get("title") or f"Section {idx}"),
                    "question_type": str(sec.get("question_type") or "mc"),
                    "points_per_question": pts,
                    "problem_ids": sec_pids,
                }
            )

    if not ordered_problems:
        raise ValidationError("No active exam-eligible problems remain in this paper.")

    chapter_titles = await _load_chapter_titles(
        db,
        course_id,
        [p.content_node_id for p in ordered_problems],
    )
    return (
        course_id,
        ordered_problems,
        snapshot_sections,
        item_points,
        round(total_points, 2),
        chapter_titles,
        content,
    )


async def start_exam_from_paper(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    paper_id: uuid.UUID,
    replace_active_exam: bool = False,
    duration_minutes: int | None = None,
    paper: GeneratedAsset | None = None,
    is_guest: bool = False,
) -> dict[str, Any]:
    """基于试卷库试卷开启仿真模拟考试（仅用存活且有效题重建大题快照，放开 free_response）。

    访客模式（``is_guest=True``）全程无状态、零数据库写入，返回内存组装的 ``ExamRoundActive``，
    由浏览器本地持久化进行中考试。
    """
    paper = (
        paper
        if paper is not None
        else await get_exam_paper_asset_or_404(db, user_id=user_id, paper_id=paper_id)
    )
    (
        course_id,
        ordered_problems,
        snapshot_sections,
        item_points,
        total_points,
        chapter_titles,
        content,
    ) = await _build_paper_exam_snapshot(db, paper)

    effective_duration = (
        duration_minutes if duration_minutes is not None else content.get("duration_minutes")
    )
    now_utc = datetime.now(timezone.utc)

    if is_guest:
        expires_at = (
            now_utc + timedelta(minutes=int(effective_duration))
            if effective_duration is not None
            else None
        )
        remaining_seconds = int(effective_duration) * 60 if effective_duration is not None else None
        sec_by_pid: dict[str, tuple[str, str, float]] = {}
        for sec in snapshot_sections:
            sid = str(sec["id"])
            stitle = str(sec["title"])
            spts = round(float(sec["points_per_question"]), 2)
            for pid_str in sec["problem_ids"]:
                sec_by_pid[pid_str] = (sid, stitle, spts)

        items: list[dict[str, Any]] = []
        for idx, prob in enumerate(ordered_problems):
            pid_str = str(prob.id)
            sec_tuple = sec_by_pid.get(pid_str)
            items.append(
                {
                    "problem_id": prob.id,
                    "order_index": idx,
                    "question_type": prob.question_type,
                    "question": prob.question,
                    "options": prob.options if isinstance(prob.options, dict) else None,
                    "difficulty_layer": prob.difficulty_layer,
                    "source_priority": problem_source_priority(prob.source, prob.problem_metadata),
                    "source_label": problem_source_label(prob.problem_metadata),
                    "knowledge_points": extract_problem_concept_names(prob.knowledge_points),
                    "content_node_id": prob.content_node_id,
                    "chapter_title": chapter_titles.get(prob.content_node_id) if prob.content_node_id else None,
                    "section_id": sec_tuple[0] if sec_tuple else None,
                    "section_title": sec_tuple[1] if sec_tuple else None,
                    "max_points": round(float(item_points.get(pid_str, sec_tuple[2] if sec_tuple else 1.0)), 2),
                }
            )

        return {
            "id": uuid.uuid4(),
            "course_id": course_id,
            "kind": "exam",
            "status": "in_progress",
            "paper_id": paper.id,
            "paper_title": paper.title,
            "total_points": total_points,
            "sections": snapshot_sections,
            "created_at": now_utc,
            "expires_at": expires_at,
            "time_limit_minutes": int(effective_duration) if effective_duration is not None else None,
            "remaining_seconds": remaining_seconds,
            "is_overtime": False,
            "total_count": len(items),
            "items": items,
        }

    await expire_stale_rounds(
        db,
        user_id=user_id,
        course_id=course_id,
        kind="exam",
        grace_seconds=EXAM_GRACE_SECONDS,
    )

    existing = (
        await db.execute(
            select(QuizRound)
            .where(
                QuizRound.user_id == user_id,
                QuizRound.course_id == course_id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    if existing is not None:
        if not replace_active_exam:
            raise ConflictError(
                "An active exam round already exists for this course; resume or abandon it first."
            )
        existing.status = "abandoned"
        await db.flush()

    expires_at = (
        now_utc + timedelta(minutes=int(effective_duration))
        if effective_duration is not None
        else now_utc + timedelta(days=DEFAULT_ROUND_TTL_DAYS)
    )

    round_obj = QuizRound(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course_id,
        content_node_id=None,
        kind="exam",
        status="in_progress",
        created_at=now_utc,
        expires_at=expires_at,
    )
    db.add(round_obj)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "An active exam round already exists for this course; resume or abandon it first."
        ) from exc

    for idx, prob in enumerate(ordered_problems):
        db.add(
            QuizRoundItem(
                id=uuid.uuid4(),
                round_id=round_obj.id,
                problem_id=prob.id,
                order_index=idx,
            )
        )

    meta_asset = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course_id,
        asset_type=ASSET_TYPE_EXAM_ROUND_META,
        title=paper.title,
        content={
            "paper_id": str(paper.id),
            "paper_title": paper.title,
            "total_points": total_points,
            "sections": snapshot_sections,
            "item_points": item_points,
            "score_overrides": {},
        },
        metadata_={"paper_id": str(paper.id)},
        batch_id=round_obj.id,
        version=1,
        is_archived=False,
    )
    db.add(meta_asset)
    await db.flush()
    return await _serialize_active_exam(db, round_obj, now_utc=now_utc)


async def grade_guest_exam_from_paper(
    db: AsyncSession,
    *,
    paper: GeneratedAsset,
    answers: list[dict[str, Any]],
    round_id: uuid.UUID | None = None,
    started_at: datetime | None = None,
    duration_minutes: int | None = None,
) -> dict[str, Any]:
    """访客无状态整卷判分（零 LLM、零数据库写入，直接返回完整成绩单供前端本地持久化）。"""
    (
        course_id,
        ordered_problems,
        snapshot_sections,
        item_points,
        total_points,
        _chapter_titles,
        _content,
    ) = await _build_paper_exam_snapshot(db, paper)

    answer_map: dict[uuid.UUID, str] = {}
    for entry in answers:
        pid = entry.get("problem_id")
        if pid is not None:
            answer_map[pid] = str(entry.get("user_answer") or "")

    sec_info_by_pid: dict[str, tuple[str, str, str, float]] = {}
    for sec in snapshot_sections:
        sid = str(sec["id"])
        stitle = str(sec["title"])
        sqtype = normalize_question_type(str(sec["question_type"]))
        spts = round(float(sec["points_per_question"]), 2)
        for pid_str in sec["problem_ids"]:
            sec_info_by_pid[pid_str] = (sid, stitle, sqtype, spts)

    now_utc = datetime.now(timezone.utc)
    start_utc = as_utc(started_at) if started_at is not None else now_utc
    elapsed_seconds = (
        max(0, int((now_utc - start_utc).total_seconds()))
        if started_at is not None
        else None
    )
    if duration_minutes is not None and started_at is not None:
        expires_at: datetime | None = start_utc + timedelta(minutes=int(duration_minutes))
        timed_out = now_utc > expires_at
    else:
        expires_at = None
        timed_out = False

    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_diff: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_prio: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_concept: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    sec_scores: dict[str, dict[str, Any]] = {}

    answered_count = 0
    correct_count = 0
    earned_points_acc = 0.0
    all_warnings: list[str] = []
    items: list[dict[str, Any]] = []

    for idx, prob in enumerate(ordered_problems):
        pid_str = str(prob.id)
        raw_ans = answer_map.get(prob.id, "")
        spec = get_question_type_spec(prob.question_type)
        needs_manual = (not spec.supports_auto_grading) or spec.requires_llm_grading

        if needs_manual or not raw_ans.strip():
            is_ok = False
        else:
            outcome = await grade_problem_answer(prob, raw_ans, allow_llm=False)
            is_ok = outcome.is_correct
            if outcome.judge_mode == "manual":
                needs_manual = True
            for w in outcome.warnings:
                if w not in all_warnings:
                    all_warnings.append(w)

        is_answered = bool(raw_ans.strip())
        if is_answered:
            answered_count += 1
        if is_ok:
            correct_count += 1

        sec_tuple = sec_info_by_pid.get(pid_str)
        max_pts = round(float(item_points.get(pid_str, sec_tuple[3] if sec_tuple else 1.0)), 2)
        earned_pts = max_pts if is_ok else 0.0
        earned_points_acc += earned_pts

        if sec_tuple is not None:
            sid, stitle, sqtype, _ = sec_tuple
            entry = sec_scores.setdefault(
                sid,
                {
                    "section_id": sid,
                    "title": stitle,
                    "question_type": sqtype,
                    "total_questions": 0,
                    "max_points": 0.0,
                    "earned_points": 0.0,
                },
            )
            entry["total_questions"] += 1
            entry["max_points"] = round(entry["max_points"] + max_pts, 2)
            entry["earned_points"] = round(entry["earned_points"] + earned_pts, 2)

        prio = problem_source_priority(prob.source, prob.problem_metadata)
        kps = extract_problem_concept_names(prob.knowledge_points)
        diff_key = str(prob.difficulty_layer or 1)

        canon_qtype = normalize_question_type(prob.question_type)
        by_type[canon_qtype][0] += 1
        by_diff[diff_key][0] += 1
        by_prio[prio][0] += 1
        if is_ok:
            by_type[canon_qtype][1] += 1
            by_diff[diff_key][1] += 1
            by_prio[prio][1] += 1

        for kp in (kps[:3] if kps else ["Uncategorized"]):
            by_concept[kp][0] += 1
            if is_ok:
                by_concept[kp][1] += 1

        items.append(
            {
                "problem_id": prob.id,
                "order_index": idx,
                "question_type": canon_qtype,
                "question": prob.question,
                "options": prob.options if isinstance(prob.options, dict) else None,
                "difficulty_layer": prob.difficulty_layer,
                "source_priority": prio,
                "source_label": problem_source_label(prob.problem_metadata),
                "knowledge_points": kps,
                "section_id": sec_tuple[0] if sec_tuple else None,
                "section_title": sec_tuple[1] if sec_tuple else None,
                "max_points": max_pts,
                "earned_points": earned_pts,
                "is_score_overridden": False,
                "needs_manual_grading": needs_manual,
                "user_answer": raw_ans,
                "is_correct": is_ok,
                "answered_at": now_utc,
                "correct_answer": prob.correct_answer,
                "explanation": prob.explanation,
            }
        )

    total_count = len(items)
    accuracy = round((correct_count / total_count) * 100.0, 1) if total_count > 0 else 0.0
    ordered_prio = {k: by_prio[k] for k in SOURCE_PRIORITY_ORDER if k in by_prio}
    ordered_diff = {k: by_diff[k] for k in ("1", "2", "3") if k in by_diff}
    by_section = [
        sec_scores[str(sec["id"])]
        for sec in snapshot_sections
        if str(sec["id"]) in sec_scores
    ]

    return {
        "id": round_id or uuid.uuid4(),
        "course_id": course_id,
        "kind": "exam",
        "status": "completed",
        "paper_title": paper.title,
        "total_points": total_points,
        "earned_points": round(earned_points_acc, 2),
        "by_section": by_section,
        "created_at": start_utc,
        "completed_at": now_utc,
        "expires_at": expires_at,
        "time_limit_minutes": int(duration_minutes) if duration_minutes is not None else None,
        "elapsed_seconds": elapsed_seconds,
        "timed_out": timed_out,
        "total_count": total_count,
        "answered_count": answered_count,
        "correct_count": correct_count,
        "accuracy": accuracy,
        "by_question_type": _build_breakdown(dict(by_type)),
        "by_difficulty": _build_breakdown(ordered_diff),
        "by_source_priority": _build_breakdown(ordered_prio),
        "by_concept": sorted(
            _build_breakdown(dict(by_concept)),
            key=lambda x: (x["accuracy"], -x["total"], x["key"]),
        ),
        "items": items,
        "warnings": all_warnings,
    }


async def override_exam_round_scores(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
    overrides: list[dict[str, Any]],
    user: User | None = None,
) -> dict[str, Any]:
    """交卷后手动调整单题得分（仅更新成绩单分值汇总，绝不回写 is_correct / PracticeResult / FSRS / ConceptMastery）。"""
    round_obj = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.id == round_id,
                QuizRound.user_id == user_id,
                QuizRound.kind == "exam",
            )
        )
    ).scalar_one_or_none()
    if round_obj is None:
        raise NotFoundError("Exam round not found")
    if user is not None:
        await _authorize_exam_round_or_404(db, round_obj, user)
    if round_obj.status != "completed":
        raise ConflictError("Scores can only be adjusted for completed exam rounds.")

    round_items = (
        await db.execute(
            select(QuizRoundItem).where(QuizRoundItem.round_id == round_obj.id)
        )
    ).scalars().all()
    valid_pids = {it.problem_id for it in round_items}

    meta_asset = await _load_single_round_meta(db, user_id=user_id, round_id=round_obj.id)
    if meta_asset is None:
        item_pts = {str(it.problem_id): 1.0 for it in round_items}
        meta_asset = GeneratedAsset(
            id=uuid.uuid4(),
            user_id=user_id,
            course_id=round_obj.course_id,
            asset_type=ASSET_TYPE_EXAM_ROUND_META,
            title="Mock Exam",
            content={
                "paper_id": None,
                "paper_title": None,
                "total_points": float(len(round_items)),
                "sections": [],
                "item_points": item_pts,
                "score_overrides": {},
            },
            metadata_={},
            batch_id=round_obj.id,
            version=1,
            is_archived=False,
        )
        db.add(meta_asset)
        await db.flush()

    content = dict(meta_asset.content) if isinstance(meta_asset.content, dict) else {}
    item_points = dict(content.get("item_points") or {})
    score_overrides = dict(content.get("score_overrides") or {})

    for entry in overrides:
        pid = entry["problem_id"]
        if pid not in valid_pids:
            raise ValidationError(f"Problem '{pid}' does not belong to this exam round.")
        pid_str = str(pid)
        max_pts = float(item_points.get(pid_str, 1.0))
        earned = round(float(entry["earned_points"]), 2)
        if earned < 0.0 or earned > max_pts + 1e-6:
            raise ValidationError(
                f"earned_points ({earned}) must be between 0 and max_points ({max_pts})."
            )
        score_overrides[pid_str] = min(earned, max_pts)

    content["score_overrides"] = score_overrides
    meta_asset.content = content
    meta_asset.version = (meta_asset.version or 1) + 1
    await db.flush()
    return await _serialize_exam_report(db, round_obj)


# ── 公共导出名（供 services.problem_sets 等跨包安全复用，满足架构守卫） ──
build_breakdown = _build_breakdown
compute_elapsed_seconds = _compute_elapsed_seconds
derive_time_limit_minutes = _derive_time_limit_minutes
load_round_meta_map = _load_round_meta_map
serialize_active_exam = _serialize_active_exam
