"""Today queue — what should be reviewed right now.

This is the read side of two independent scheduling tracks (HANDOFF §3.2):

* **problems** — ``problem_srs``, a real table written on every quiz submission.
* **flashcards** — FSRS state embedded in ``generated_assets.content`` JSON,
  written by ``POST /api/flashcards/review``. Cards are only reachable by
  walking JSON per course, which is why they were left out of the first cut.

Both are merged into one ordered ``due`` list so the client renders a single
queue. Each item carries ``kind`` so the UI can route a problem to the quiz tab
and a card to the flashcards tab.

Sprint overlay (D3) lives in ``services/sprint.py``. It may only re-rank this
queue — it never rewrites a stored interval.
"""

import json
import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.user import User
from services.auth.dependency import get_current_user
from services.sprint import SprintInfo, rank_key, sprint_info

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
CARD_BUDGET_SECONDS = 25

# Readers everywhere else filter on the plural "flashcards"; the demo seeder
# used to write the singular "flashcard", which made seeded cards invisible to
# every flashcard endpoint (fixed in services/templates/demo_course.py). Rows
# written before that fix still exist, so accept both spellings.
FLASHCARD_ASSET_TYPES = ("flashcards", "flashcard")

# A problem counts as "overdue" (not merely due) once it has been waiting
# more than a day past its scheduled review.
OVERDUE_THRESHOLD = timedelta(hours=24)

# Never-reviewed cards have no schedule at all, so they would all be "due" the
# moment they are generated. Cap how many enter one day's queue; the rest are
# reported in ``counts.cards_held_back`` rather than silently dropped.
DEFAULT_NEW_CARD_LIMIT = 20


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


