from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

LA = ZoneInfo("America/Los_Angeles")
TR = ZoneInfo("Europe/Istanbul")

STORY_SLOTS: dict[str, tuple[time, time]] = {
    "morning": (time(8, 0), time(9, 0)),
    "midday": (time(11, 0), time(13, 0)),
    "afternoon": (time(15, 0), time(17, 0)),
    "evening": (time(19, 0), time(21, 0)),
}

FEED_WEEKDAYS = {0, 2, 4}
FEED_TIME = time(12, 0)


def slot_of(t: time) -> str | None:
    """Name of the story slot containing t (bounds inclusive), else None."""
    for name, (start, end) in STORY_SLOTS.items():
        if start <= t <= end:
            return name
    return None


def is_feed_day(d: date) -> bool:
    return d.weekday() in FEED_WEEKDAYS


def week_start(d: date) -> date:
    """The Monday of d's week."""
    return d - timedelta(days=d.weekday())


def to_tr(d: date, t: time) -> datetime:
    """Convert a Los Angeles wall-clock date/time to an aware Istanbul datetime."""
    return datetime.combine(d, t, tzinfo=LA).astimezone(TR)
