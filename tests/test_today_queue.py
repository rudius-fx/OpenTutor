"""Unit tests for the today queue (`GET /api/today`).

The endpoint function is called directly against a real in-memory SQLite
database with the user object passed in, mirroring ``test_quiz_submission.py``.
Every query parameter is passed explicitly because the defaults are FastAPI
``Query(...)`` markers, not plain values.
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from database import Base
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.user import User
from models.user_flashcard_srs import UserFlashcardSRS
from routers.today import OVERDUE_THRESHOLD, get_today_queue
from services.progress.tracker import _apply_problem_fsrs_review
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

# ── Fixtures ──


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session

    await engine.dispose()


@pytest_asyncio.fixture
async def user(db):
    u = User(id=uuid.uuid4(), name="Queue Tester")
    db.add(u)
    await db.flush()
    return u


@pytest_asyncio.fixture
async def course(db, user):
    c = Course(id=uuid.uuid4(), user_id=user.id, name="Geography 101")
    db.add(c)
    await db.flush()
    return c


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _make_due(
    db,
    user,
    course,
    *,
    due_in=None,
    due_at=None,
    question="Capital of France?",
    question_type="mc",
    stability=0.4,
    archived=False,
    reviews=1,
    correct=1,
    course_override=None,
):
    """Create a problem plus its per-problem FSRS row, due at ``now + due_in``."""
    at = due_at if due_at is not None else _now() + due_in
    problem = PracticeProblem(
        id=uuid.uuid4(),
        course_id=(course_override or course).id,
        question_type=question_type,
        question=question,
        correct_answer="Paris",
        knowledge_points=["capitals"],
        is_archived=archived,
    )
    db.add(problem)
    await db.flush()

    srs = ProblemSRS(
        id=uuid.uuid4(),
        user_id=user.id,
        problem_id=problem.id,
        course_id=(course_override or course).id,
        fsrs_stability=stability,
        fsrs_difficulty=5.0,
        fsrs_reps=reviews,
        fsrs_state="review",
        next_review_at=at,
        last_reviewed_at=_now() - timedelta(days=1),
        total_reviews=reviews,
        total_correct=correct,
    )
    db.add(srs)
    await db.commit()
    return problem


async def _queue(db, user, *, limit=200, course_id=None, ahead_hours=0, new_cards=20, sprint=True):
    return await get_today_queue(
        limit=limit,
        course_id=course_id,
        ahead_hours=ahead_hours,
        new_cards=new_cards,
        sprint=sprint,
        user=user,
        db=db,
    )


def _problem_counts(result):
    """The problem-only counters, so assertions do not break when new keys land."""
    counts = result["counts"]
    return {key: counts[key] for key in ("due", "overdue", "upcoming")}


# ── Empty state ──


@pytest.mark.asyncio
async def test_empty_queue_has_zero_counts(db, user):
    result = await _queue(db, user)

    assert _problem_counts(result) == {"due": 0, "overdue": 0, "upcoming": 0}
    assert result["counts"]["cards_due"] == 0
    assert result["counts"]["total_due"] == 0
    assert result["due"] == []
    assert result["upcoming"] == []
    assert result["est_minutes"] == 0
    assert result["by_course"] == []
    # Both scheduling tracks are wired up now.
    assert result["cards"] == []
    assert result["cards_implemented"] is True


# ── Buckets ──


@pytest.mark.asyncio
async def test_future_problem_is_not_due(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(days=3))

    result = await _queue(db, user)

    assert result["counts"]["due"] == 0
    assert result["due"] == []


@pytest.mark.asyncio
async def test_problem_due_in_the_next_hour_appears_with_lookahead(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(minutes=30))

    without = await _queue(db, user)
    with_lookahead = await _queue(db, user, ahead_hours=2)

    assert _problem_counts(without) == {"due": 0, "overdue": 0, "upcoming": 0}
    assert _problem_counts(with_lookahead) == {"due": 0, "overdue": 0, "upcoming": 1}
    assert with_lookahead["upcoming"][0]["overdue"] is False


@pytest.mark.asyncio
async def test_barely_due_is_due_but_not_overdue(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(minutes=-5))

    result = await _queue(db, user)

    assert _problem_counts(result) == {"due": 1, "overdue": 0, "upcoming": 0}
    assert result["due"][0]["overdue"] is False


@pytest.mark.asyncio
async def test_past_threshold_is_overdue(db, user, course):
    late = OVERDUE_THRESHOLD + timedelta(hours=6)
    await _make_due(db, user, course, due_in=-late)

    result = await _queue(db, user)

    assert _problem_counts(result) == {"due": 1, "overdue": 1, "upcoming": 0}
    item = result["due"][0]
    assert item["overdue"] is True
    assert item["overdue_days"] > 1.0


# ── Ordering ──


@pytest.mark.asyncio
async def test_longest_waiting_first(db, user, course):
    old = await _make_due(db, user, course, due_in=timedelta(days=-5), question="old")
    recent = await _make_due(db, user, course, due_in=timedelta(days=-1), question="recent")

    result = await _queue(db, user)

    assert [item["question"] for item in result["due"]] == ["old", "recent"]
    assert result["due"][0]["problem_id"] == str(old.id)
    assert result["due"][1]["problem_id"] == str(recent.id)


@pytest.mark.asyncio
async def test_equal_due_time_puts_least_stable_first(db, user, course):
    # Same due instant, different stability: the fragile one must come first.
    same_instant = _now() - timedelta(days=1)
    stable = await _make_due(
        db, user, course, due_at=same_instant, stability=9.0, question="stable"
    )
    fragile = await _make_due(
        db, user, course, due_at=same_instant, stability=0.4, question="fragile"
    )

    result = await _queue(db, user)

    questions = [item["question"] for item in result["due"]]
    assert questions == ["fragile", "stable"], questions
    assert result["due"][0]["problem_id"] == str(fragile.id)
    assert result["due"][1]["problem_id"] == str(stable.id)


# ── Filtering ──


@pytest.mark.asyncio
async def test_archived_problems_are_excluded(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(days=-1), archived=True)

    result = await _queue(db, user)

    assert result["due"] == []


@pytest.mark.asyncio
async def test_course_filter_and_limit(db, user, course):
    other = Course(id=uuid.uuid4(), user_id=user.id, name="History 201")
    db.add(other)
    await db.flush()

    await _make_due(db, user, course, due_in=timedelta(days=-2), question="a")
    await _make_due(db, user, course, due_in=timedelta(days=-1), question="b")
    await _make_due(db, user, other, due_in=timedelta(days=-1), question="c")

    all_courses = await _queue(db, user)
    only_history = await _queue(db, user, course_id=other.id)
    limited = await _queue(db, user, limit=1)

    assert all_courses["counts"]["due"] == 3
    assert [item["question"] for item in only_history["due"]] == ["c"]
    assert len(limited["due"]) == 1
    assert limited["due"][0]["question"] == "a"


# ── Derived values ──


@pytest.mark.asyncio
async def test_accuracy_is_null_without_reviews(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(days=-1), reviews=0, correct=0)

    item = (await _queue(db, user))["due"][0]

    # D11: "no evidence" must be null, never 0.
    assert item["accuracy"] is None
    assert item["total_reviews"] == 0


@pytest.mark.asyncio
async def test_accuracy_and_estimate(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(days=-1), reviews=4, correct=3)

    result = await _queue(db, user)
    item = result["due"][0]

    assert item["accuracy"] == pytest.approx(0.75)
    assert item["est_seconds"] == 45  # mc budget
    assert result["est_minutes"] == 1


@pytest.mark.asyncio
async def test_by_course_aggregates(db, user, course):
    other = Course(id=uuid.uuid4(), user_id=user.id, name="History 201")
    db.add(other)
    await db.flush()

    await _make_due(db, user, course, due_in=timedelta(days=-3), question="a")
    # One hour late: due, but under the 24h overdue threshold.
    await _make_due(db, user, course, due_in=timedelta(hours=-1), question="b")
    await _make_due(db, user, other, due_in=timedelta(days=-1), question="c")

    result = await _queue(db, user)

    assert result["by_course"][0]["course_name"] == "Geography 101"
    assert result["by_course"][0]["due"] == 2
    assert result["by_course"][0]["overdue"] == 1
    assert result["by_course"][1]["course_name"] == "History 201"
    assert result["by_course"][1]["due"] == 1


@pytest.mark.asyncio
async def test_other_users_rows_are_invisible(db, user, course):
    stranger = User(id=uuid.uuid4(), name="Stranger")
    db.add(stranger)
    await db.flush()
    stranger_course = Course(id=uuid.uuid4(), user_id=stranger.id, name="Stranger's course")
    db.add(stranger_course)
    await db.flush()

    await _make_due(db, stranger, stranger_course, due_in=timedelta(days=-1))

    assert (await _queue(db, user))["due"] == []
    assert (await _queue(db, stranger))["counts"]["due"] == 1


# ── Flashcard track (FSRS state inside generated_assets JSON) ──


def _due_card(offset: timedelta, *, front="Q", state="review", stability=1.0):
    return {
        "front": front,
        "back": "A",
        "fsrs": {
            "due": (_now() + offset).isoformat(),
            "state": state,
            "stability": stability,
            "difficulty": 5.0,
        },
    }


async def _make_card_asset(
    db, user, course, cards, *, asset_type="flashcards", archived=False, content=None
):
    batch_id = uuid.uuid4()
    asset = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course.id,
        asset_type=asset_type,
        title="Deck",
        content=content if content is not None else {"cards": cards},
        batch_id=batch_id,
        is_archived=archived,
    )
    db.add(asset)
    # v0.42.0：闪卡 FSRS 统一落库至 user_flashcard_srs，测试辅助同步写入
    if isinstance(cards, list):
        for idx, card in enumerate(cards):
            if not isinstance(card, dict):
                continue
            fsrs = card.get("fsrs")
            if not isinstance(fsrs, dict):
                continue
            raw_due = fsrs.get("due")
            if not isinstance(raw_due, str):
                continue
            try:
                due_dt = datetime.fromisoformat(raw_due.replace("Z", "+00:00"))
            except ValueError:
                continue
            try:
                stability = float(fsrs.get("stability", 0.0))
            except (TypeError, ValueError):
                stability = 0.0
            try:
                difficulty = float(fsrs.get("difficulty", 5.0))
            except (TypeError, ValueError):
                difficulty = 0.0
            db.add(
                UserFlashcardSRS(
                    id=uuid.uuid4(),
                    user_id=user.id,
                    course_id=course.id,
                    batch_id=batch_id,
                    card_index=idx,
                    fsrs_difficulty=difficulty,
                    fsrs_stability=stability,
                    fsrs_reps=int(fsrs.get("reps", 1) or 1),
                    fsrs_lapses=int(fsrs.get("lapses", 0) or 0),
                    fsrs_state=str(fsrs.get("state") or "review"),
                    due_at=due_dt,
                    total_reviews=max(1, int(fsrs.get("reps", 1) or 1)),
                )
            )
    await db.commit()
    return asset


@pytest.mark.asyncio
async def test_due_card_is_merged_into_the_queue(db, user, course):
    await _make_card_asset(db, user, course, [_due_card(timedelta(hours=-2), front="card q")])

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 1
    assert result["counts"]["due"] == 0  # problem counter stays problem-only
    assert result["counts"]["total_due"] == 1
    assert len(result["due"]) == 1

    item = result["due"][0]
    assert item["kind"] == "card"
    assert item["question"] == "card q"
    assert item["card_index"] == 0
    assert item["new"] is False
    assert item["overdue"] is False
    assert item["accuracy"] is None


@pytest.mark.asyncio
async def test_future_card_is_not_due(db, user, course):
    await _make_card_asset(db, user, course, [_due_card(timedelta(days=3))])

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 0
    assert result["due"] == []


@pytest.mark.asyncio
async def test_card_payload_can_be_posted_back_for_review(db, user, course):
    asset = await _make_card_asset(
        db, user, course, [{"front": "a", "back": "b"}, _due_card(timedelta(hours=-1))]
    )

    # new_cards=0 so only the scheduled card shows up and the payload shape is
    # unambiguous.
    result = await _queue(db, user, new_cards=0)

    assert len(result["cards"]) == 1
    payload = result["cards"][0]
    assert payload["front"] == "Q"
    assert payload["batch_id"] == str(asset.batch_id)
    assert payload["card_index"] == 1


@pytest.mark.asyncio
async def test_new_cards_are_capped_and_the_overflow_is_reported(db, user, course):
    cards = [{"front": f"new {i}", "back": "A"} for i in range(5)]
    await _make_card_asset(db, user, course, cards)

    result = await _queue(db, user, new_cards=2)

    assert result["counts"]["cards_due"] == 2
    assert result["counts"]["cards_new"] == 2
    assert result["counts"]["cards_held_back"] == 3
    assert all(item["new"] is True for item in result["due"])


@pytest.mark.asyncio
async def test_new_cards_can_be_disabled(db, user, course):
    await _make_card_asset(db, user, course, [{"front": "a", "back": "b"}])

    result = await _queue(db, user, new_cards=0)

    assert result["counts"]["cards_due"] == 0
    assert result["counts"]["cards_held_back"] == 1
    assert result["due"] == []


@pytest.mark.asyncio
async def test_legacy_singular_asset_type_is_still_read(db, user, course):
    # Rows seeded before the demo_course fix use "flashcard" (singular).
    await _make_card_asset(db, user, course, [_due_card(timedelta(hours=-1))], asset_type="flashcard")

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 1


@pytest.mark.asyncio
async def test_archived_card_asset_is_excluded(db, user, course):
    await _make_card_asset(db, user, course, [_due_card(timedelta(hours=-1))], archived=True)

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 0


@pytest.mark.asyncio
async def test_cards_respect_the_course_filter(db, user, course):
    other = Course(id=uuid.uuid4(), user_id=user.id, name="History 201")
    db.add(other)
    await db.flush()

    await _make_card_asset(db, user, course, [_due_card(timedelta(hours=-1))])
    await _make_card_asset(db, user, other, [_due_card(timedelta(hours=-1))])

    assert (await _queue(db, user))["counts"]["cards_due"] == 2
    assert (await _queue(db, user, course_id=other.id))["counts"]["cards_due"] == 1


@pytest.mark.asyncio
async def test_problems_and_cards_are_ordered_together(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(days=-3), question="old problem")
    await _make_card_asset(db, user, course, [_due_card(timedelta(days=-1), front="newer card")])

    result = await _queue(db, user)

    assert [item["kind"] for item in result["due"]] == ["problem", "card"]
    assert [item["question"] for item in result["due"]] == ["old problem", "newer card"]


@pytest.mark.asyncio
async def test_cards_count_toward_the_time_estimate(db, user, course):
    await _make_card_asset(db, user, course, [_due_card(timedelta(hours=-1))])

    result = await _queue(db, user)

    # 25s for one card rounds up to a minute.
    assert result["due"][0]["est_seconds"] == 25
    assert result["est_minutes"] == 1
    assert result["by_course"][0]["cards_due"] == 1


# ── Sprint overlay (D3: re-ranks only, never reschedules) ──


def _exam_in(days: int) -> str:
    return (_now().date() + timedelta(days=days)).isoformat()


async def _make_course(db, user, name, metadata=None):
    c = Course(id=uuid.uuid4(), user_id=user.id, name=name, metadata_=metadata or {})
    db.add(c)
    await db.flush()
    return c


@pytest.mark.asyncio
async def test_sprint_course_outranks_a_longer_waiting_one(db, user):
    normal = await _make_course(db, user, "Normal")
    exam_course = await _make_course(db, user, "Exam Soon", {"exam_date": _exam_in(3)})

    await _make_due(db, user, normal, due_in=timedelta(days=-7), question="week old")
    await _make_due(db, user, exam_course, due_in=timedelta(hours=-1), question="exam soon")

    boosted = await _queue(db, user)

    assert [item["question"] for item in boosted["due"]] == ["exam soon", "week old"]
    assert boosted["due"][0]["sprint"] is True
    assert boosted["due"][0]["days_to_exam"] == 3
    assert boosted["due"][1]["sprint"] is False


@pytest.mark.asyncio
async def test_sprint_can_be_switched_off(db, user):
    normal = await _make_course(db, user, "Normal")
    exam_course = await _make_course(db, user, "Exam Soon", {"exam_date": _exam_in(3)})

    await _make_due(db, user, normal, due_in=timedelta(days=-7), question="week old")
    await _make_due(db, user, exam_course, due_in=timedelta(hours=-1), question="exam soon")

    plain = await _queue(db, user, sprint=False)

    assert [item["question"] for item in plain["due"]] == ["week old", "exam soon"]
    assert plain["sprint"] == {"enabled": False, "active": False, "courses": []}
    assert plain["due"][1]["sprint"] is False


@pytest.mark.asyncio
async def test_sprint_summary_reports_the_course(db, user):
    exam_course = await _make_course(db, user, "Exam Soon", {"exam_date": _exam_in(2)})
    await _make_due(db, user, exam_course, due_in=timedelta(hours=-1))

    result = await _queue(db, user)

    assert result["sprint"]["enabled"] is True
    assert result["sprint"]["active"] is True
    assert len(result["sprint"]["courses"]) == 1
    entry = result["sprint"]["courses"][0]
    assert entry["course_id"] == str(exam_course.id)
    assert entry["days_to_exam"] == 2
    assert result["by_course"][0]["sprint"] is True


@pytest.mark.asyncio
async def test_sprint_summary_names_a_course_with_nothing_due(db, user):
    """A sprinting course can be missing from `by_course`, so its name travels on the entry.

    `by_course` is built from admitted queue items only. An asset whose cards
    are all scheduled in the future still registers the course as sprinting,
    which used to leave the UI building its banner out of an empty string.
    """
    exam_course = await _make_course(db, user, "Exam Soon", {"exam_date": _exam_in(2)})
    await _make_card_asset(db, user, exam_course, [_due_card(timedelta(days=30))])

    result = await _queue(db, user)

    assert result["due"] == []
    assert result["upcoming"] == []
    assert result["by_course"] == []
    assert result["sprint"]["active"] is True
    entry = result["sprint"]["courses"][0]
    assert entry["course_id"] == str(exam_course.id)
    assert entry["course_name"] == "Exam Soon"


@pytest.mark.asyncio
async def test_sprint_does_not_touch_the_schedule(db, user):
    """The overlay may reorder, never reschedule — the stored row must be identical."""
    normal = await _make_course(db, user, "Normal")
    exam_course = await _make_course(db, user, "Exam Soon", {"exam_date": _exam_in(3)})
    older = await _make_due(db, user, normal, due_in=timedelta(days=-7))
    newer = await _make_due(db, user, exam_course, due_in=timedelta(hours=-1))

    before = {
        row.problem_id: row.next_review_at
        for row in (await db.execute(select(ProblemSRS))).scalars().all()
    }

    await _queue(db, user)

    after = {
        row.problem_id: row.next_review_at
        for row in (await db.execute(select(ProblemSRS))).scalars().all()
    }
    assert before == after
    assert older.id in after and newer.id in after


# ── Malformed card data must degrade, never 500 (A1) ──


@pytest.mark.asyncio
async def test_non_dict_asset_content_is_skipped_entirely(db, user, course):
    # A document that is not an object has no cards in it at all.
    await _make_card_asset(db, user, course, [], content=["not", "a", "dict"])

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 0
    assert result["counts"]["cards_held_back"] == 0
    assert result["due"] == []


@pytest.mark.asyncio
async def test_card_with_non_dict_fsrs_is_treated_as_new(db, user, course):
    await _make_card_asset(db, user, course, [{"front": "x", "back": "y", "fsrs": "oops"}])

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 1
    assert result["due"][0]["new"] is True
    assert result["due"][0]["due_at"] is None


@pytest.mark.asyncio
async def test_card_with_unparseable_stability_does_not_break_the_queue(db, user, course):
    await _make_card_asset(
        db,
        user,
        course,
        [
            {
                "front": "x",
                "back": "y",
                "fsrs": {
                    "due": (_now() + timedelta(hours=-1)).isoformat(),
                    "stability": "abc",
                    "difficulty": None,
                },
            }
        ],
    )

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 1
    item = result["due"][0]
    assert item["fsrs_stability"] == 0.0
    assert item["fsrs_difficulty"] == 0.0
    assert item["new"] is False


@pytest.mark.asyncio
async def test_cards_array_survives_a_non_object_card(db, user, course):
    await _make_card_asset(db, user, course, ["just a string", _due_card(timedelta(hours=-1))])

    result = await _queue(db, user)

    assert result["counts"]["cards_due"] == 1
    assert len(result["cards"]) == 1


# ── Cross-user / inconsistent rows must never surface (A4) ──


@pytest.mark.asyncio
async def test_problem_whose_course_belongs_to_someone_else_is_excluded(db, user, course):
    stranger = User(id=uuid.uuid4(), name="Stranger")
    db.add(stranger)
    await db.flush()
    stranger_course = Course(id=uuid.uuid4(), user_id=stranger.id, name="Not yours")
    db.add(stranger_course)
    await db.flush()

    # A row that says "this user has work in someone else's course".
    await _make_due(db, user, stranger_course, due_in=timedelta(days=-1))

    assert (await _queue(db, user))["due"] == []


@pytest.mark.asyncio
async def test_problem_whose_denormalised_course_disagrees_is_excluded(db, user, course):
    other = Course(id=uuid.uuid4(), user_id=user.id, name="Other")
    db.add(other)
    await db.flush()

    problem = await _make_due(db, user, course, due_in=timedelta(days=-1))

    # Corrupt the denormalised copy so it no longer matches the problem's course.
    row = (
        await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == problem.id))
    ).scalar_one()
    row.course_id = other.id
    await db.commit()

    assert (await _queue(db, user))["due"] == []


@pytest.mark.asyncio
async def test_orphan_review_rows_are_ignored(db, user, course):
    """A review row whose problem or course no longer exists must not break the queue.

    Deleting a course cascades to its problems but the ``problem_srs`` rows can
    be left behind by a partial delete or a hand-edited database. The joins
    already drop them; this locks that in, because a row that reaches
    ``_serialize_problem`` would raise on the missing problem.
    """
    await _make_due(db, user, course, due_in=timedelta(hours=-1), question="alive")

    # Due in the past, but there is no such problem any more.
    db.add(
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=uuid.uuid4(),
            course_id=course.id,
            fsrs_stability=1.0,
            fsrs_difficulty=5.0,
            fsrs_reps=1,
            fsrs_state="review",
            next_review_at=_now() - timedelta(days=1),
            total_reviews=1,
            total_correct=1,
        )
    )
    # A real problem, but its course row is gone.
    ghost_course_id = uuid.uuid4()
    ghost_problem = PracticeProblem(
        id=uuid.uuid4(),
        course_id=ghost_course_id,
        question_type="mc",
        question="ghost",
        correct_answer="A",
        knowledge_points=[],
    )
    db.add(ghost_problem)
    await db.flush()
    db.add(
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=ghost_problem.id,
            course_id=ghost_course_id,
            fsrs_stability=1.0,
            fsrs_difficulty=5.0,
            fsrs_reps=1,
            fsrs_state="review",
            next_review_at=_now() - timedelta(days=1),
            total_reviews=1,
            total_correct=1,
        )
    )
    await db.commit()

    result = await _queue(db, user)

    assert [item["question"] for item in result["due"]] == ["alive"]
    assert result["counts"]["due"] == 1
    assert [entry["course_name"] for entry in result["by_course"]] == ["Geography 101"]


# ── Problem-level FSRS write is an idempotent upsert (A3) ──


async def _bare_problem(db, course, question="bare"):
    problem = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        question_type="mc",
        question=question,
        correct_answer="A",
        knowledge_points=[],
    )
    db.add(problem)
    await db.commit()
    return problem


@pytest.mark.asyncio
async def test_problem_fsrs_write_twice_keeps_a_single_row(db, user, course):
    problem = await _bare_problem(db, course)

    await _apply_problem_fsrs_review(db, user.id, course.id, problem.id, True)
    await db.commit()
    await _apply_problem_fsrs_review(db, user.id, course.id, problem.id, True)
    await db.commit()

    rows = (
        await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == problem.id))
    ).scalars().all()

    assert len(rows) == 1
    assert rows[0].total_reviews == 2
    assert rows[0].total_correct == 2
    assert rows[0].fsrs_reps == 2


@pytest.mark.asyncio
async def test_problem_fsrs_write_reuses_a_row_another_writer_created(db, user, course):
    problem = await _bare_problem(db, course)

    # Someone else got there first.
    db.add(
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=problem.id,
            course_id=course.id,
            fsrs_stability=1.0,
            fsrs_difficulty=5.0,
            fsrs_state="review",
            total_reviews=7,
        )
    )
    await db.commit()

    await _apply_problem_fsrs_review(db, user.id, course.id, problem.id, False)
    await db.commit()

    rows = (
        await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == problem.id))
    ).scalars().all()

    assert len(rows) == 1
    assert rows[0].total_reviews == 8
    # The wrong answer was recorded against the pre-existing row, not a new one.
    assert rows[0].last_rating == 1


@pytest.mark.asyncio
async def test_today_queue_includes_problem_options_and_card_course_id(db, user, course):
    problem = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        question_type="mc",
        question="Pick A",
        options={"A": "Alpha", "B": "Beta"},
        correct_answer="A",
        order_index=1,
    )
    db.add(problem)
    await db.flush()
    db.add(
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=problem.id,
            course_id=course.id,
            fsrs_state="review",
            fsrs_stability=1.0,
            fsrs_difficulty=5.0,
            next_review_at=_now() - timedelta(hours=2),
            total_reviews=1,
            total_correct=1,
        )
    )
    batch_id = uuid.uuid4()
    db.add(
        GeneratedAsset(
            id=uuid.uuid4(),
            user_id=user.id,
            course_id=course.id,
            asset_type="flashcards",
            title="Deck",
            batch_id=batch_id,
            content={"cards": [{"front": "F1", "back": "B1", "fsrs": {}}]},
        )
    )
    await db.commit()

    data = await get_today_queue(
        limit=200,
        course_id=None,
        ahead_hours=0,
        new_cards=20,
        sprint=True,
        user=user,
        db=db,
    )
    prob_item = next(item for item in data["due"] if item["kind"] == "problem")
    assert prob_item["options"] == {"A": "Alpha", "B": "Beta"}
    assert len(data["cards"]) == 1
    assert data["cards"][0]["course_id"] == str(course.id)
    assert data["cards"][0]["batch_id"] == str(batch_id)
    assert data["cards"][0]["card_index"] == 0


