"""Today queue — what should be reviewed right now.

This is the read side of ``problem_srs`` (see ``docs/HANDOFF.md`` §4 / D12):
the per-problem FSRS state is written on every quiz submission, but until this
router existed nothing ever read it back.

Scope, deliberately kept narrow for the first cut:

* **problem track only.** Flashcards keep a second, independent FSRS state
  inside ``generated_assets.content`` JSON (upstream design, HANDOFF §3.2).
  Merging that in requires walking JSON per course, so it is left as a
  follow-up and reported honestly as ``cards: []`` with ``cards_implemented``.
* **no sprint overlay yet.** D3 says sprinting may only re-order/filter the
  queue, never rewrite intervals. That hook lands later; ``rank`` is already
  the place it will go.
"""

import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.course import Course
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.user import User
from services.auth.dependency import get_current_user

router = APIRouter()

# Rough per-question time budget, in seconds. Only feeds ``est_minutes``;
# deliberately crude — a wrong estimate here costs a misleading number, not
# a wrong schedule.
_TIME_BUDGET = {
    "tf": 20,
    "mc": 45,
    "select_all": 60,
    "fill_blank": 60,
    "matching": 90,
    "short_answer": 120,
    "free_response": 180,
    "code_external": 300,
}
_DEFAULT_BUDGET = 60

# A problem counts as "overdue" (not merely due) once it has been waiting
# more than a day past its scheduled review.
OVERDUE_THRESHOLD = timedelta(hours=24)


def _as_aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes even for ``DateTime(timezone=True)``.

    Everything in this app is stored as UTC, so attach UTC when the tzinfo was
    dropped on the way out of the database.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _serialize(
    srs: ProblemSRS,
    problem: PracticeProblem,
    course: Course,
    now: datetime,
) -> dict[str, Any]:
    next_review = _as_aware(srs.next_review_at)
    overdue = next_review is not None and (now - next_review) > OVERDUE_THRESHOLD
    overdue_days = 0.0
    if next_review is not None:
        overdue_days = max(0.0, (now - next_review).total_seconds() / 86400.0)

    reviews = srs.total_reviews or 0
    # D11: "no evidence" is null, never 0.
    accuracy = (srs.total_correct / reviews) if reviews else None

    return {
        "problem_id": str(problem.id),
        "course_id": str(course.id),
        "course_name": course.name,
        "content_node_id": str(problem.content_node_id) if problem.content_node_id else None,
        "question_type": problem.question_type,
        "question": problem.question,
        "knowledge_points": problem.knowledge_points or [],
        "fsrs_state": srs.fsrs_state,
        "fsrs_stability": round(srs.fsrs_stability or 0.0, 3),
        "fsrs_difficulty": round(srs.fsrs_difficulty or 0.0, 2),
        "fsrs_reps": srs.fsrs_reps,
        "fsrs_lapses": srs.fsrs_lapses,
        "next_review_at": next_review.isoformat() if next_review else None,
        "last_reviewed_at": (
            _as_aware(srs.last_reviewed_at).isoformat() if srs.last_reviewed_at else None
        ),
        "overdue": overdue,
        "overdue_days": round(overdue_days, 2),
        "total_reviews": reviews,
        "total_correct": srs.total_correct or 0,
        "accuracy": accuracy,
        "est_seconds": _TIME_BUDGET.get(problem.question_type, _DEFAULT_BUDGET),
    }


@router.get(
    "",
    summary="Get today's review queue",
    description=(
        "Return the problems whose per-problem FSRS state is due now, most "
        "overdue first, plus an estimated study duration and a per-course "
        "breakdown. Read side of `problem_srs`."
    ),
)
async def get_today_queue(
    limit: int = Query(200, ge=1, le=1000, description="Maximum number of problems to return."),
    course_id: uuid.UUID | None = Query(None, description="Restrict the queue to one course."),
    ahead_hours: int = Query(
        0,
        ge=0,
        le=168,
        description="Also return problems falling due within this many hours (a look-ahead, not a reorder).",
    ),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Build the today queue for the current user.

    Ordering is `next_review_at ASC, fsrs_stability ASC`: the longest-waiting
    item first, and among equally-due items the least stable (most easily
    forgotten) first. This is the exact slot where the sprint overlay (D3)
    will re-rank later — it may only touch ordering, never the stored schedule.
    """
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=ahead_hours)

    stmt = (
        select(ProblemSRS, PracticeProblem, Course)
        .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
        .join(Course, ProblemSRS.course_id == Course.id)
        .where(
            ProblemSRS.user_id == user.id,
            ProblemSRS.next_review_at.isnot(None),
            ProblemSRS.next_review_at <= horizon,
            PracticeProblem.is_archived.is_(False),
        )
    )
    if course_id is not None:
        stmt = stmt.where(ProblemSRS.course_id == course_id)
    stmt = stmt.order_by(
        ProblemSRS.next_review_at.asc(),
        ProblemSRS.fsrs_stability.asc(),
    ).limit(limit)

    rows = (await db.execute(stmt)).all()

    due: list[dict[str, Any]] = []
    upcoming: list[dict[str, Any]] = []
    by_course: dict[str, dict[str, Any]] = {}

    for srs, problem, course in rows:
        item = _serialize(srs, problem, course, now)
        next_review = _as_aware(srs.next_review_at)
        bucket = "upcoming" if (next_review is not None and next_review > now) else "due"
        (due if bucket == "due" else upcoming).append(item)

        key = item["course_id"]
        entry = by_course.setdefault(
            key,
            {
                "course_id": key,
                "course_name": item["course_name"],
                "due": 0,
                "overdue": 0,
                "upcoming": 0,
            },
        )
        entry[bucket] += 1
        if item["overdue"]:
            entry["overdue"] += 1

    overdue_count = sum(1 for item in due if item["overdue"])
    est_seconds = sum(item["est_seconds"] for item in due + upcoming)

    return {
        "generated_at": now.isoformat(),
        "counts": {
            "due": len(due),
            "overdue": overdue_count,
            "upcoming": len(upcoming),
        },
        "est_minutes": int(math.ceil(est_seconds / 60.0)) if est_seconds else 0,
        "due": due,
        "upcoming": upcoming,
        # Second FSRS track (flashcards live inside generated_assets JSON).
        # Not implemented yet — reported explicitly instead of silently omitted.
        "cards": [],
        "cards_implemented": False,
        "by_course": sorted(
            by_course.values(),
            key=lambda entry: (-entry["due"], -entry["overdue"], entry["course_name"] or ""),
        ),
    }
