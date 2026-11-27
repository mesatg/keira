from datetime import date, time

import pytest

from keira.character import Scene
from keira.content import DayPlan, PlannedItem, QAResult, WeeklyArc, arc_errors, validate_day_plan

SCENE = Scene(
    setting="cafe", outfit="denim jacket", lighting="soft", framing="selfie", expression="smile"
)
STORY_TIMES = [time(8, 30), time(12, 30), time(20, 0)]


def story(i: int, t: time, overlay: str | None = "hi") -> PlannedItem:
    return PlannedItem(id=f"story_{i}", kind="story", la_time=t, scene=SCENE, overlay_text=overlay)


def feed(i: int = 1, caption: str | None = "nice day #virtualcreator") -> PlannedItem:
    return PlannedItem(
        id=f"post_{i}", kind="feed", la_time=time(12, 0), scene=SCENE,
        caption=caption if i == 1 else None,
    )


def plan(d: date, stories: list[PlannedItem], photos: int = 0) -> DayPlan:
    items = list(stories) + [feed(i) for i in range(1, photos + 1)]
    return DayPlan(date=d, arc_beat="beat", items=items, manual_tasks=[], life_log_entry="log")


POV_SCENE = SCENE.model_copy(update={"keira_visible": False})


def stories(times=STORY_TIMES) -> list[PlannedItem]:
    out = [story(i + 1, t) for i, t in enumerate(times)]
    out[1] = out[1].model_copy(update={"scene": POV_SCENE})
    return out


MONDAY = date(2026, 10, 26)
TUESDAY = date(2026, 10, 27)


def valid_monday() -> DayPlan:
    return plan(MONDAY, stories(), 3)


def has(msgs: list[str], word: str) -> bool:
    return any(word in m for m in msgs)


def test_valid_plan_has_no_violations():
    assert validate_day_plan(valid_monday(), post_day=True) == []
    assert validate_day_plan(plan(TUESDAY, stories(), 0), post_day=False) == []


def test_exactly_three_stories():
    assert validate_day_plan(plan(TUESDAY, stories()), post_day=False) == []
    two = stories([STORY_TIMES[0], STORY_TIMES[2]])
    assert has(validate_day_plan(plan(TUESDAY, two), post_day=False), "exactly 3")
    four = stories(STORY_TIMES + [time(20, 30)])
    assert has(validate_day_plan(plan(TUESDAY, four), post_day=False), "exactly 3")


def test_overlay_must_be_one_phrase_not_two_sentences():
    p = plan(TUESDAY, stories())
    p.items[0].overlay_text = "found it. thrift gods"
    assert has(validate_day_plan(p, post_day=False), "not two")
    for ok in ("thrift gods came through", "la sunsets hit different.", "wait what?", "3.5 miles done"):
        p.items[0].overlay_text = ok
        assert validate_day_plan(p, post_day=False) == [], ok


def test_midday_and_afternoon_are_optional_morning_and_evening_required():
    only_me = stories([time(8, 30), time(8, 45), time(20, 0)])
    assert validate_day_plan(plan(TUESDAY, only_me), post_day=False) == []
    no_evening = stories([time(8, 30), time(11, 30), time(16, 30)])
    assert has(validate_day_plan(plan(TUESDAY, no_evening), post_day=False), "evening")
    no_morning = stories([time(11, 30), time(16, 30), time(20, 0)])
    assert has(validate_day_plan(plan(TUESDAY, no_morning), post_day=False), "morning")


def test_overlay_too_long_and_optional():
    p = valid_monday()
    p.items[0].overlay_text = "x" * 33
    assert has(validate_day_plan(p, post_day=True), "32")
    p.items[0].overlay_text = "x" * 32
    assert validate_day_plan(p, post_day=True) == []
    p.items[0].overlay_text = None
    assert validate_day_plan(p, post_day=True) == []


def test_overlay_position_defaults_bottom_and_rejects_unknown():
    assert story(1, STORY_TIMES[0]).overlay_position == "bottom"
    with pytest.raises(ValueError):
        PlannedItem(id="story_1", kind="story", la_time=time(8), scene=SCENE, overlay_position="left")


