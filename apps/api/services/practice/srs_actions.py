"""练习题复习退场阀服务（Easy 拉长间隔 / Suspend 暂停复习 / Resume 恢复复习）。

遵循设计约束：
- 零数据库表结构变更：暂停状态写入 ``PracticeProblem.problem_metadata``（构造新 dict 触发脏检查）；
- ``easy`` 操作先检查同日复习防护（FSRS-5 ``w[17:20]==0`` 时同日重复 review 既不拉长间隔又会双计次数）；
- 严禁改动 ``services/spaced_repetition/fsrs.py`` 任何公式。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal
import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc, utcnow
from libs.exceptions import ValidationError
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from services.progress.tracker import apply_problem_fsrs_review

ProblemSrsAction = Literal["easy", "suspend", "resume"]


def _is_problem_suspended(srs: ProblemSRS | None) -> bool:
    return bool(srs is not None and getattr(srs, "review_suspended", False))


async def _load_problem_srs(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem_id: uuid.UUID,
) -> ProblemSRS | None:
    result = await db.execute(
        select(ProblemSRS).where(
            ProblemSRS.user_id == user_id,
            ProblemSRS.problem_id == problem_id,
        )
    )
    return result.scalar_one_or_none()


async def _maybe_sync_primary_concept_easy(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem: PracticeProblem,
    effective_course_id: uuid.UUID | None,
    now: datetime,
) -> None:
    """当课程启用概念调度且题目关联主概念时，独立联动概念级 Easy（由概念层独立做同日防护）。"""
    if effective_course_id is None:
        return
    from config import settings
    from models.course import Course
    from services.loom_mastery import (
        apply_concept_srs_action,
        extract_problem_concept_names,
        resolve_knowledge_node,
    )

    kp_list = extract_problem_concept_names(problem.knowledge_points)
    if not kp_list:
        return

    course = (
        await db.execute(select(Course).where(Course.id == effective_course_id))
    ).scalars().first()
    meta = course.metadata_ if (course is not None and isinstance(course.metadata_, dict)) else {}
    raw_flag = meta.get("concept_scheduling_enabled")
    enabled = raw_flag if isinstance(raw_flag, bool) else settings.concept_scheduling_enabled
    if not enabled:
        return

    node = await resolve_knowledge_node(
        db,
        course_id=effective_course_id,
        concept_name=kp_list[0],
    )
    if node is None:
        return

    await apply_concept_srs_action(
        db,
        user_id=user_id,
        course_id=effective_course_id,
        concept_id=node.id,
        action="easy",
        now=now,
    )


_UNSET = object()


async def apply_problem_srs_action(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem: PracticeProblem,
    action: ProblemSrsAction,
    now: datetime | None = None,
    effective_course_id: uuid.UUID | None | object = _UNSET,
    problem_set_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """对单道题目执行复习退场/恢复动作（不提交事务，由路由统一 commit）。"""
    if action not in {"easy", "suspend", "resume"}:
        raise ValidationError(f"Unsupported SRS action '{action}'. Expected easy, suspend, or resume.")

    resolved_course_id: uuid.UUID | None = (
        problem.course_id if effective_course_id is _UNSET else effective_course_id  # type: ignore[assignment]
    )
    resolved_set_id: uuid.UUID | None = problem_set_id or problem.problem_set_id
    now_dt = as_utc(now) if now is not None else utcnow()

    if action == "easy":
        existing_srs = await _load_problem_srs(db, user_id=user_id, problem_id=problem.id)
        same_day = (
            existing_srs is not None
            and (existing_srs.fsrs_reps or 0) > 0
            and existing_srs.last_reviewed_at is not None
            and (now_dt - as_utc(existing_srs.last_reviewed_at)) < timedelta(days=1)
        )

        # 无论是否同日，点击 Easy 均在当前用户 ProblemSRS 上解除暂停并将未掌握错题标为已掌握（不写共享题库 metadata）
        if _is_problem_suspended(existing_srs):
            assert existing_srs is not None
            existing_srs.review_suspended = False

        await db.execute(
            update(WrongAnswer)
            .where(
                WrongAnswer.user_id == user_id,
                WrongAnswer.problem_id == problem.id,
                WrongAnswer.mastered.is_(False),
            )
            .values(mastered=True, last_reviewed_at=now_dt)
        )

        if same_day:
            await _maybe_sync_primary_concept_easy(
                db,
                user_id=user_id,
                problem=problem,
                effective_course_id=resolved_course_id,
                now=now_dt,
            )
            return {
                "problem_id": problem.id,
                "action": "easy",
                "review_suspended": False,
                "skipped_same_day": True,
                "next_review_at": (
                    as_utc(existing_srs.next_review_at)
                    if existing_srs is not None and existing_srs.next_review_at
                    else None
                ),
                "fsrs_stability": (
                    round(existing_srs.fsrs_stability or 0.0, 3)
                    if existing_srs is not None
                    else None
                ),
                "fsrs_state": existing_srs.fsrs_state if existing_srs is not None else None,
            }

        await apply_problem_fsrs_review(
            db,
            user_id,
            resolved_course_id,
            problem.id,
            True,
            now_dt,
            rating=4,
            problem_set_id=resolved_set_id,
        )
        await _maybe_sync_primary_concept_easy(
            db,
            user_id=user_id,
            problem=problem,
            effective_course_id=resolved_course_id,
            now=now_dt,
        )
        updated_srs = await _load_problem_srs(db, user_id=user_id, problem_id=problem.id)
        if updated_srs is not None and updated_srs.review_suspended:
            updated_srs.review_suspended = False
        return {
            "problem_id": problem.id,
            "action": "easy",
            "review_suspended": False,
            "skipped_same_day": False,
            "next_review_at": (
                as_utc(updated_srs.next_review_at)
                if updated_srs is not None and updated_srs.next_review_at
                else None
            ),
            "fsrs_stability": (
                round(updated_srs.fsrs_stability or 0.0, 3)
                if updated_srs is not None
                else None
            ),
            "fsrs_state": updated_srs.fsrs_state if updated_srs is not None else None,
        }

    if action == "suspend":
        existing_srs = await _load_problem_srs(db, user_id=user_id, problem_id=problem.id)
        if existing_srs is None:
            existing_srs = ProblemSRS(
                user_id=user_id,
                problem_id=problem.id,
                course_id=resolved_course_id,
                problem_set_id=resolved_set_id,
                review_suspended=True,
            )
            db.add(existing_srs)
            await db.flush()
        else:
            existing_srs.review_suspended = True
            if resolved_set_id is not None and existing_srs.problem_set_id is None:
                existing_srs.problem_set_id = resolved_set_id
        return {
            "problem_id": problem.id,
            "action": "suspend",
            "review_suspended": True,
            "skipped_same_day": False,
            "next_review_at": (
                as_utc(existing_srs.next_review_at)
                if existing_srs.next_review_at
                else None
            ),
            "fsrs_stability": round(existing_srs.fsrs_stability or 0.0, 3),
            "fsrs_state": existing_srs.fsrs_state,
        }

    # action == "resume"
    existing_srs = await _load_problem_srs(db, user_id=user_id, problem_id=problem.id)
    if existing_srs is not None and existing_srs.review_suspended:
        existing_srs.review_suspended = False
    return {
        "problem_id": problem.id,
        "action": "resume",
        "review_suspended": False,
        "skipped_same_day": False,
        "next_review_at": (
            as_utc(existing_srs.next_review_at)
            if existing_srs is not None and existing_srs.next_review_at
            else None
        ),
        "fsrs_stability": (
            round(existing_srs.fsrs_stability or 0.0, 3)
            if existing_srs is not None
            else None
        ),
        "fsrs_state": existing_srs.fsrs_state if existing_srs is not None else None,
    }
