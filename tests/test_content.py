from datetime import date, time

import pytest

from keira.character import Scene
from keira.content import DayPlan, PlannedItem, QAResult, WeeklyArc, validate_day_plan

SCENE = Scene(
    setting="cafe", outfit="denim jacket", lighting="soft", framing="selfie", expression="smile"
)
STORY_TIMES = [time(8, 30), time(11, 30), time(12, 30), time(16, 0), time(20, 0)]


def story(i: int, t: time, overlay: str | None = "hi") -> PlannedItem:
    return PlannedItem(id=f"story_{i}", kind="story", la_time=t, scene=SCENE, overlay_text=overlay)


def feed(caption: str = "nice day #virtualcreator") -> PlannedItem:
    return PlannedItem(id="feed", kind="feed", la_time=time(12, 0), scene=SCENE, caption=caption)


def plan(d: date, stories: list[PlannedItem], with_feed: bool) -> DayPlan:
    items = list(stories) + ([feed()] if with_feed else [])
    return DayPlan(date=d, arc_beat="beat", items=items, manual_tasks=[], life_log_entry="log")


POV_SCENE = SCENE.model_copy(update={"keira_visible": False})


def stories(times=STORY_TIMES) -> list[PlannedItem]:
    out = [story(i + 1, t) for i, t in enumerate(times)]
    out[1] = out[1].model_copy(update={"scene": POV_SCENE})
    return out


MONDAY = date(2026, 10, 26)
TUESDAY = date(2026, 10, 27)


def valid_monday() -> DayPlan:
    return plan(MONDAY, stories(), True)


def has(msgs: list[str], word: str) -> bool:
    return any(word in m for m in msgs)


def test_valid_plan_has_no_violations():
    assert validate_day_plan(valid_monday()) == []
    assert validate_day_plan(plan(TUESDAY, stories(), False)) == []


def test_six_and_four_stories_ok_three_and_seven_not():
    assert validate_day_plan(plan(TUESDAY, stories(STORY_TIMES + [time(20, 30)]), False)) == []
    assert validate_day_plan(plan(TUESDAY, stories([STORY_TIMES[0], STORY_TIMES[1], STORY_TIMES[3], STORY_TIMES[4]]), False)) == []
    assert has(validate_day_plan(plan(TUESDAY, stories(STORY_TIMES[:3]), False)), "4-6")
    seven = stories(STORY_TIMES + [time(20, 30), time(20, 45)])
    assert has(validate_day_plan(plan(TUESDAY, seven, False)), "4-6")


def test_missing_evening_story():
    p = plan(MONDAY, stories(STORY_TIMES[:4] + [time(16, 30)]), True)
    assert has(validate_day_plan(p), "evening")


def test_overlay_too_long():
    p = valid_monday()
    p.items[0].overlay_text = "x" * 61
    assert has(validate_day_plan(p), "60")
    p.items[0].overlay_text = "x" * 60
    assert validate_day_plan(p) == []


def test_feed_presence_rules():
    assert has(validate_day_plan(plan(MONDAY, stories(), False)), "feed")
    assert has(validate_day_plan(plan(TUESDAY, stories(), True)), "feed")
    two = valid_monday()
    two.items.append(feed().model_copy(update={"id": "feed2"}))
    assert has(validate_day_plan(two), "feed")


def test_feed_caption_rules():
    p = valid_monday()
    p.items[-1].caption = "no tag"
    assert has(validate_day_plan(p), "#virtualcreator")
    p.items[-1].caption = "a" * 2200 + " #virtualcreator"
    assert has(validate_day_plan(p), "2200")
    p.items[-1].caption = None
    assert has(validate_day_plan(p), "#virtualcreator")


def test_story_outside_slot():
    p = valid_monday()
    p.items[3].la_time = time(14, 0)
    assert has(validate_day_plan(p), "slot")


def test_duplicate_ids():
    p = valid_monday()
    p.items[1].id = "story_1"
    assert has(validate_day_plan(p), "duplicate")


def test_story_with_caption_and_feed_with_overlay():
    p = valid_monday()
    p.items[0].caption = "oops"
    p.items[-1].overlay_text = "oops"
    msgs = validate_day_plan(p)
    assert has(msgs, "caption") and has(msgs, "overlay")


def test_models_parse_permissively():
    arc = WeeklyArc(week_start=MONDAY, title="t", beats=["a"] * 3)
    assert len(arc.beats) == 3
    r = QAResult(passed=True, same_person=True, beauty_mark="left_cheek", issues=[])
    assert r.passed
    with pytest.raises(ValueError):
        QAResult(passed=True, same_person=True, beauty_mark="chin", issues=[])
    with pytest.raises(ValueError):
        PlannedItem(id="x", kind="reel", la_time=time(8), scene=SCENE)


def test_offset_aware_la_time_is_made_naive():
    from datetime import timezone

    for raw in ("08:30:00-07:00", "08:30:00Z"):
        item = PlannedItem.model_validate(
            {"id": "story_1", "kind": "story", "la_time": raw, "scene": SCENE.model_dump(), "overlay_text": "x"}
        )
        assert item.la_time == time(8, 30) and item.la_time.tzinfo is None
    d = date(2026, 10, 26)
    st = stories()
    st[0] = PlannedItem.model_validate(
        {"id": "story_1", "kind": "story", "la_time": "08:30:00-07:00", "scene": SCENE.model_dump(), "overlay_text": "x"}
    )
    assert validate_day_plan(plan(d, st, with_feed=True)) == []


def test_item_ids_must_be_safe_filenames():
    d = date(2026, 10, 26)
    st = stories()
    st[0] = story(1, STORY_TIMES[0]).model_copy(update={"id": "../evil"})
    errors = validate_day_plan(plan(d, st, with_feed=True))
    assert any("invalid item ids" in e for e in errors)


def test_feed_must_show_keira():
    p = valid_monday()
    p.items[-1] = p.items[-1].model_copy(update={"scene": POV_SCENE})
    assert has(validate_day_plan(p), "feed must show Keira")


def test_needs_a_pov_story():
    p = plan(TUESDAY, [story(i + 1, t) for i, t in enumerate(STORY_TIMES)], False)
    assert has(validate_day_plan(p), "at least one POV story")


def test_needs_a_story_showing_keira():
    p = plan(TUESDAY, stories(), False)
    p.items = [i.model_copy(update={"scene": POV_SCENE}) if i.kind == "story" else i for i in p.items]
    assert has(validate_day_plan(p), "at least one story showing Keira")
