"""M1d 测验/考试轮次服务：轮次生命周期、可判题过滤、并发防重提交、归档防死锁与自动归档。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from libs.exceptions import ConflictError, NotFoundError, ValidationError
from models.practice import PracticeProblem
from models.quiz_round import QuizRound, QuizRoundItem
from services.content.subtree import resolve_allowed_node_ids
from services.practice.question_types import is_auto_gradable_problem
from services.practice.source_policy import is_daily_eligible_priority

DEFAULT_ROUND_TTL_DAYS = 7


def is_gradable_problem(problem: PracticeProblem) -> bool:
    """判断题目是否允许进入可自动判分的测验轮次，防止不可判题导致轮次死锁。"""
    return is_auto_gradable_problem(problem, allow_llm=True)


async def expire_stale_rounds(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
    problem_set_id: uuid.UUID | None = None,
    kind: str | None = None,
    grace_seconds: int = 0,
) -> int:
    """将已超过 expires_at（含可选宽限秒数）的进行中轮次自动收敛为 abandoned（兼容课程与独立题目集）。"""
    stmt = select(QuizRound).where(
        QuizRound.user_id == user_id,
        QuizRound.status == "in_progress",
        QuizRound.expires_at.is_not(None),
    )
    if course_id is not None:
        stmt = stmt.where(QuizRound.course_id == course_id)
    elif problem_set_id is not None:
        stmt = stmt.where(
            QuizRound.course_id.is_(None),
            QuizRound.problem_set_id == problem_set_id,
        )
    else:
        return 0
    if kind is not None:
        stmt = stmt.where(QuizRound.kind == kind)
    rows = (await db.execute(stmt)).scalars().all()
    now_utc = datetime.now(timezone.utc)
    grace = timedelta(seconds=max(0, int(grace_seconds)))
    expired = 0
    for r in rows:
        if r.expires_at is not None and as_utc(r.expires_at) + grace <= now_utc:
            r.status = "abandoned"
            expired += 1
    if expired:
        await db.flush()
    return expired


async def _serialize_round_detail(db: AsyncSession, round_obj: QuizRound) -> dict:
    items = (
        await db.execute(
            select(QuizRoundItem)
            .where(QuizRoundItem.round_id == round_obj.id)
            .order_by(QuizRoundItem.order_index.asc(), QuizRoundItem.id.asc())
        )
    ).scalars().all()
    answered_count = sum(1 for item in items if item.answered_at is not None)
    correct_count = sum(1 for item in items if item.is_correct is True)
    return {
        "id": round_obj.id,
        "course_id": round_obj.course_id,
        "content_node_id": round_obj.content_node_id,
        "kind": round_obj.kind,
        "status": round_obj.status,
        "created_at": round_obj.created_at,
        "completed_at": round_obj.completed_at,
        "expires_at": round_obj.expires_at,
        "total_count": len(items),
        "answered_count": answered_count,
        "correct_count": correct_count,
        "items": [
            {
                "problem_id": item.problem_id,
                "order_index": item.order_index,
                "user_answer": item.user_answer,
                "is_correct": item.is_correct,
                "answered_at": item.answered_at,
            }
            for item in items
        ],
    }


async def _converge_round_status_from_db(db: AsyncSession, round_obj: QuizRound) -> bool:
    """基于数据库当前剩余项收敛进行中轮次状态，返回是否发生状态变更。"""
    if round_obj.status != "in_progress":
        return False
    total = (
        await db.execute(
            select(func.count(QuizRoundItem.id)).where(QuizRoundItem.round_id == round_obj.id)
        )
    ).scalar() or 0
    if total == 0:
        round_obj.status = "abandoned"
        await db.flush()
        return True
    answered = (
        await db.execute(
            select(func.count(QuizRoundItem.id)).where(
                QuizRoundItem.round_id == round_obj.id,
                QuizRoundItem.answered_at.is_not(None),
            )
        )
    ).scalar() or 0
    if answered >= total:
        round_obj.status = "completed"
        round_obj.completed_at = datetime.now(timezone.utc)
        await db.flush()
        return True
    return False


async def start_quiz_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    kind: str = "quiz",
    content_node_id: uuid.UUID | None = None,
    problem_ids: list[uuid.UUID] | None = None,
    limit: int = 20,
) -> dict:
    """开启一轮新的测验/考试，固定快照题集并防并发重复开轮。"""
    await expire_stale_rounds(db, user_id=user_id, course_id=course_id, kind=kind)

    existing = (
        await db.execute(
            select(QuizRound.id)
            .where(
                QuizRound.user_id == user_id,
                QuizRound.course_id == course_id,
                QuizRound.kind == kind,
                QuizRound.status == "in_progress",
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            "An active quiz round already exists for this course; resume or abandon it first."
        )

    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        left_join_course_binding,
    )

    from services.practice.exam_shield import compute_exam_shield_context

    selected_problems: list[PracticeProblem] = []
    if problem_ids:
        dedup_ids = list(dict.fromkeys(problem_ids))[: max(1, limit)]
        rows = (
            await db.execute(
                select(PracticeProblem).where(
                    course_visible_problem_filter(course_id),
                    PracticeProblem.id.in_(dedup_ids),
                    PracticeProblem.is_archived.is_(False),
                )
            )
        ).scalars().all()
        shield_ctx = (
            await compute_exam_shield_context(
                db,
                user_id=user_id,
                is_guest=False,
                problem_ids=[p.id for p in rows],
                course_ids=[course_id],
            )
            if kind == "quiz"
            else None
        )
        by_id = {
            p.id: p
            for p in rows
            if is_gradable_problem(p)
            and (shield_ctx is None or not shield_ctx.is_shielded(p.id))
        }
        selected_problems = [by_id[pid] for pid in dedup_ids if pid in by_id]
    else:
        stmt = left_join_course_binding(select(PracticeProblem), course_id).where(
            course_visible_problem_filter(course_id),
            PracticeProblem.is_archived.is_(False),
        )
        if content_node_id is not None:
            allowed_ids = await resolve_allowed_node_ids(
                db, course_id, content_node_id, include_descendants=True
            )
            if allowed_ids is not None:
                stmt = stmt.where(effective_content_node_expr(course_id).in_(list(allowed_ids)))
        stmt = stmt.order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
        candidates = (await db.execute(stmt)).scalars().all()
        shield_ctx = (
            await compute_exam_shield_context(
                db,
                user_id=user_id,
                is_guest=False,
                problem_ids=[p.id for p in candidates],
                course_ids=[course_id],
            )
            if kind == "quiz"
            else None
        )
        selected_problems = [
            p
            for p in candidates
            if is_gradable_problem(p)
            and (shield_ctx is None or not shield_ctx.is_shielded(p.id))
        ][: max(1, limit)]

    if not selected_problems:
        raise ValidationError("No gradable active problems available to start a round.")

    now_utc = datetime.now(timezone.utc)
    round_obj = QuizRound(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course_id,
        content_node_id=content_node_id,
        kind=kind,
        status="in_progress",
        expires_at=now_utc + timedelta(days=DEFAULT_ROUND_TTL_DAYS),
    )
    db.add(round_obj)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "An active quiz round already exists for this course; resume or abandon it first."
        ) from exc

    for idx, prob in enumerate(selected_problems):
        db.add(
            QuizRoundItem(
                id=uuid.uuid4(),
                round_id=round_obj.id,
                problem_id=prob.id,
                order_index=idx,
            )
        )
    await db.flush()
    return await _serialize_round_detail(db, round_obj)


async def reconcile_rounds_after_problem_archive(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    archived_problem_ids: Iterable[uuid.UUID],
) -> int:
    """软归档题目时同步清理进行中轮次的未答项并收敛轮次状态，杜绝死锁。"""
    pid_list = list(dict.fromkeys(archived_problem_ids))
    if not pid_list:
        return 0

    active_rounds = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.user_id == user_id,
                QuizRound.status == "in_progress",
            )
        )
    ).scalars().all()
    if not active_rounds:
        return 0

    active_round_ids = [r.id for r in active_rounds]
    del_res = await db.execute(
        sa_delete(QuizRoundItem).where(
            QuizRoundItem.round_id.in_(active_round_ids),
            QuizRoundItem.problem_id.in_(pid_list),
            QuizRoundItem.answered_at.is_(None),
        )
    )
    removed = int(del_res.rowcount or 0)
    if removed > 0:
        await db.flush()
        for round_obj in active_rounds:
            await _converge_round_status_from_db(db, round_obj)
    return removed


async def get_active_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    kind: str = "quiz",
) -> tuple[dict | None, bool]:
    """查询当前进行中轮次，顺带防御性收敛过期或归档残留项。返回 ``(detail_or_none, mutated)``。"""
    grace = 300 if kind == "exam" else 0
    expired = await expire_stale_rounds(
        db,
        user_id=user_id,
        course_id=course_id,
        kind=kind,
        grace_seconds=grace,
    )
    mutated = expired > 0

    round_obj = (
        await db.execute(
            select(QuizRound)
            .where(
                QuizRound.user_id == user_id,
                QuizRound.course_id == course_id,
                QuizRound.kind == kind,
                QuizRound.status == "in_progress",
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if round_obj is None:
        return None, mutated

    # 防御性清理：若轮次内存在已被归档且未作答的残留项，立即删除并收敛轮次状态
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

    if await _converge_round_status_from_db(db, round_obj):
        mutated = True
        return None, mutated

    return await _serialize_round_detail(db, round_obj), mutated


async def list_past_rounds(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    kind: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """查询往次测验/考试记录（completed / abandoned）。"""
    stmt = select(QuizRound).where(
        QuizRound.user_id == user_id,
        QuizRound.course_id == course_id,
        QuizRound.status != "in_progress",
    )
    if kind is not None:
        stmt = stmt.where(QuizRound.kind == kind)
    stmt = stmt.order_by(QuizRound.completed_at.desc(), QuizRound.created_at.desc()).limit(limit)
    rounds = (await db.execute(stmt)).scalars().all()
    if not rounds:
        return []

    round_ids = [r.id for r in rounds]
    items = (
        await db.execute(select(QuizRoundItem).where(QuizRoundItem.round_id.in_(round_ids)))
    ).scalars().all()
    by_round: dict[uuid.UUID, list[QuizRoundItem]] = {}
    for item in items:
        by_round.setdefault(item.round_id, []).append(item)

    summaries: list[dict] = []
    for r in rounds:
        r_items = by_round.get(r.id, [])
        summaries.append(
            {
                "id": r.id,
                "course_id": r.course_id,
                "content_node_id": r.content_node_id,
                "kind": r.kind,
                "status": r.status,
                "created_at": r.created_at,
                "completed_at": r.completed_at,
                "total_count": len(r_items),
                "answered_count": sum(1 for it in r_items if it.answered_at is not None),
                "correct_count": sum(1 for it in r_items if it.is_correct is True),
            }
        )
    return summaries


async def validate_round_submission(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
    problem_id: uuid.UUID,
) -> tuple[QuizRound, QuizRoundItem]:
    """判分前快速校验轮次归属、活跃状态与防重提交。"""
    round_obj = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.id == round_id,
                QuizRound.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if round_obj is None:
        raise NotFoundError("Quiz round not found")

    if round_obj.kind != "quiz":
        raise ConflictError("Exam rounds must be submitted via the exam submit endpoint.")

    if round_obj.status != "in_progress":
        raise ConflictError(f"Quiz round is already {round_obj.status}.")

    if round_obj.expires_at is not None and as_utc(round_obj.expires_at) <= datetime.now(timezone.utc):
        round_obj.status = "abandoned"
        await db.commit()
        raise ConflictError("Quiz round has expired.")

    item = (
        await db.execute(
            select(QuizRoundItem).where(
                QuizRoundItem.round_id == round_id,
                QuizRoundItem.problem_id == problem_id,
            )
        )
    ).scalar_one_or_none()
    if item is None:
        raise ValidationError("This question does not belong to the specified quiz round.")

    if item.answered_at is not None:
        raise ConflictError("This question has already been answered in this round.")

    return round_obj, item


async def apply_round_item_answer(
    db: AsyncSession,
    *,
    round_obj: QuizRound,
    item: QuizRoundItem,
    user_answer: str,
    is_correct: bool,
) -> dict:
    """条件原子更新轮次作答状态；并发冲突时回滚整事务并抛 409，答完最后一题自动归档整轮。"""
    now_utc = datetime.now(timezone.utc)
    res = await db.execute(
        QuizRoundItem.__table__.update()
        .where(
            QuizRoundItem.id == item.id,
            QuizRoundItem.answered_at.is_(None),
        )
        .values(
            user_answer=user_answer,
            is_correct=is_correct,
            answered_at=now_utc,
        )
    )
    if (res.rowcount or 0) != 1:
        await db.rollback()
        raise ConflictError("This question has already been answered in this round.")

    # 直接以 SQL COUNT 查库统计，不依赖 ORM 内存缓存
    total_count = int(
        (
            await db.execute(
                select(func.count(QuizRoundItem.id)).where(QuizRoundItem.round_id == round_obj.id)
            )
        ).scalar()
        or 0
    )
    answered_count = int(
        (
            await db.execute(
                select(func.count(QuizRoundItem.id)).where(
                    QuizRoundItem.round_id == round_obj.id,
                    QuizRoundItem.answered_at.is_not(None),
                )
            )
        ).scalar()
        or 0
    )
    correct_count = int(
        (
            await db.execute(
                select(func.count(QuizRoundItem.id)).where(
                    QuizRoundItem.round_id == round_obj.id,
                    QuizRoundItem.is_correct.is_(True),
                )
            )
        ).scalar()
        or 0
    )

    if total_count > 0 and answered_count >= total_count:
        round_obj.status = "completed"
        round_obj.completed_at = now_utc

    await db.flush()
    return {
        "round_id": round_obj.id,
        "status": round_obj.status,
        "total_count": total_count,
        "answered_count": answered_count,
        "correct_count": correct_count,
        "completed_at": round_obj.completed_at,
    }


async def abandon_quiz_round(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
) -> dict:
    """放弃进行中的轮次（幂等）。"""
    round_obj = (
        await db.execute(
            select(QuizRound).where(
                QuizRound.id == round_id,
                QuizRound.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if round_obj is None:
        raise NotFoundError("Quiz round not found")

    if round_obj.status == "in_progress":
        round_obj.status = "abandoned"
        await db.flush()

    return {
        "id": round_obj.id,
        "status": round_obj.status,
    }
