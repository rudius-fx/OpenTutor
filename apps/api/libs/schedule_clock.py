"""本地日切时钟（M1c P4 日粒度调度纯函数工具）。

将任意 UTC/aware datetime 换算到用户本地学习日（默认凌晨 04:00 日切、Asia/Shanghai 时区），
保证 `ConceptMastery.due_date` 严格按本地日粒度判定，消除跨时区歧义与 00:00–04:00 跨日误判。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import settings
from libs.datetime_utils import as_utc

logger = logging.getLogger(__name__)

_WARNED_TIMEZONES: set[str] = set()
_FIXED_FALLBACK_OFFSETS: dict[str, timedelta] = {
    "asia/shanghai": timedelta(hours=8),
    "asia/chongqing": timedelta(hours=8),
    "asia/hong_kong": timedelta(hours=8),
    "asia/taipei": timedelta(hours=8),
    "utc": timedelta(hours=0),
    "etc/utc": timedelta(hours=0),
}


def normalize_cutoff_hour(cutoff_hour: int | None = None) -> int:
    """将日切小时安全夹紧在 0..23。"""
    raw = settings.day_cutoff_hour if cutoff_hour is None else cutoff_hour
    try:
        hour = int(raw)
    except (TypeError, ValueError):
        return 4
    return max(0, min(23, hour))


def resolve_timezone(tz_name: str | None = None) -> tzinfo:
    """解析 IANA 时区名；Windows 缺少 tzdata 时对 Asia/Shanghai 安全回退 UTC+8。"""
    name = (tz_name or settings.schedule_timezone or "Asia/Shanghai").strip() or "Asia/Shanghai"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        key = name.lower()
        offset = _FIXED_FALLBACK_OFFSETS.get(key)
        if offset is not None:
            if name not in _WARNED_TIMEZONES:
                _WARNED_TIMEZONES.add(name)
                logger.warning("ZoneInfo '%s' unavailable; falling back to fixed UTC offset %s", name, offset)
            return timezone(offset)
        if name not in _WARNED_TIMEZONES:
            _WARNED_TIMEZONES.add(name)
            logger.warning("Unknown timezone '%s'; falling back to UTC", name)
        return timezone.utc


def study_day_for(
    dt: datetime,
    *,
    tz_name: str | None = None,
    cutoff_hour: int | None = None,
) -> date:
    """返回给定时刻所属的本地逻辑学习日（早于 cutoff_hour 归属前一天）。"""
    tz = resolve_timezone(tz_name)
    cutoff = normalize_cutoff_hour(cutoff_hour)
    local_dt = as_utc(dt).astimezone(tz)
    if local_dt.hour < cutoff:
        return (local_dt - timedelta(days=1)).date()
    return local_dt.date()


def study_day_cutoff_utc(
    day: date,
    *,
    tz_name: str | None = None,
    cutoff_hour: int | None = None,
) -> datetime:
    """返回指定逻辑学习日 ``day`` 的起始日切时刻（UTC aware datetime）。"""
    tz = resolve_timezone(tz_name)
    cutoff = normalize_cutoff_hour(cutoff_hour)
    local_start = datetime.combine(day, time(hour=cutoff, minute=0, second=0), tzinfo=tz)
    return local_start.astimezone(timezone.utc)


def next_day_cutoff_utc(
    day: date,
    *,
    tz_name: str | None = None,
    cutoff_hour: int | None = None,
) -> datetime:
    """返回逻辑学习日 ``day`` 结束/次日开始时的日切时刻（UTC aware datetime）。"""
    return study_day_cutoff_utc(day + timedelta(days=1), tz_name=tz_name, cutoff_hour=cutoff_hour)


def due_date_from_scheduled_days(
    now: datetime,
    scheduled_days: int,
    *,
    tz_name: str | None = None,
    cutoff_hour: int | None = None,
) -> date:
    """按 FSRS 整数天间隔推算本地逻辑到期日（至少推进 1 天）。"""
    today = study_day_for(now, tz_name=tz_name, cutoff_hour=cutoff_hour)
    return today + timedelta(days=max(1, int(scheduled_days)))


def horizon_study_day(
    now: datetime,
    ahead_hours: int = 0,
    *,
    tz_name: str | None = None,
    cutoff_hour: int | None = None,
) -> date:
    """将 ``ahead_hours`` 换算为提前到哪一天的逻辑学习日。"""
    target_dt = as_utc(now) + timedelta(hours=max(0, int(ahead_hours)))
    return study_day_for(target_dt, tz_name=tz_name, cutoff_hour=cutoff_hour)


def overdue_days_for_date(due_date: date | None, today: date) -> tuple[bool, int]:
    """按天判定概念是否逾期，返回 ``(is_overdue, overdue_days)``。"""
    if due_date is None:
        return False, 0
    diff = (today - due_date).days
    return diff > 0, max(0, diff)
