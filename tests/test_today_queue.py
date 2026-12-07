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
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.user import User
from routers.today import OVERDUE_THRESHOLD, get_today_queue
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


async def _queue(db, user, *, limit=200, course_id=None, ahead_hours=0):
    return await get_today_queue(
        limit=limit,
        course_id=course_id,
        ahead_hours=ahead_hours,
        user=user,
        db=db,
    )


# ── Empty state ──


@pytest.mark.asyncio
async def test_empty_queue_has_zero_counts(db, user):
    result = await _queue(db, user)

    assert result["counts"] == {"due": 0, "overdue": 0, "upcoming": 0}
    assert result["due"] == []
    assert result["upcoming"] == []
    assert result["est_minutes"] == 0
    assert result["by_course"] == []
    # Second FSRS track is explicitly reported as unimplemented, not omitted.
    assert result["cards"] == []
    assert result["cards_implemented"] is False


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

    assert without["counts"] == {"due": 0, "overdue": 0, "upcoming": 0}
    assert with_lookahead["counts"] == {"due": 0, "overdue": 0, "upcoming": 1}
    assert with_lookahead["upcoming"][0]["overdue"] is False


@pytest.mark.asyncio
async def test_barely_due_is_due_but_not_overdue(db, user, course):
    await _make_due(db, user, course, due_in=timedelta(minutes=-5))

    result = await _queue(db, user)

    assert result["counts"] == {"due": 1, "overdue": 0, "upcoming": 0}
    assert result["due"][0]["overdue"] is False


@pytest.mark.asyncio
async def test_past_threshold_is_overdue(db, user, course):
    late = OVERDUE_THRESHOLD + timedelta(hours=6)
    await _make_due(db, user, course, due_in=-late)

    result = await _queue(db, user)

    assert result["counts"] == {"due": 1, "overdue": 1, "upcoming": 0}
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

    await _make_due(db, stranger, course, due_in=timedelta(days=-1))

    assert (await _queue(db, user))["due"] == []
    assert (await _queue(db, stranger))["counts"]["due"] == 1