def test_post_presence_rules():
    assert has(validate_day_plan(plan(MONDAY, stories()), post_day=True), "photo dump")
    assert has(validate_day_plan(plan(TUESDAY, stories(), 3), post_day=False), "not allowed")


def test_post_dump_is_three_to_seven_photos():
    for n in (3, 7):
        assert validate_day_plan(plan(MONDAY, stories(), n), post_day=True) == []
    for n in (2, 8):
        assert has(validate_day_plan(plan(MONDAY, stories(), n), post_day=True), "3-7")


def test_post_1_carries_caption_others_do_not():
    p = valid_monday()
    p.items[-3].caption = "no tag"
    assert has(validate_day_plan(p, post_day=True), "#virtualcreator")
    p.items[-3].caption = "a" * 300 + " #virtualcreator"
    assert has(validate_day_plan(p, post_day=True), "300")
    p.items[-3].caption = "a" * 284 + " #virtualcreator"
    assert validate_day_plan(p, post_day=True) == []
    p.items[-3].caption = None
    assert has(validate_day_plan(p, post_day=True), "#virtualcreator")
    p = valid_monday()
    p.items[-1].caption = "extra #virtualcreator"
    assert has(validate_day_plan(p, post_day=True), "post_3 must not have a caption")


def test_post_1_must_show_keira_others_may_be_pov():
    p = valid_monday()
    p.items[-2] = p.items[-2].model_copy(update={"scene": POV_SCENE})
    assert validate_day_plan(p, post_day=True) == []
    p.items[-3] = p.items[-3].model_copy(update={"scene": POV_SCENE})
    assert has(validate_day_plan(p, post_day=True), "post_1 feed must show Keira")


def test_post_dump_needs_post_1():
    p = valid_monday()
    p.items[-3].id = "post_4"
    assert has(validate_day_plan(p, post_day=True), "needs post_1")


def test_story_outside_slot():
    p = valid_monday()
    p.items[1].la_time = time(14, 0)
    assert has(validate_day_plan(p, post_day=True), "slot")


def test_duplicate_ids():
    p = valid_monday()
    p.items[1].id = "story_1"
    assert has(validate_day_plan(p, post_day=True), "duplicate")


def test_story_with_caption_and_feed_with_overlay():
    p = valid_monday()
    p.items[0].caption = "oops"
    p.items[-1].overlay_text = "oops"
    msgs = validate_day_plan(p, post_day=True)
    assert has(msgs, "caption") and has(msgs, "overlay")


def test_models_parse_permissively():
    arc = WeeklyArc(week_start=MONDAY, title="t", beats=["a"] * 3, post_day=2, reels_days=[0, 4])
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
    assert validate_day_plan(plan(d, st, 3), post_day=True) == []


def test_item_ids_must_be_safe_filenames():
    d = date(2026, 10, 26)
    st = stories()
    st[0] = story(1, STORY_TIMES[0]).model_copy(update={"id": "../evil"})
    errors = validate_day_plan(plan(d, st, 3), post_day=True)
    assert any("invalid item ids" in e for e in errors)


def test_needs_a_pov_story():
    p = plan(TUESDAY, [story(i + 1, t) for i, t in enumerate(STORY_TIMES)])
    assert has(validate_day_plan(p, post_day=False), "at least one POV story")


def test_needs_a_story_showing_keira():
    p = plan(TUESDAY, stories())
    p.items = [i.model_copy(update={"scene": POV_SCENE}) if i.kind == "story" else i for i in p.items]
    assert has(validate_day_plan(p, post_day=False), "at least one story showing Keira")


def arc(**kw) -> WeeklyArc:
    base = dict(week_start=MONDAY, title="t", beats=["a"] * 7, post_day=2, reels_days=[0, 4])
    return WeeklyArc(**{**base, **kw})


