"""目标保持率换算与用户级调度偏好解析（v0.14.0）。

遵循 D3 铁律：不修改 ``services/spaced_repetition/fsrs.py`` 核心权重，
仅使用 FSRS 标准保持率-间隔换算公式 ``interval = S * 9 * (1/R - 1)``
（当 ``R == 0.90`` 时缩放系数精确为 ``1.0``，与原逻辑 100% 恒等）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.schedule_clock import normalize_cutoff_hour, resolve_timezone
from models.course import Course
from models.preference import UserPreference

MIN_DESIRED_RETENTION = 0.80
MAX_DESIRED_RETENTION = 0.95
DEFAULT_DESIRED_RETENTION = 0.90

SCHEDULING_PREF_DIMENSIONS = frozenset(
    {
        "day_cutoff_hour",
        "schedule_timezone",
        "default_desired_retention",
    }
)


@dataclass(frozen=True)
class UserSchedulingPrefs:
    """用户与课程叠加后的有效调度偏好。"""

    day_cutoff_hour: int
    schedule_timezone: str
    default_desired_retention: float
    desired_retention: float  # 课程覆盖 > 用户默认 > 0.90


def normalize_desired_retention(value: Any, *, fallback: float = DEFAULT_DESIRED_RETENTION) -> float:
    """将目标保持率安全夹紧在 [0.80, 0.95] 区间。"""
    if value is None:
        return fallback
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    if parsed != parsed:  # NaN
        return fallback
    return round(max(MIN_DESIRED_RETENTION, min(MAX_DESIRED_RETENTION, parsed)), 4)


def scheduled_days_for_retention(
    stability_days: float,
    desired_retention: float = DEFAULT_DESIRED_RETENTION,
) -> int:
    """按 FSRS 标准保持率公式将 stability 换算为整数天复习间隔。

    公式：``t = 9 * S * (1/R - 1)``。
    当 ``R == 0.90`` 时 ``9 * (1/0.90 - 1) == 1.0``，精确恒等于 ``max(1, round(S))``。
    """
    r = normalize_desired_retention(desired_retention)
    s = max(0.1, float(stability_days or 0.1))
    if abs(r - DEFAULT_DESIRED_RETENTION) < 1e-6:
        return max(1, round(s))
    factor = 9.0 * (1.0 / r - 1.0)
    return max(1, round(s * factor))


def extract_course_desired_retention(course: Course | None) -> float | None:
    """从课程 metadata 提取课程级目标保持率覆盖值（未设置或非法返回 None）。"""
    if course is None or not isinstance(course.metadata_, dict):
        return None
    raw = course.metadata_.get("desired_retention")
    if raw is None:
        return None
    return normalize_desired_retention(raw)


async def resolve_user_scheduling_prefs(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    course: Course | None = None,
) -> UserSchedulingPrefs:
    """读取用户全局作息与保持率偏好（回退 config.settings），并叠加可选课程级保持率覆盖。"""
    rows = (
        await db.execute(
            select(UserPreference).where(
                UserPreference.user_id == user_id,
                UserPreference.scope == "global",
                UserPreference.course_id.is_(None),
                UserPreference.scene_type.is_(None),
                UserPreference.dismissed_at.is_(None),
                UserPreference.dimension.in_(SCHEDULING_PREF_DIMENSIONS),
            )
        )
    ).scalars().all()

    by_dim = {row.dimension: row.value for row in rows if isinstance(row.value, str)}

    cutoff_hour = normalize_cutoff_hour(
        by_dim.get("day_cutoff_hour", settings.day_cutoff_hour)
    )
    raw_tz = (by_dim.get("schedule_timezone") or settings.schedule_timezone or "Asia/Shanghai").strip()
    # 校验时区可解析（不可解析时仍保留字符串供 resolve_timezone 安全回退）
    resolve_timezone(raw_tz)

    default_ret = normalize_desired_retention(
        by_dim.get("default_desired_retention"),
        fallback=DEFAULT_DESIRED_RETENTION,
    )
    course_ret = extract_course_desired_retention(course)
    effective_ret = course_ret if course_ret is not None else default_ret

    return UserSchedulingPrefs(
        day_cutoff_hour=cutoff_hour,
        schedule_timezone=raw_tz or "Asia/Shanghai",
        default_desired_retention=default_ret,
        desired_retention=effective_ret,
    )
