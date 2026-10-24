from datetime import date, time
from typing import Literal

import re

from pydantic import BaseModel, field_validator

from keira.character import Scene
from keira.schedule import FEED_TIME, STORY_SLOTS, is_feed_day, slot_of

MAX_OVERLAY = 60
MAX_CAPTION = 2200
CAPTION_TAG = "#virtualcreator"
ITEM_ID_RE = re.compile(r"(story_\d+|feed)")


class WeeklyArc(BaseModel):
    week_start: date  # a Monday
    title: str
    beats: list[str]  # 7 beats, Mon -> Sun


class PlannedItem(BaseModel):
    id: str  # "story_1".. / "feed"
    kind: Literal["story", "feed"]
    la_time: time
    scene: Scene
    overlay_text: str | None = None  # stories only, <= 60 chars
    caption: str | None = None  # feed only, <= 2200, ends with #virtualcreator

    @field_validator("la_time")
    @classmethod
    def _naive_wall_clock(cls, v: time) -> time:
        return v.replace(tzinfo=None)


class DayPlan(BaseModel):
    date: date
    arc_beat: str
    items: list[PlannedItem]
    manual_tasks: list[str] = []
    life_log_entry: str


class QAResult(BaseModel):
    passed: bool
    same_person: bool
    beauty_mark: Literal["left_cheek", "right_cheek", "not_visible"]
    issues: list[str] = []


def validate_day_plan(plan: DayPlan) -> list[str]:
    """Return human-readable rule violations (empty list = valid)."""
    errors: list[str] = []
    stories = [i for i in plan.items if i.kind == "story"]
    feeds = [i for i in plan.items if i.kind == "feed"]

    ids = [i.id for i in plan.items]
    bad_ids = [i for i in ids if not ITEM_ID_RE.fullmatch(i)]
    if bad_ids:
        errors.append(f"invalid item ids (need story_<n> or feed): {', '.join(bad_ids)}")
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    if dupes:
        errors.append(f"duplicate item ids: {', '.join(dupes)}")

    if not 4 <= len(stories) <= 6:
        errors.append(f"need 4-6 stories, got {len(stories)}")

    covered: set[str] = set()
    for s in stories:
        slot = slot_of(s.la_time)
        if slot is None:
            errors.append(
                f"{s.id} at {s.la_time:%H:%M} is outside every story slot "
                f"({', '.join(f'{n} {a:%H:%M}-{b:%H:%M}' for n, (a, b) in STORY_SLOTS.items())})"
            )
        else:
            covered.add(slot)
        if s.overlay_text is not None and len(s.overlay_text) > MAX_OVERLAY:
            errors.append(
                f"{s.id} overlay_text is {len(s.overlay_text)} chars, max {MAX_OVERLAY}"
            )
        if s.caption is not None:
            errors.append(f"{s.id} is a story and must not have a caption")
    for name in STORY_SLOTS:
        if name not in covered:
            errors.append(f"no story in the {name} slot")

    if stories:
        if not any(s.scene.keira_visible for s in stories):
            errors.append("need at least one story showing Keira (keira_visible true)")
        if all(s.scene.keira_visible for s in stories):
            errors.append("need at least one POV story (keira_visible false)")

    if is_feed_day(plan.date):
        if len(feeds) != 1:
            errors.append(f"feed day needs exactly one feed item, got {len(feeds)}")
    elif feeds:
        errors.append("feed item not allowed on a non-feed day")

    for f in feeds:
        if not f.scene.keira_visible:
            errors.append(f"{f.id} feed must show Keira (keira_visible must be true)")
        if f.la_time != FEED_TIME:
            errors.append(f"{f.id} must be at {FEED_TIME:%H:%M} (feed time)")
        if f.overlay_text is not None:
            errors.append(f"{f.id} is a feed item and must not have overlay_text")
        if not f.caption or not f.caption.endswith(CAPTION_TAG):
            errors.append(f"{f.id} caption must end with {CAPTION_TAG}")
        if f.caption and len(f.caption) > MAX_CAPTION:
            errors.append(f"{f.id} caption is {len(f.caption)} chars, max {MAX_CAPTION}")

    return errors
