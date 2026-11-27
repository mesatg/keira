import re
from datetime import date, time
from typing import Literal

from pydantic import BaseModel, field_validator

from keira.character import Scene
from keira.schedule import FEED_TIME, STORY_SLOTS, slot_of

MAX_OVERLAY = 32
STORIES_PER_DAY = 3  # the user reviews at most 3 a day
_TWO_SENTENCES = re.compile(r"[.!?]+\s+\S")
MAX_CAPTION = 300
REQUIRED_SLOTS = ("morning", "evening")
CAPTION_TAG = "#virtualcreator"
ITEM_ID_RE = re.compile(r"(story_\d+|post_\d+)")


class WeeklyArc(BaseModel):
    week_start: date  # a Monday
    title: str
    beats: list[str]  # 7 beats, Mon -> Sun
    post_day: int  # 0=Mon..6=Sun: the day of the week's photo-dump post
    reels_days: list[int]  # exactly 2 distinct weekdays, different from post_day


def arc_errors(arc: WeeklyArc) -> list[str]:
    errors: list[str] = []
    if len(arc.beats) != 7:
        errors.append(f"need exactly 7 beats (Monday to Sunday), got {len(arc.beats)}")
    if not 0 <= arc.post_day <= 6:
        errors.append(f"post_day must be 0 (Monday) to 6 (Sunday), got {arc.post_day}")
    days = arc.reels_days
    if len(days) != 2 or len(set(days)) != 2:
        errors.append(f"reels_days must be exactly 2 distinct weekdays, got {days}")
    if any(not 0 <= x <= 6 for x in days):
        errors.append(f"reels_days values must be 0 (Monday) to 6 (Sunday), got {days}")
    if arc.post_day in days:
        errors.append("reels_days must not include post_day")
    return errors


class PlannedItem(BaseModel):
    id: str  # "story_1".. / "post_1"..
    kind: Literal["story", "feed"]
    la_time: time
    scene: Scene
    overlay_text: str | None = None  # stories only, optional, <= 32 chars
    overlay_position: Literal["top", "center", "bottom"] = "bottom"
    caption: str | None = None  # post_1 only, <= 300, ends with #virtualcreator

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


# Someone else can only take her photo when someone is with her.
# Motion blur or a shaky frame needs something moving.
MOTION_RE = re.compile(r"\b(gym|workout|working out|pilates|walk\w*|run|runs|running|jog\w*|hik\w*|danc\w*|laugh\w*)")

COMPANY_WORDS = ("friend", "party", "crowd", "concert", "date night", "group")


def _by_number(feeds: list[PlannedItem]) -> list[PlannedItem]:
    return sorted(feeds, key=lambda f: int(f.id.split("_")[1]) if f.id.split("_")[-1].isdigit() else 0)


def _post_order(feeds: list[PlannedItem]) -> list[bool]:
    """Expected keira_visible per post slot: Keira first, then alternate while both kinds remain."""
    kei = sum(f.scene.keira_visible for f in feeds)
    other = len(feeds) - kei
    order, last = [], False
    for _ in feeds:
        take = (not last) if kei and other else bool(kei)
        order.append(take)
        kei, other = (kei - 1, other) if take else (kei, other - 1)
        last = take
    return order


def validate_day_plan(plan: DayPlan, *, post_day: bool) -> list[str]:
    """Return human-readable rule violations (empty list = valid)."""
    errors: list[str] = []
    stories = [i for i in plan.items if i.kind == "story"]
    feeds = [i for i in plan.items if i.kind == "feed"]

    ids = [i.id for i in plan.items]
    bad_ids = [i for i in ids if not ITEM_ID_RE.fullmatch(i)]
    if bad_ids:
        errors.append(f"invalid item ids (need story_<n> or post_<n>): {', '.join(bad_ids)}")
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    if dupes:
        errors.append(f"duplicate item ids: {', '.join(dupes)}")

    if len(stories) != STORIES_PER_DAY:
        errors.append(f"need exactly {STORIES_PER_DAY} stories, got {len(stories)}")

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
        if s.overlay_text and _TWO_SENTENCES.search(s.overlay_text.strip()):
            errors.append(f"{s.id} overlay_text must be one short phrase or one sentence, not two")
        if s.overlay_text and s.scene.keira_visible and s.overlay_position != "bottom":
            errors.append(f"{s.id} shows Keira, so overlay_position must be bottom (not over her face)")
        if s.caption is not None:
            errors.append(f"{s.id} is a story and must not have a caption")
    for name in REQUIRED_SLOTS:
        if name not in covered:
            errors.append(f"no story in the {name} slot")

    for item in plan.items:
        if not item.scene.keira_visible:
            continue
        scene_text = f"{item.scene.framing} {item.scene.setting}".lower()
        if "selfie" not in scene_text and not any(w in scene_text for w in COMPANY_WORDS):
            errors.append(
                f"{item.id} shows Keira but nobody is with her to take the photo: make the framing a "
                "selfie (front-camera at arm's length or a mirror selfie), or put the friends in the scene"
            )

    rough = [s.id for s in stories if s.scene.capture != "clean"]
    if len(rough) > 1:
        errors.append(
            f"too many blurry or imperfect stories ({', '.join(rough)}): keep at most one non-clean capture a day"
        )
    for item in plan.items:
        if item.scene.capture in ("motion_blur", "shaky"):
            text = f"{item.scene.framing} {item.scene.setting} {item.scene.expression}".lower()
            if not MOTION_RE.search(text):
                errors.append(
                    f"{item.id} is {item.scene.capture} but nothing moves: use it only for a workout, walk, run, "
                    "dance or a mid-laugh selfie, otherwise make it clean"
                )

    if stories:
        if not any(s.scene.keira_visible for s in stories):
            errors.append("need at least one story showing Keira (keira_visible true)")
        if all(s.scene.keira_visible for s in stories):
            errors.append("need at least one POV story (keira_visible false)")

    if post_day:
        if not 3 <= len(feeds) <= 7:
            errors.append(f"post day needs a photo dump of 3-7 post items, got {len(feeds)}")
        if feeds and not any(f.id == "post_1" for f in feeds):
            errors.append("post day needs post_1 (it carries the caption)")
    elif feeds:
        errors.append("post items not allowed on a non-post day")

    if feeds and _post_order(feeds) != [f.scene.keira_visible for f in _by_number(feeds)]:
        errors.append(
            "post photos must alternate: one with Keira, one without, starting with Keira, "
            "until one kind runs out"
        )

    for f in feeds:
        first = f.id == "post_1"
        if first and not f.scene.keira_visible:
            errors.append(f"{f.id} feed must show Keira (keira_visible must be true)")
        if f.la_time != FEED_TIME:
            errors.append(f"{f.id} must be at {FEED_TIME:%H:%M} (feed time)")
        if f.overlay_text is not None:
            errors.append(f"{f.id} is a feed item and must not have overlay_text")
        if first:
            if not f.caption or not f.caption.endswith(CAPTION_TAG):
                errors.append(f"{f.id} caption must end with {CAPTION_TAG}")
            if f.caption and len(f.caption) > MAX_CAPTION:
                errors.append(f"{f.id} caption is {len(f.caption)} chars, max {MAX_CAPTION}")
        elif f.caption is not None:
            errors.append(f"{f.id} must not have a caption (only post_1 does)")

    return errors
