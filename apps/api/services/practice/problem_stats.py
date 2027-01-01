"""题目作答聚合统计与暂停复习集合共享查询助手。"""

from __future__ import annotations

import uuid

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.sql_utils import chunked_values
from models.practice import PracticeResult
from models.problem_srs import ProblemSRS


async def load_user_problem_stats(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem_ids: list[uuid.UUID],
    exclude_manual_from_correct: bool = False,
) -> dict[uuid.UUID, tuple[int, int, int]]:
    """按 500 条分批 GROUP BY 聚合用户在目标题目集合上的 (total, correct, graded) 统计。"""
    if not problem_ids:
        return {}
    graded_cond = or_(
        PracticeResult.judge_mode.is_(None),
        PracticeResult.judge_mode != "manual",
    )
    graded_expr = case((graded_cond, 1), else_=0)
    correct_cond = (
        PracticeResult.is_correct.is_(True) & graded_cond
        if exclude_manual_from_correct
        else PracticeResult.is_correct.is_(True)
    )
    correct_expr = case((correct_cond, 1), else_=0)

    out: dict[uuid.UUID, tuple[int, int, int]] = {}
    for pid_chunk in chunked_values(problem_ids):
        rows = (
            await db.execute(
                select(
                    PracticeResult.problem_id,
                    func.count(PracticeResult.id),
                    func.sum(correct_expr),
                    func.sum(graded_expr),
                )
                .where(
                    PracticeResult.user_id == user_id,
                    PracticeResult.problem_id.in_(pid_chunk),
                )
                .group_by(PracticeResult.problem_id)
            )
        ).all()
        for pid, total, correct, graded in rows:
            out[pid] = (int(total or 0), int(correct or 0), int(graded or 0))
    return out


async def load_suspended_problem_ids(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem_ids: list[uuid.UUID],
) -> set[uuid.UUID]:
    """按 500 条分批查询用户在 ProblemSRS 中标记为暂停复习的题目 ID 集合。"""
    if not problem_ids:
        return set()
    out: set[uuid.UUID] = set()
    for pid_chunk in chunked_values(problem_ids):
        rows = (
            await db.execute(
                select(ProblemSRS.problem_id).where(
                    ProblemSRS.user_id == user_id,
                    ProblemSRS.problem_id.in_(pid_chunk),
                    ProblemSRS.review_suspended.is_(True),
                )
            )
        ).scalars().all()
        out.update(rows)
    return out
