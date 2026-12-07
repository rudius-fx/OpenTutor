"""Sprint overlay — re-rank the review queue when an exam is close (D3).

The hard rule for this module: **it never writes a schedule.** No interval, no
stability, no due date is modified here. It answers one question only — "what
order should today's queue be in?" — and everything it touches lives in
``Course.metadata_`` JSON, which needs no migration.

Configuration lives on the course:

.. code-block:: json

    {
      "exam_date": "2026-12-20",
      "sprint_window_days": 14,      // optional, defaults to 14
      "sprint": true                 // optional: force sprint without a date
    }

Rationale for JSON instead of a column: ``app_auto_create_tables`` only runs
``create_all``, which does not ALTER existing tables. A new column would leave
every existing install (including the one with real review history) missing it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

# How long before the exam the overlay starts re-ranking.
DEFAULT_SPRINT_WINDOW_DAYS = 14
_MAX_WINDOW_DAYS = 365


@dataclass(frozen=True)
class SprintInfo:
    """Whether a course is sprinting, and how hard."""

    exam_date: date | None
    days_left: int | None
    window_days: int
    active: bool

    @property
    def rank(self) -> int:
        """0 sorts before 1, so an active sprint always outranks a normal course."""
        return 0 if self.active else 1


def _parse_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        text = value.strip()
        try:
            return date.fromisoformat(text[:10])
        except (ValueError, TypeError):
            return None
    return None


def _parse_window(value: object) -> int:
    try:
        window = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_SPRINT_WINDOW_DAYS
    if window < 0:
        return DEFAULT_SPRINT_WINDOW_DAYS
    return min(window, _MAX_WINDOW_DAYS)


def sprint_info(metadata: dict | None, today: date) -> SprintInfo:
    """Resolve the sprint state of one course.

    A course without ``exam_date`` and without ``sprint: true`` is simply not
    sprinting — that is the normal case and must stay cheap.
    """
    meta = metadata if isinstance(metadata, dict) else {}
    window = _parse_window(meta.get("sprint_window_days"))
    exam_date = _parse_date(meta.get("exam_date"))
    forced = bool(meta.get("sprint"))

    if exam_date is None:
        return SprintInfo(exam_date=None, days_left=None, window_days=window, active=forced)

    days_left = (exam_date - today).days
    # A past exam stops boosting: the point of the overlay is to catch the exam,
    # not to keep prioritising a course forever.
    active = 0 <= days_left <= window
    return SprintInfo(exam_date=exam_date, days_left=days_left, window_days=window, active=active)


def rank_key(info: SprintInfo, due_at: datetime | None, stability: float) -> tuple:
    """Sort key for one queue item.

    Active-sprint courses first (nearest exam first), then everything by how
    long it has been waiting, then by fragility. ``due_at`` is never compared
    across the sprint boundary — that is the whole point of the overlay.

    A course with an exam *outside* the window (already past, or months away)
    must sort exactly like a course with no exam at all. Only ``active`` may
    move the queue.
    """
    exam_days = info.days_left if (info.active and info.days_left is not None) else 10**6
    return (
        info.rank,
        exam_days,
        due_at.timestamp() if due_at is not None else float("inf"),
        stability,
    )