def test_arc_errors():
    assert arc_errors(arc()) == []
    assert has(arc_errors(arc(beats=["a"] * 3)), "7 beats")
    assert has(arc_errors(arc(post_day=7)), "post_day")
    assert has(arc_errors(arc(post_day=-1)), "post_day")
    assert has(arc_errors(arc(reels_days=[1])), "exactly 2")
    assert has(arc_errors(arc(reels_days=[1, 1])), "distinct")
    assert has(arc_errors(arc(reels_days=[1, 9])), "0 (Monday)")
    assert has(arc_errors(arc(reels_days=[2, 4])), "not include post_day")


def test_visible_story_overlay_must_be_bottom():
    from keira.content import DayPlan
    s = story(1, time(8, 30))
    s = s.model_copy(update={"overlay_position": "top"})
    plan = DayPlan(date=date(2026, 10, 27), arc_beat="b", items=[s], life_log_entry="x")
    assert any("must be bottom" in e for e in validate_day_plan(plan, post_day=False))


def test_solo_photo_of_keira_must_be_a_selfie():
    p = plan(TUESDAY, stories(), 0)
    third_person = SCENE.model_copy(update={"framing": "waist-up shot", "setting": "grocery store aisle"})
    p.items[0] = p.items[0].model_copy(update={"scene": third_person})
    assert has(validate_day_plan(p, post_day=False), "selfie")


def test_friend_taken_photo_is_fine_when_friends_are_there():
    p = plan(TUESDAY, stories(), 0)
    with_friends = SCENE.model_copy(update={"framing": "candid photo taken by her friend", "setting": "Korean BBQ"})
    p.items[0] = p.items[0].model_copy(update={"scene": with_friends})
    assert validate_day_plan(p, post_day=False) == []


def test_pov_needs_no_selfie():
    p = plan(TUESDAY, stories(), 0)
    p.items[1] = p.items[1].model_copy(update={"scene": POV_SCENE.model_copy(update={"framing": "her hand on a cart"})})
    assert validate_day_plan(p, post_day=False) == []


def test_taken_by_a_stranger_is_not_company():
    p = plan(TUESDAY, stories(), 0)
    solo = SCENE.model_copy(update={"framing": "candid shot taken by a passerby", "setting": "grocery store"})
    p.items[0] = p.items[0].model_copy(update={"scene": solo})
    assert has(validate_day_plan(p, post_day=False), "selfie")


def _with_capture(i, capture, **scene):
    return lambda p: p.items.__setitem__(
        i, p.items[i].model_copy(update={"scene": p.items[i].scene.model_copy(update={"capture": capture, **scene})})
    )


def test_at_most_one_imperfect_story_a_day():
    p = plan(TUESDAY, stories(), 0)
    _with_capture(0, "grainy_low_light")(p)
    _with_capture(2, "washed_out")(p)
    assert has(validate_day_plan(p, post_day=False), "at most one non-clean")


def test_motion_blur_needs_movement():
    p = plan(TUESDAY, stories(), 0)
    _with_capture(0, "motion_blur", setting="brunch table")(p)
    assert has(validate_day_plan(p, post_day=False), "nothing moves")
    p = plan(TUESDAY, stories(), 0)
    _with_capture(0, "shaky", expression="mid-laugh")(p)
    assert validate_day_plan(p, post_day=False) == []


def _dump(visible: str) -> DayPlan:
    """visible: 'K' shows Keira, 'P' does not, in post order."""
    feeds = [
        feed(i + 1).model_copy(update={"scene": SCENE if v == "K" else POV_SCENE})
        for i, v in enumerate(visible)
    ]
    return DayPlan(date=MONDAY, arc_beat="beat", items=stories() + feeds, manual_tasks=[], life_log_entry="log")


def test_post_dump_alternates_keira_and_no_keira():
    for ok in ("KPK", "KPKP", "KPKPKP", "KPKKK", "KPKPPP", "KKK"):
        assert validate_day_plan(_dump(ok), post_day=True) == [], ok
    for bad in ("KKPP", "KPPK", "KKPKP", "KPPKK"):
        assert has(validate_day_plan(_dump(bad), post_day=True), "alternate"), bad
