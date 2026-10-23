from datetime import date, time

from keira.schedule import FEED_TIME, is_feed_day, slot_of, to_tr, week_start


def test_tr_times_across_dst():
    assert to_tr(date(2026, 10, 31), time(8, 0)).strftime("%H:%M") == "18:00"
    assert to_tr(date(2026, 11, 2), time(8, 0)).strftime("%H:%M") == "19:00"


def test_to_tr_is_aware_istanbul():
    assert str(to_tr(date(2026, 10, 31), time(8, 0)).tzinfo) == "Europe/Istanbul"


def test_feed_days_and_week_start():
    assert is_feed_day(date(2026, 10, 26)) and not is_feed_day(date(2026, 10, 27))
    assert week_start(date(2026, 11, 1)) == date(2026, 10, 26)
    assert week_start(date(2026, 10, 26)) == date(2026, 10, 26)
    assert FEED_TIME == time(12, 0)


def test_slot_of_inclusive_bounds():
    assert slot_of(time(8, 0)) == "morning"
    assert slot_of(time(9, 0)) == "morning"
    assert slot_of(time(12, 0)) == "midday"
    assert slot_of(time(21, 0)) == "evening"
    assert slot_of(time(14, 0)) is None
    assert slot_of(time(7, 59)) is None
