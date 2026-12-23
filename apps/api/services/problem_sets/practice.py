"""独立题目集刷题抽题（零 LLM）与题集维度错题本服务。"""

from __future__ import annotations

import random
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import PermissionDeniedError
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem
from models.problem_set import ProblemSetSection
from models.user import User
from services.auth.guest import is_guest_user
from services.loom_mastery import extract_problem_concept_names
from services.practice.annotation import normalize_question_options
from services.practice.exam_papers import is_exam_paper_eligible_problem
from services.practice.question_types import (
    expand_question_types_aliases,
    normalize_question_type,
)
from services.problem_sets.access import get_problem_set_for_read_or_404
from services.problem_sets.service import (
    _load_user_problem_stats,
    extract_paper_problem_ids,
    match_set_attempt_status,
    resolve_section_subtree_ids,
    serialize_set_problem_item,
)
from services.practice.exam_shield import compute_exam_shield_context
from services.practice.source_policy import (
    normalize_source_label,
    problem_source_label,
    problem_source_priority,
)


async def build_set_practice_set(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User | None,
    section_id: uuid.UUID | None = None,
    question_types: list[str] | None = None,
    difficulty_layers: list[int] | None = None,
    knowledge_point: str | None = None,
    status: str = "all",
    limit: int = 20,
    shuffle: bool = True,
    problem_ids: list[uuid.UUID] | None = None,
    source_priorities: list[str] | None = None,
    source_labels: list[str] | None = None,
    q: str | None = None,
    order: str | None = None,
    include_exam_protected: bool = False,
    unlocked_paper_ids: Any = (),
    locked_paper_ids: Any = (),
    preview_only: bool = False,
) -> dict[str, Any]:
    """构建独立题目集刷题题单（响应结构严格对齐 BankPracticeSetResponse）。

    ``problem_ids`` 显式传入时（刷已选 / 错题精准重刷）不再应用模考保护屏蔽，且按传入顺序。
    """
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    stmt = select(PracticeProblem).where(
        PracticeProblem.problem_set_id == ps.id,
        PracticeProblem.is_archived.is_(False),
        PracticeProblem.is_diagnostic.is_(False),
    )
    explicit_ids: list[uuid.UUID] | None = None
    if problem_ids is not None:
        explicit_ids = list(dict.fromkeys(problem_ids))
        if not explicit_ids:
            return {
                "course_id": None,
                "problem_set_id": str(ps.id),
                "total_matched": 0,
                "selected_count": 0,
                "excluded_ungradable_count": 0,
                "excluded_exam_protected_count": 0,
                "items": [],
            }
        stmt = stmt.where(PracticeProblem.id.in_(explicit_ids))

    ordered_paper_pids: list[uuid.UUID] = []
    if section_id is not None:
        sec, subtree_ids = await resolve_section_subtree_ids(db, ps.id, section_id)
        ordered_paper_pids = extract_paper_problem_ids(sec)
        if ordered_paper_pids:
            stmt = stmt.where(
                or_(
                    PracticeProblem.id.in_(ordered_paper_pids),
                    PracticeProblem.section_id.in_(subtree_ids),
                )
            )
        else:
            stmt = stmt.where(PracticeProblem.section_id.in_(subtree_ids))

    if question_types:
        cleaned = [qt.strip() for qt in question_types if qt and qt.strip()]
        if cleaned:
            aliases = expand_question_types_aliases(cleaned)
            if aliases:
                stmt = stmt.where(PracticeProblem.question_type.in_(aliases))

    if difficulty_layers:
        valid_diffs = [d for d in difficulty_layers if d in (1, 2, 3)]
        if valid_diffs:
            stmt = stmt.where(PracticeProblem.difficulty_layer.in_(valid_diffs))

    rows = list(
        (
            await db.execute(
                stmt.order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
            )
        ).scalars().all()
    )

    if ordered_paper_pids:
        rank = {pid: idx for idx, pid in enumerate(ordered_paper_pids)}
        rows.sort(key=lambda p: (rank.get(p.id, 10**9), p.order_index))
    if explicit_ids is not None:
        rank_e = {pid: idx for idx, pid in enumerate(explicit_ids)}
        rows.sort(key=lambda p: rank_e.get(p.id, 10**9))

    if q and q.strip():
        kw = q.strip().lower()
        rows = [p for p in rows if kw in (p.question or "").lower()]

    prio_set = {s.strip() for s in (source_priorities or []) if s and s.strip() and s.strip() != "all"}
    if prio_set:
        rows = [p for p in rows if problem_source_priority(p.source, p.problem_metadata) in prio_set]

    label_set = {normalize_source_label(x).lower() for x in (source_labels or []) if normalize_source_label(x)}
    if label_set:
        rows = [p for p in rows if (problem_source_label(p.problem_metadata) or "").lower() in label_set]

    if knowledge_point and knowledge_point.strip():
        target_kp = knowledge_point.strip().lower()
        rows = [
            p
            for p in rows
            if any(kp.lower() == target_kp for kp in extract_problem_concept_names(p.knowledge_points))
        ]

    pids = [p.id for p in rows]
    stats_by_pid, suspended_pids, unmastered_wrong_pids = await _load_user_problem_stats(
        db, user=user, problem_ids=pids
    )

    guest = is_guest_user(user) or user is None
    if not guest and status and status != "all":
        rows = [
            p
            for p in rows
            if match_set_attempt_status(
                status,
                total=stats_by_pid.get(p.id, (0, 0, 0))[0],
                correct=stats_by_pid.get(p.id, (0, 0, 0))[1],
                graded=stats_by_pid.get(p.id, (0, 0, 0))[2],
                unmastered_wrong=p.id in unmastered_wrong_pids,
            )
        ]

    excluded_protected = 0
    if explicit_ids is None and not include_exam_protected:
        shield_ctx = await compute_exam_shield_context(
            db,
            user_id=user.id if user is not None else None,
            is_guest=guest,
            problem_ids=[p.id for p in rows],
            problem_set_ids=[ps.id],
            unlocked_paper_ids=unlocked_paper_ids or (),
            locked_paper_ids=locked_paper_ids or (),
            preloaded_attempted_pids=None if guest else {pid for pid, st in stats_by_pid.items() if st[0] > 0},
        )
        kept = [p for p in rows if not shield_ctx.is_shielded(p.id)]
        excluded_protected = len(rows) - len(kept)
        rows = kept

    eligible: list[PracticeProblem] = []
    excluded_ungradable = 0
    for p in rows:
        if is_exam_paper_eligible_problem(p):
            eligible.append(p)
        else:
            excluded_ungradable += 1

    total_matched = len(eligible)
    clamped = max(1, min(limit, 1000))
    if preview_only:
        return {
            "course_id": None,
            "problem_set_id": str(ps.id),
            "total_matched": total_matched,
            "selected_count": min(total_matched, clamped),
            "excluded_ungradable_count": excluded_ungradable,
            "excluded_exam_protected_count": excluded_protected,
            "items": [],
        }
    effective_order = order or ("random" if shuffle else "order_index")
    if explicit_ids is None and effective_order == "random" and eligible:
        random.shuffle(eligible)
    elif effective_order == "lowest_accuracy":

        def _acc(p: PracticeProblem) -> tuple[bool, float]:
            _t, c, g = stats_by_pid.get(p.id, (0, 0, 0))
            return (g == 0, (c / g) if g else 2.0)

        eligible.sort(key=_acc)
    elif effective_order == "difficulty_asc":
        eligible.sort(key=lambda p: p.difficulty_layer or 2)
    elif effective_order == "difficulty_desc":
        eligible.sort(key=lambda p: -(p.difficulty_layer or 2))
    selected = eligible[:clamped]

    sec_rows = (
        await db.execute(
            select(ProblemSetSection.id, ProblemSetSection.title).where(
                ProblemSetSection.problem_set_id == ps.id
            )
        )
    ).all()
    section_titles = {sid: title for sid, title in sec_rows}

    items = [
        serialize_set_problem_item(
            p,
            section_titles=section_titles,
            stats_by_pid=stats_by_pid,
            suspended_pids=suspended_pids,
        )
        for p in selected
    ]
    return {
        "course_id": None,
        "problem_set_id": str(ps.id),
        "total_matched": total_matched,
        "selected_count": len(items),
        "excluded_ungradable_count": excluded_ungradable,
        "excluded_exam_protected_count": excluded_protected,
        "items": items,
    }


