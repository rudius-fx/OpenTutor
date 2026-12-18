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
from models.ingestion import WrongAnswer
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.quiz_round import QuizRound, QuizRoundItem
from services.content.subtree import resolve_allowed_node_ids
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.loom_mastery import (
    classify_problem_evidence_mode,
    extract_problem_concept_names,
    record_problem_concept_evidence,
)
from services.practice.grading import grade_problem_answer
from services.practice.quiz_rounds import (
    DEFAULT_ROUND_TTL_DAYS,
    abandon_quiz_round,
    expire_stale_rounds,
    is_gradable_problem,
)
from services.practice.source_policy import (
    SOURCE_PRIORITY_ORDER,
    SourcePriority,
    problem_bank_status,
    problem_source_priority,
    promote_staging_problem_if_needed,
)
from services.progress.tracker import update_quiz_result

logger = logging.getLogger(__name__)

EXAM_GRACE_SECONDS = 300
_TIMED_EXAM_MAX_SPAN = timedelta(hours=12)
_PRIORITY_RANK = {p: idx for idx, p in enumerate(SOURCE_PRIORITY_ORDER)}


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
    unanswered_only: bool = False,
) -> list[PracticeProblem]:
    """按多条件加载可用于模拟考试的正式可判题目列表。"""
    stmt = select(PracticeProblem).where(
        PracticeProblem.course_id == course_id,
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
        stmt = stmt.where(PracticeProblem.content_node_id.in_(allowed_nodes))

    if question_types:
        qtypes = [qt.strip() for qt in question_types if qt and qt.strip()]
        if qtypes:
            stmt = stmt.where(PracticeProblem.question_type.in_(qtypes))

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

    filtered: list[PracticeProblem] = []
    for prob in rows:
        if not is_gradable_problem(prob):
            continue
        if problem_bank_status(prob.source, prob.problem_metadata) != "in_bank":
            continue
        prio = problem_source_priority(prob.source, prob.problem_metadata)
        if priority_set is not None and prio not in priority_set:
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

    node_ids = {p.content_node_id for _, p in rows if p.content_node_id is not None}
    chapter_titles = await _load_chapter_titles(db, round_obj.course_id, node_ids)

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
            "question_type": prob.question_type,
            "question": prob.question,
            "options": prob.options if isinstance(prob.options, dict) else None,
            "difficulty_layer": prob.difficulty_layer,
            "source_priority": problem_source_priority(prob.source, prob.problem_metadata),
            "knowledge_points": extract_problem_concept_names(prob.knowledge_points),
            "content_node_id": prob.content_node_id,
            "chapter_title": chapter_titles.get(prob.content_node_id) if prob.content_node_id else None,
        }
        for item, prob in rows
    ]

    return {
        "id": round_obj.id,
        "course_id": round_obj.course_id,
        "kind": "exam",
        "status": "in_progress",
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

    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_diff: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_prio: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_concept: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    answered_count = 0
    correct_count = 0
    items: list[dict[str, Any]] = []

    for item, prob in rows:
        is_answered = item.answered_at is not None and bool((item.user_answer or "").strip())
        if is_answered:
            answered_count += 1
        is_ok = item.is_correct is True
        if is_ok:
            correct_count += 1

        prio = problem_source_priority(prob.source, prob.problem_metadata)
        kps = extract_problem_concept_names(prob.knowledge_points)
        diff_key = str(prob.difficulty_layer or 1)

        by_type[prob.question_type][0] += 1
        by_diff[diff_key][0] += 1
        by_prio[prio][0] += 1
        if is_ok:
            by_type[prob.question_type][1] += 1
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
                "question_type": prob.question_type,
                "question": prob.question,
                "options": prob.options if isinstance(prob.options, dict) else None,
                "difficulty_layer": prob.difficulty_layer,
                "source_priority": prio,
                "knowledge_points": kps,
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

    return {
        "id": round_obj.id,
        "course_id": round_obj.course_id,
        "kind": "exam",
        "status": round_obj.status,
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
        by_type[prob.question_type] = by_type.get(prob.question_type, 0) + 1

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
) -> dict[str, Any]:
    """整卷交卷：先只读判分（不持写锁），后短事务原子落库并更新进度/错题/概念掌握度。"""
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
    if round_obj.status != "in_progress":
        raise ConflictError(f"Exam round is already {round_obj.status}.")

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

    graded_by_pid: dict[uuid.UUID, tuple[str, bool, list[str]]] = {}
    all_warnings: list[str] = []

    for _, prob in rows:
        raw_ans = answer_map.get(prob.id, "")
        if not raw_ans.strip():
            graded_by_pid[prob.id] = ("", False, [])
            continue
        outcome = await grade_problem_answer(prob, raw_ans)
        graded_by_pid[prob.id] = (raw_ans, outcome.is_correct, list(outcome.warnings))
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

    for item, prob in live_rows:
        user_ans, is_correct, _ = graded_by_pid.get(prob.id, ("", False, []))
        kp_list = extract_problem_concept_names(prob.knowledge_points)

        # 写前只读判定证据模式（与 submit_answer 保持严格一致）
        evidence_mode = (
            await classify_problem_evidence_mode(db, user_id=user_id, problem=prob)
            if kp_list
            else "fresh"
        )

        item.user_answer = user_ans
        item.is_correct = is_correct
        item.answered_at = now_utc

        db.add(
            PracticeResult(
                problem_id=prob.id,
                user_id=user_id,
                user_answer=user_ans,
                is_correct=is_correct,
                ai_explanation=prob.explanation,
                difficulty_layer=prob.difficulty_layer,
            )
        )
        promote_staging_problem_if_needed(prob)

        if not is_correct:
            db.add(
                WrongAnswer(
                    user_id=user_id,
                    problem_id=prob.id,
                    course_id=prob.course_id,
                    user_answer=user_ans,
                    correct_answer=prob.correct_answer,
                    explanation=prob.explanation,
                    error_category=None,
                    error_detail=None,
                    knowledge_points=prob.knowledge_points,
                )
            )

        try:
            await update_quiz_result(
                db,
                user_id,
                prob.course_id,
                prob.content_node_id,
                is_correct=is_correct,
                error_category=None,
                problem_id=prob.id,
            )
        except (SQLAlchemyError, ValueError, TypeError):
            logger.exception("Exam progress update failed for problem %s", prob.id)
            if "progress_update_failed" not in all_warnings:
                all_warnings.append("progress_update_failed")

        if kp_list:
            try:
                await record_problem_concept_evidence(
                    db,
                    user_id=user_id,
                    problem=prob,
                    is_correct=is_correct,
                    evidence_mode=evidence_mode,
                )
            except (SQLAlchemyError, ValueError, KeyError, TypeError):
                logger.exception("Exam concept mastery update failed for problem %s", prob.id)
                if "concept_mastery_update_failed" not in all_warnings:
                    all_warnings.append("concept_mastery_update_failed")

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

    out: list[dict[str, Any]] = []
    for r in rounds:
        r_items = by_round.get(r.id, [])
        total = len(r_items)
        answered = sum(
            1 for it in r_items if it.answered_at is not None and bool((it.user_answer or "").strip())
        )
        correct = sum(1 for it in r_items if it.is_correct is True)
        acc = round((correct / total) * 100.0, 1) if total > 0 else 0.0
        out.append(
            {
                "id": r.id,
                "course_id": r.course_id,
                "status": r.status,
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
    if round_obj.status == "in_progress":
        raise ConflictError("Exam report is only available after the exam is submitted or abandoned.")
    return await _serialize_exam_report(db, round_obj)


async def abandon_exam_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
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
    return await abandon_quiz_round(db, user_id=user_id, round_id=round_id)