def _parse_iso(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp out of JSON (card FSRS state).

    Returns None for anything unusable: a malformed card schedule makes the
    card look new rather than crashing the whole queue.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return _as_aware(parsed)


def _lateness(next_review: datetime | None, now: datetime) -> tuple[bool, float]:
    if next_review is None:
        return False, 0.0
    delta = now - next_review
    seconds = delta.total_seconds()
    return seconds > OVERDUE_THRESHOLD.total_seconds(), max(0.0, seconds / 86400.0)


def _serialize_problem(
    srs: ProblemSRS,
    problem: PracticeProblem,
    course: Course,
    now: datetime,
) -> dict[str, Any]:
    next_review = _as_aware(srs.next_review_at)
    overdue, overdue_days = _lateness(next_review, now)

    reviews = srs.total_reviews or 0
    # D11: "no evidence" is null, never 0.
    accuracy = (srs.total_correct / reviews) if reviews else None

    return {
        "kind": "problem",
        "problem_id": str(problem.id),
        "course_id": str(course.id),
        "course_name": course.name,
        "content_node_id": str(problem.content_node_id) if problem.content_node_id else None,
        "question_type": problem.question_type,
        "question": problem.question,
        "options": problem.options,
        "knowledge_points": problem.knowledge_points or [],
        "fsrs_state": srs.fsrs_state,
        "fsrs_stability": round(srs.fsrs_stability or 0.0, 3),
        "fsrs_difficulty": round(srs.fsrs_difficulty or 0.0, 2),
        "fsrs_reps": srs.fsrs_reps,
        "fsrs_lapses": srs.fsrs_lapses,
        "due_at": next_review.isoformat() if next_review else None,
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


def _safe_float(value: Any) -> float:
    """Card FSRS numbers come from JSON written by the LLM path.

    Anything unparseable degrades to 0.0 instead of taking the whole queue
    down — the card is then treated as new, which is the honest answer.
    """
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _serialize_card(
    card: dict[str, Any],
    *,
    batch: GeneratedAsset,
    course: Course,
    index: int,
    due_at: datetime | None,
    now: datetime,
) -> dict[str, Any]:
    """Queue item for a flashcard.

    ``question`` is the card front so the client can render one list without
    branching on shape. The full card lives in the top-level ``cards`` array so
    it can be posted straight back to ``/api/flashcards/review``.
    """
    overdue, overdue_days = _lateness(due_at, now)
    concepts = card.get("knowledge_points") or card.get("concepts") or []
    if isinstance(concepts, str):
        concepts = [concepts]
    fsrs = card.get("fsrs")
    if not isinstance(fsrs, dict):
        fsrs = {}

    return {
        "kind": "card",
        "card_key": f"{batch.batch_id}:{index}",
        "batch_id": str(batch.batch_id),
        "card_index": index,
        "course_id": str(course.id),
        "course_name": course.name,
        "question_type": "flashcard",
        "question": card.get("front") or "",
        "knowledge_points": concepts,
        "new": due_at is None,
        "fsrs_state": fsrs.get("state") or ("new" if due_at is None else "review"),
        "fsrs_stability": round(_safe_float(fsrs.get("stability")), 3),
        "fsrs_difficulty": round(_safe_float(fsrs.get("difficulty")), 2),
        "due_at": due_at.isoformat() if due_at else None,
        "overdue": overdue,
        "overdue_days": round(overdue_days, 2),
        # Cards have no right/wrong answer, so there is no accuracy to report.
        "accuracy": None,
        "est_seconds": CARD_BUDGET_SECONDS,
    }


@router.get(
    "",
    summary="Get today's review queue",
    description=(
        "Return every problem (from `problem_srs`) and every flashcard (from the "
        "FSRS state inside `generated_assets` JSON) that is due now, merged into "
        "one list ordered by due time. Includes an estimated duration and a "
        "per-course breakdown."
    ),
)
async def get_today_queue(
    limit: int = Query(200, ge=1, le=1000, description="Maximum number of problems to return."),
    course_id: uuid.UUID | None = Query(None, description="Restrict the queue to one course."),
    ahead_hours: int = Query(
        0,
        ge=0,
        le=168,
        description="Also return items falling due within this many hours (a look-ahead, not a reorder).",
    ),
    new_cards: int = Query(
        DEFAULT_NEW_CARD_LIMIT,
        ge=0,
        le=500,
        description="How many never-reviewed flashcards to admit (0 disables them).",
    ),
    sprint: bool = Query(
        True,
        description="Apply the exam sprint overlay (re-ranks only; never rewrites a schedule).",
    ),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Build the today queue for the current user.

    Ordering is `due_at ASC, problems before cards, stability ASC`: longest
    waiting first; among equally-due items the least stable (most easily
    forgotten) first. New cards have no due time and sort as if due now, which
    places them after everything that is already late.
    """
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=ahead_hours)

    # --- Track 1: problems (relational) -------------------------------------
    stmt = (
        select(ProblemSRS, PracticeProblem, Course)
        .join(PracticeProblem, ProblemSRS.problem_id == PracticeProblem.id)
        .join(Course, ProblemSRS.course_id == Course.id)
        .where(
            ProblemSRS.user_id == user.id,
            # Same defence as the card track: never surface another user's
            # course, and never trust a denormalised course_id that disagrees
            # with the problem's real course.
            Course.user_id == user.id,
            PracticeProblem.course_id == ProblemSRS.course_id,
            ProblemSRS.next_review_at.isnot(None),
            ProblemSRS.next_review_at <= horizon,
            PracticeProblem.is_archived.is_(False),
        )
    )
    if course_id is not None:
        stmt = stmt.where(ProblemSRS.course_id == course_id)
    stmt = stmt.order_by(ProblemSRS.next_review_at.asc(), ProblemSRS.fsrs_stability.asc())
    stmt = stmt.limit(limit)

    rows = (await db.execute(stmt)).all()

    # --- Track 2: flashcards (JSON) -----------------------------------------
    asset_stmt = (
        select(GeneratedAsset, Course)
        .join(Course, GeneratedAsset.course_id == Course.id)
        .where(
            GeneratedAsset.user_id == user.id,
            Course.user_id == user.id,
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
    )
    if course_id is not None:
        asset_stmt = asset_stmt.where(GeneratedAsset.course_id == course_id)
    asset_rows = (await db.execute(asset_stmt)).all()

    # --- Assemble ------------------------------------------------------------
    ranked: list[tuple[tuple, dict[str, Any]]] = []
    cards_payload: list[dict[str, Any]] = []
    by_course: dict[str, dict[str, Any]] = {}
    new_candidates: list[tuple[tuple[str, str, int], dict[str, Any], dict[str, Any], datetime]] = []
    cards_held_back = 0

    today_date = now.date()
    sprint_by_course: dict[str, SprintInfo] = {}
    # Names are cached next to the sprint state because a sprinting course does
    # not necessarily contribute a row to ``by_course``: an asset whose cards
    # are all scheduled in the future still registers the course here, yet adds
    # nothing to the queue breakdown. The banner needs the name either way.
    sprint_names: dict[str, str | None] = {}

    def sprint_of(course: Course) -> SprintInfo:
        key = str(course.id)
        info = sprint_by_course.get(key)
        if info is None:
            info = sprint_info(course.metadata_ if sprint else None, today_date)
            sprint_by_course[key] = info
        sprint_names[key] = course.name
        return info

    def course_bucket(cid: str, name: str | None, info: SprintInfo | None = None) -> dict[str, Any]:
        entry = by_course.setdefault(
            cid,
            {
                "course_id": cid,
                "course_name": name,
                "due": 0,
                "overdue": 0,
                "upcoming": 0,
                "cards_due": 0,
                "sprint": False,
                "days_to_exam": None,
            },
        )
        if info is not None:
            entry["sprint"] = info.active
            entry["days_to_exam"] = info.days_left
        return entry

    def admit(item: dict[str, Any], when: datetime, kind_rank: int, stability: float, info: SprintInfo) -> None:
        # Sprint rank first, then waiting time; kind_rank only breaks exact ties
        # so a problem never displaces an equally-due card by accident.
        ranked.append((rank_key(info, when, stability) + (kind_rank,), item))

    for srs, problem, course in rows:
        info = sprint_of(course)
        item = _serialize_problem(srs, problem, course, now)
        item["sprint"] = info.active
        item["days_to_exam"] = info.days_left
        next_review = _as_aware(srs.next_review_at)
        bucket = "upcoming" if (next_review is not None and next_review > now) else "due"
        item["bucket"] = bucket
        admit(item, next_review or now, 0, item["fsrs_stability"], info)
        entry = course_bucket(item["course_id"], item["course_name"], info)
        entry[bucket] += 1
        if item["overdue"]:
            entry["overdue"] += 1

    for asset, course in asset_rows:
        content = asset.content
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except (ValueError, TypeError):
                continue
        # A non-dict document has no cards in it at all — skip the asset rather
        # than pretending its cards are new.
        if not isinstance(content, dict):
            continue
        raw_cards = content.get("cards") or []
        if not isinstance(raw_cards, list):
            continue

        info = sprint_of(course)

        for index, card in enumerate(raw_cards):
            if not isinstance(card, dict) or card.get("is_archived") is True:
                continue
            fsrs = card.get("fsrs")
            if not isinstance(fsrs, dict):
                # Malformed schedule: treat the card as never reviewed.
                fsrs = {}
            due_at = _parse_iso(fsrs.get("due"))
            if due_at is not None and due_at > horizon:
                continue

            payload = {
                "course_id": str(course.id),
                **card,
                "batch_id": str(asset.batch_id),
                "card_index": index,
            }
            if due_at is None:
                new_candidates.append(
                    (
                        (course.name or "", str(asset.batch_id), index),
                        _serialize_card(
                            card, batch=asset, course=course, index=index, due_at=None, now=now
                        ),
                        payload,
                        now,
                        info,
                    )
                )
                continue

            item = _serialize_card(
                card, batch=asset, course=course, index=index, due_at=due_at, now=now
            )
            item["sprint"] = info.active
            item["days_to_exam"] = info.days_left
            item["bucket"] = "upcoming" if due_at > now else "due"
            admit(item, due_at, 1, item["fsrs_stability"], info)
            cards_payload.append(payload)
            entry = course_bucket(str(course.id), course.name, info)
            entry["cards_due"] += 1
            if item["bucket"] == "upcoming":
                entry["upcoming"] += 1

    # New cards enter last-in-first-out by course name so a day's intake is
    # stable across refreshes instead of following dict order.
    new_candidates.sort(key=lambda item: item[0])
    for _key, item, payload, when, info in new_candidates[: max(0, new_cards)]:
        item["sprint"] = info.active
        item["days_to_exam"] = info.days_left
        item["bucket"] = "due"
        admit(item, when, 1, item["fsrs_stability"], info)
        cards_payload.append(payload)
        course_bucket(item["course_id"], item["course_name"], info)["cards_due"] += 1
    cards_held_back = max(0, len(new_candidates) - max(0, new_cards))

    ranked.sort(key=lambda pair: pair[0])
    ordered = [item for _key, item in ranked]

    due = [item for item in ordered if item["bucket"] == "due"]
    upcoming = [item for item in ordered if item["bucket"] == "upcoming"]
    for item in ordered:
        item.pop("bucket", None)

    problem_due = [item for item in due if item["kind"] == "problem"]
    card_due = [item for item in due if item["kind"] == "card"]
    est_seconds = sum(item["est_seconds"] for item in due + upcoming)

    return {
        "generated_at": now.isoformat(),
        "counts": {
            "due": len(problem_due),
            "overdue": sum(1 for item in problem_due if item["overdue"]),
            "upcoming": len([item for item in upcoming if item["kind"] == "problem"]),
            "cards_due": len(card_due),
            "cards_new": sum(1 for item in card_due if item.get("new")),
            "cards_held_back": cards_held_back,
            "total_due": len(due),
        },
        "est_minutes": int(math.ceil(est_seconds / 60.0)) if est_seconds else 0,
        "due": due,
        "upcoming": upcoming,
        # Raw card objects with batch_id/card_index, ready to POST back to
        # /api/flashcards/review.
        "cards": cards_payload,
        "cards_implemented": True,
        # Which courses are in a sprint right now. Read-only report: the overlay
        # changed the order, it did not touch a single stored interval.
        "sprint": {
            "enabled": sprint,
            "active": any(info.active for info in sprint_by_course.values()),
            "courses": [
                {
                    "course_id": cid,
                    "course_name": sprint_names.get(cid),
                    "exam_date": info.exam_date.isoformat() if info.exam_date else None,
                    "days_to_exam": info.days_left,
                    "window_days": info.window_days,
                }
                for cid, info in sorted(sprint_by_course.items())
                if info.active
            ],
        },
        "by_course": sorted(
            by_course.values(),
            key=lambda entry: (
                -entry["due"] - entry["cards_due"],
                -entry["overdue"],
                entry["course_name"] or "",
            ),
        ),
    }