async def list_set_wrong_answers(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    mastered: bool | None = False,
    section_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """查询当前用户在该题目集下的错题（不依赖 WrongAnswer.course_id，跨工坊与课程共享）。"""
    if is_guest_user(user):
        raise PermissionDeniedError("Guest wrong answers are stored locally in the browser.")
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)

    stmt = (
        select(WrongAnswer, PracticeProblem)
        .join(PracticeProblem, WrongAnswer.problem_id == PracticeProblem.id)
        .where(
            WrongAnswer.user_id == user.id,
            PracticeProblem.problem_set_id == ps.id,
            PracticeProblem.is_archived.is_(False),
        )
    )
    if mastered is not None:
        stmt = stmt.where(WrongAnswer.mastered.is_(mastered))

    if section_id is not None:
        sec, subtree_ids = await resolve_section_subtree_ids(db, ps.id, section_id)
        paper_pids = extract_paper_problem_ids(sec)
        if paper_pids:
            stmt = stmt.where(
                or_(
                    PracticeProblem.id.in_(paper_pids),
                    PracticeProblem.section_id.in_(subtree_ids),
                )
            )
        else:
            stmt = stmt.where(PracticeProblem.section_id.in_(subtree_ids))

    rows = (
        await db.execute(
            stmt.order_by(WrongAnswer.created_at.desc()).offset(offset).limit(limit)
        )
    ).all()

    out: list[dict[str, Any]] = []
    for wa, prob in rows:
        out.append(
            {
                "id": str(wa.id),
                "problem_id": str(wa.problem_id),
                "course_id": str(wa.course_id) if wa.course_id else None,
                "problem_set_id": str(ps.id),
                "section_id": str(prob.section_id) if prob.section_id else None,
                "question": prob.question,
                "question_type": normalize_question_type(prob.question_type),
                "options": normalize_question_options(prob.options),
                "user_answer": wa.user_answer,
                "correct_answer": wa.correct_answer or prob.correct_answer,
                "explanation": wa.explanation or prob.explanation,
                "error_category": wa.error_category,
                "diagnosis": wa.diagnosis,
                "error_detail": wa.error_detail,
                "knowledge_points": extract_problem_concept_names(wa.knowledge_points or prob.knowledge_points),
                "review_count": wa.review_count,
                "mastered": bool(wa.mastered),
                "created_at": wa.created_at.isoformat() if wa.created_at else None,
            }
        )
    return out
