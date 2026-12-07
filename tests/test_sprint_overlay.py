"""Unit tests for the exam sprint overlay (D3).

The overlay is allowed to re-rank the queue and nothing else, so these tests
are deliberately about ordering and activation, not about scheduling.
"""

from datetime import date, datetime, timedelta, timezone

from services.sprint import (
    DEFAULT_SPRINT_WINDOW_DAYS,
    SprintInfo,
    rank_key,
    sprint_info,
)

TODAY = date(2026, 12, 7)


def _due(offset_days: float) -> datetime:
    return datetime(2026, 12, 7, 12, tzinfo=timezone.utc) + timedelta(days=offset_days)


# ── Activation ──


def test_no_metadata_is_not_sprinting():
    info = sprint_info(None, TODAY)

    assert info.active is False
    assert info.exam_date is None
    assert info.days_left is None
    assert info.window_days == DEFAULT_SPRINT_WINDOW_DAYS


def test_exam_inside_the_window_sprints():
    info = sprint_info({"exam_date": "2026-12-12"}, TODAY)

    assert info.active is True
    assert info.days_left == 5
    assert info.exam_date == date(2026, 12, 12)


def test_exam_outside_the_window_does_not():
    info = sprint_info({"exam_date": "2027-01-30"}, TODAY)

    assert info.active is False
    assert info.days_left == 54


def test_custom_window_widens_the_trigger():
    info = sprint_info({"exam_date": "2026-12-30", "sprint_window_days": 30}, TODAY)

    assert info.active is True
    assert info.days_left == 23


def test_exam_today_is_active():
    info = sprint_info({"exam_date": "2026-12-07"}, TODAY)

    assert info.active is True
    assert info.days_left == 0


def test_past_exam_stops_boosting():
    info = sprint_info({"exam_date": "2026-12-01"}, TODAY)

    assert info.active is False
    assert info.days_left == -6


def test_forced_sprint_without_a_date():
    info = sprint_info({"sprint": True}, TODAY)

    assert info.active is True
    assert info.exam_date is None


def test_unparseable_date_is_ignored():
    info = sprint_info({"exam_date": "next tuesday"}, TODAY)

    assert info.active is False
    assert info.exam_date is None


def test_datetime_is_accepted_for_exam_date():
    info = sprint_info({"exam_date": datetime(2026, 12, 10, 9, 0)}, TODAY)

    assert info.active is True
    assert info.days_left == 3


def test_negative_window_falls_back_to_default():
    info = sprint_info({"exam_date": "2027-06-01", "sprint_window_days": -5}, TODAY)

    assert info.window_days == DEFAULT_SPRINT_WINDOW_DAYS


# ── Ordering ──


def test_sprint_outranks_a_longer_waiting_item():
    sprinting = sprint_info({"exam_date": "2026-12-09"}, TODAY)
    normal = sprint_info(None, TODAY)

    # The sprinting item is only an hour late; the normal one is a week late.
    assert rank_key(sprinting, _due(-0.04), 5.0) < rank_key(normal, _due(-7), 0.4)


def test_nearest_exam_sorts_first():
    near = sprint_info({"exam_date": "2026-12-08"}, TODAY)
    far = sprint_info({"exam_date": "2026-12-18"}, TODAY)

    assert rank_key(near, _due(-1), 5.0) < rank_key(far, _due(-30), 0.1)


def test_within_the_same_course_longest_waiting_first():
    same = sprint_info({"exam_date": "2026-12-09"}, TODAY)

    assert rank_key(same, _due(-5), 9.0) < rank_key(same, _due(-1), 0.4)


def test_equal_due_time_falls_back_to_stability():
    same = sprint_info(None, TODAY)

    assert rank_key(same, _due(-1), 0.4) < rank_key(same, _due(-1), 9.0)


def test_rank_is_stable_for_identical_inputs():
    info = SprintInfo(exam_date=None, days_left=None, window_days=14, active=False)

    assert rank_key(info, _due(-1), 1.0) == rank_key(info, _due(-1), 1.0)


# ── Only an ACTIVE sprint may move anything ──


def test_past_exam_ranks_exactly_like_no_exam():
    past = sprint_info({"exam_date": "2026-12-01"}, TODAY)
    none = sprint_info(None, TODAY)

    # A finished exam must not keep boosting the course: the exam-date field
    # falls back to the neutral value, so ordering is decided by due time.
    assert rank_key(past, _due(-30), 9.0)[:2] == (1, 10**6)
    assert rank_key(past, _due(-30), 9.0)[:2] == rank_key(none, _due(-1), 0.4)[:2]


def test_exam_outside_the_window_ranks_exactly_like_no_exam():
    far = sprint_info({"exam_date": "2027-06-01"}, TODAY)
    none = sprint_info(None, TODAY)

    assert rank_key(far, _due(-1), 1.0)[:2] == rank_key(none, _due(-1), 1.0)[:2] == (1, 10**6)


def test_active_sprint_is_the_only_thing_that_changes_the_first_keys():
    active = sprint_info({"exam_date": "2026-12-09"}, TODAY)
    past = sprint_info({"exam_date": "2026-12-01"}, TODAY)

    assert rank_key(active, _due(-1), 5.0)[:2] == (0, 2)
    assert rank_key(past, _due(-1), 5.0)[:2] == (1, 10**6)
