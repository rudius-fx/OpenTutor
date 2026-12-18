"""P4 冲刺考后一键重排服务（D3 / P4）。

职责：
1. 解除课程的冲刺覆盖层（归档旧 ``exam_date`` 至 ``last_exam_date``、清空活跃 ``exam_date``、关闭 ``sprint``）；
2. 在 ``smooth_spread`` 模式下，将冲刺期堆积在近期（``<= now + spread_days``）的题目轨（``ProblemSRS``）
   与概念轨（``ConceptMastery``，经单写者 ``loom_mastery.reschedule_course_concepts_after_exam``）
   按稳定性从弱到强平滑分散到 ``[+1d, +spread_days]``；
3. 严守 D3 底线：绝不修改 ``fsrs.py`` 公式，绝不拉早已有远期记忆，绝不改写 ``stability`` / ``difficulty`` / ``reps`` / ``lapses``。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from models.course import Course
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from services.loom_mastery import reschedule_course_concepts_after_exam
from services.spaced_repetition.retention import resolve_user_scheduling_prefs

PostExamResetMode = Literal["smooth_spread", "clear_sprint_only"]
_ACTIVE_PROBLEM_SRS_STATES = ("review", "learning", "relearning")


def _is_problem_suspended(problem: PracticeProblem) -> bool:
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    return bool(meta.get("review_suspended"))


async def execute_post_exam_reset(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    mode: PostExamResetMode = "smooth_spread",
    spread_days: int = 7,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行考后一键重排（仅 flush，由调用方路由提交事务）。"""
    now_utc = as_utc(now) if now is not None else datetime.now(timezone.utc)
    safe_spread_days = max(3, min(30, int(spread_days)))

    prefs = await resolve_user_scheduling_prefs(db, user_id, course=course)

    # 1. 解除冲刺覆盖层并保留历史痕迹（构造新 dict 赋值，避免 JSON 原地修改丢脏标记）
    old_meta = dict(course.metadata_) if isinstance(course.metadata_, dict) else {}
    raw_exam_date = old_meta.get("exam_date")
    cleared_exam_date = (
        str(raw_exam_date).strip()[:10]
        if isinstance(raw_exam_date, str) and raw_exam_date.strip()
        else None
    )
    cleared_forced_sprint = bool(old_meta.get("sprint"))

    updated_meta = dict(old_meta)
    if cleared_exam_date is not None:
        updated_meta["last_exam_date"] = cleared_exam_date
    updated_meta.pop("exam_date", None)
    updated_meta["sprint"] = False
    updated_meta["last_post_exam_reset_at"] = now_utc.isoformat()
    course.metadata_ = updated_meta

    rescheduled_problems = 0
    rescheduled_concepts = 0

    if mode == "smooth_spread":
        # 2. 平滑分散近期堆积的 ProblemSRS（Python 层统一用 as_utc 比较，规避 SQLite 时区字符串差异）
        horizon_utc = now_utc + timedelta(days=safe_spread_days)
        rows = (
            await db.execute(
                select(ProblemSRS, PracticeProblem)
                .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
                .where(
                    ProblemSRS.user_id == user_id,
                    ProblemSRS.course_id == course.id,
                    ProblemSRS.fsrs_state.in_(_ACTIVE_PROBLEM_SRS_STATES),
                    ProblemSRS.next_review_at.is_not(None),
                    PracticeProblem.is_archived.is_(False),
                )
            )
        ).all()

        candidates: list[tuple[ProblemSRS, datetime]] = []
        for srs, problem in rows:
            if _is_problem_suspended(problem):
                continue
            due_dt = as_utc(srs.next_review_at)
            if due_dt <= horizon_utc:
                candidates.append((srs, due_dt))

        # 最薄弱（stability 最低）排最前，均匀分散到 [now + 1d, now + spread_days]
        candidates.sort(
            key=lambda pair: (
                float(pair[0].fsrs_stability or 0.0),
                pair[1],
                str(pair[0].id),
            )
        )
        total = len(candidates)
        if total > 0:
            for idx, (srs, old_due_dt) in enumerate(candidates):
                # 均匀映射到 1..safe_spread_days 天
                offset_days = 1 + (idx * safe_spread_days) // total
                offset_days = min(safe_spread_days, max(1, offset_days))
                target_dt = now_utc + timedelta(days=offset_days)
                if target_dt > old_due_dt:
                    srs.next_review_at = target_dt
                    rescheduled_problems += 1

        # 3. 经 ConceptMastery 单写者平滑分散概念轨（双时钟同步）
        rescheduled_concepts = await reschedule_course_concepts_after_exam(
            db,
            user_id=user_id,
            course_id=course.id,
            spread_days=safe_spread_days,
            tz_name=prefs.schedule_timezone,
            cutoff_hour=prefs.day_cutoff_hour,
            now=now_utc,
        )

    await db.flush()
    return {
        "course_id": course.id,
        "mode": mode,
        "spread_days": safe_spread_days,
        "cleared_exam_date": cleared_exam_date,
        "cleared_forced_sprint": cleared_forced_sprint,
        "rescheduled_problems": rescheduled_problems,
        "rescheduled_concepts": rescheduled_concepts,
        "reset_at": now_utc,
    }
