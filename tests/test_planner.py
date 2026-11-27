from datetime import date, time

import pytest
from fakes import FakeClaude

from keira.character import Scene, load_character
from keira.claude_gateway import ClaudeError
from keira.content import DayPlan, PlannedItem, WeeklyArc
from keira.planner import build_system_prompt, plan_day, plan_week

MON = date(2026, 10, 26)
TUE = date(2026, 10, 27)
ARC = WeeklyArc(week_start=MON, title="The thrift jacket hunt", beats=[f"beat {i}" for i in range(7)],
               post_day=0, reels_days=[1, 4])


def scene() -> Scene:
    return Scene(
        setting="sunny Koreatown street", outfit="denim jacket", lighting="soft morning light",
        framing="front-camera selfie", expression="half-smile",
    )


def story(i: int, t: time) -> PlannedItem:
    sc = scene()
    if i == 2:
        sc = sc.model_copy(update={"keira_visible": False})
    return PlannedItem(id=f"story_{i}", kind="story", la_time=t, scene=sc, overlay_text="hi")


def valid_plan(d: date, feed: bool) -> DayPlan:
    items = [
        story(1, time(8, 30)), story(2, time(12, 0)), story(3, time(20, 0)),
    ]
    if feed:
        for i in (1, 2, 3):
            items.append(PlannedItem(id=f"post_{i}", kind="feed", la_time=time(12, 0), scene=scene(),
                                     caption="hello #virtualcreator" if i == 1 else None))
    return DayPlan(date=d, arc_beat="beat 0", items=items, life_log_entry="wore the denim jacket")


def invalid_plan(d: date) -> DayPlan:
    p = valid_plan(d, True)
    p.items = p.items[:2]
    return p


LOG = [(date(2026, 10, 25), "NEWEST: found a green scarf"), (date(2026, 10, 24), "older entry")]


def user_text(call) -> str:
    c = call["content"]
    return c if isinstance(c, str) else " ".join(b.get("text", "") for b in c)


def test_plan_day_passes_context():
    claude = FakeClaude([valid_plan(MON, False)])
    out = plan_day(claude, load_character(), MON, ARC, LOG, "sunny, 18–27°C")
    assert out.date == MON
    call = claude.calls[0]
    assert call["kind"] == "plan_day" and call["effort"] == "high" and call["schema"] is DayPlan
    text = user_text(call)
    assert "Monday 2026-10-26" in text
    assert "post day" not in text and "reels day: no" in text  # MON is the arc's post_day: still no post
    assert "arc_beat: one short label" in text and ARC.title not in text  # no storyline any more
    assert "sunny, 18–27°C" in text
    assert "NEWEST: found a green scarf" in text
    assert "morning" in text and "evening" in text


def test_plan_day_non_feed_day_and_unknown_weather():
    claude = FakeClaude([valid_plan(TUE, False)])
    plan_day(claude, load_character(), TUE, ARC, [], None)
    text = user_text(claude.calls[0])
    assert "post day" not in text and "reels day: yes" in text
    assert "unknown" in text


def test_plan_day_retries_once_on_invalid():
    claude = FakeClaude([invalid_plan(MON), valid_plan(MON, False)])
    out = plan_day(claude, load_character(), MON, ARC, LOG, None)
    assert out.date == MON
    assert len(claude.calls) == 2
    second = user_text(claude.calls[1])
    assert "need exactly 3 stories, got 2" in second
    assert invalid_plan(MON).model_dump_json() in second
    assert "NEWEST: found a green scarf" in second and "Monday 2026-10-26" in second
    assert claude.calls[0]["system"] == claude.calls[1]["system"]


def test_plan_day_rejects_post_items_even_on_the_arcs_post_day():
    claude = FakeClaude([valid_plan(MON, True), valid_plan(MON, True)])
    with pytest.raises(ClaudeError, match="post items not allowed"):
        plan_day(claude, load_character(), MON, ARC, LOG, None)
    assert "post items not allowed" in user_text(claude.calls[1])


def test_system_prompt_asks_for_stories_only():
    s = build_system_prompt(load_character())
    assert 'Plans contain stories only: never add items with kind "feed"' in s
    assert "photo dump of 3 to 7 items" not in s and "post day: yes" not in s


def test_plan_day_gives_up_after_second_invalid():
    claude = FakeClaude([invalid_plan(MON), invalid_plan(MON)])
    with pytest.raises(ClaudeError, match="invalid plan"):
        plan_day(claude, load_character(), MON, ARC, LOG, None)
    assert len(claude.calls) == 2


def test_plan_week():
    claude = FakeClaude([ARC])
    out = plan_week(claude, load_character(), MON, LOG)
    assert out == ARC
    call = claude.calls[0]
    assert call["kind"] == "plan_week" and call["effort"] == "high" and call["schema"] is WeeklyArc
    assert "2026-10-26" in user_text(call) and "NEWEST" in user_text(call)


def test_system_prompt_is_stable():
    c = load_character()
    a, b = build_system_prompt(c), build_system_prompt(c)
    assert a == b
    assert "2026" not in a
    for needle in ("#virtualcreator", "no politics", "Reels idea:", "32 characters", "300 characters", "overlay_position", "post_1", "front-camera selfie at arm's length"):
        assert needle in a


def test_system_prompt_drops_old_rules():
    s = build_system_prompt(load_character())
    for gone in ("60 characters", "2200", "Monday, Wednesday and Friday", "4 to 6", "single image", "every slot"):
        assert gone not in s


def test_system_prompt_asks_for_imperfect_phone_photos():
    s = build_system_prompt(load_character())
    for capture in ("soft_focus", "motion_blur", "shaky", "grainy_low_light", "washed_out"):
        assert capture in s


def test_plan_week_asks_for_schedule_and_retries_on_bad_days():
    bad = ARC.model_copy(update={"post_day": 1, "reels_days": [1, 4]})
    claude = FakeClaude([bad, ARC])
    assert plan_week(claude, load_character(), MON, LOG) == ARC
    assert "post_day" in user_text(claude.calls[0]) and "reels_days" in user_text(claude.calls[0])
    assert "reels_days must not include post_day" in user_text(claude.calls[1])


def test_plan_week_gives_up_on_bad_days():
    bad = ARC.model_copy(update={"reels_days": [3, 3]})
    with pytest.raises(ClaudeError, match="invalid arc"):
        plan_week(FakeClaude([bad, bad]), load_character(), MON, LOG)


def test_plan_week_retries_on_short_arc():
    short = ARC.model_copy(update={"beats": ["only", "three", "beats"]})
    claude = FakeClaude([short, ARC])
    assert plan_week(claude, load_character(), MON, LOG) == ARC
    assert len(claude.calls) == 2
    assert short.model_dump_json() in user_text(claude.calls[1])


def test_plan_week_gives_up_on_short_arc():
    short = ARC.model_copy(update={"beats": ["a"]})
    claude = FakeClaude([short, short])
    with pytest.raises(ClaudeError, match="invalid arc"):
        plan_week(claude, load_character(), MON, LOG)


def test_plan_day_missing_beat_raises():
    short = ARC.model_copy(update={"beats": ["a", "b"]})
    claude = FakeClaude([])
    with pytest.raises(ClaudeError, match="invalid arc"):
        plan_day(claude, load_character(), date(2026, 10, 28), short, LOG, None)
    assert claude.calls == []


def test_system_prompt_has_style_pov_and_narrative_rules():
    c = load_character()
    s = build_system_prompt(c)
    assert "STYLE" in s
    assert c.persona["style"] in s
    for needle in ("keira_visible=false", "POV", "never stiff or catalog-like", "No daily storyline",
                   "mirror pose", "exactly 3 per day", "post_1 always has keira_visible=true", "full body rarely"):
        assert needle in s
    assert "step-by-step" not in s and "cliffhanger or" not in s
    assert "2026" not in s


def test_plan_week_passes_creator_note():
    claude = FakeClaude([ARC])
    plan_week(claude, load_character(), MON, LOG, note="gothic halloween costume")
    assert "Direction from the creator (follow it): gothic halloween costume" in claude.calls[0]["content"]


def test_system_prompt_varies_expression_and_keeps_wardrobe():
    a = build_system_prompt(load_character())
    assert "not always smiling" in a and "bored" in a
    assert "Her everyday wardrobe never changes with a theme" in a


def test_fixed_traits_have_no_expression():
    assert not any("smile" in t for t in load_character().fixed_traits)


def test_system_prompt_body_language():
    a = build_system_prompt(load_character())
    assert "hands never just hang at her sides" in a
    assert "Energy matches the moment" in a
    assert "no specific hand gestures" not in a


def test_system_prompt_text_matches_picture():
    assert "the photo must show what the overlay talks about" in build_system_prompt(load_character())


def test_system_prompt_allows_normal_revealing_outfits():
    a = build_system_prompt(load_character())
    assert "gym wear and sports bras are fine" in a and "never nudity" in a


def test_system_prompt_special_days_and_vibe():
    a = build_system_prompt(load_character())
    assert "Special days are big moments" in a and "at most 2 days a week" in a and "Makeup:" in a


def test_system_prompt_full_life_menu():
    a = build_system_prompt(load_character())
    assert "A full life, not a loop" in a and "iced matcha" in a and "Coffee appears at most once a day" in a
    assert "afterglow" in a


def test_plan_day_passes_creator_note():
    claude = FakeClaude([valid_plan(MON, False)])
    plan_day(claude, load_character(), MON, ARC, LOG, "sunny", note="day after halloween")
    assert "Direction from the creator (follow it): day after halloween" in claude.calls[0]["content"]


def test_system_prompt_keeps_hands_simple():
    assert "Hands are where renders break" in build_system_prompt(load_character())


def test_system_prompt_food_gestures_and_selfie_wording():
    p = build_system_prompt(load_character())
    assert '"OK" or peace sign' in p and "holding the plate up next to her face" in p
    assert 'starts with the word "selfie"' in p


def test_system_prompt_keeps_most_photos_sharp():
    s = build_system_prompt(load_character())
    assert "most photos are sharp" in s and "At most one non-clean story a day" in s


def test_system_prompt_names_her_school_friends():
    c = load_character()
    s = build_system_prompt(c)
    assert "Chloe" in c.persona["friends"] and "Mina" in c.persona["friends"]
    assert c.persona["friends"] in s
    assert "same look every time" in s


def test_system_prompt_has_post_order_rule():
    s = build_system_prompt(load_character())
    assert "alternate with photos without her" in s
    assert "most eye-catching (post_1) to the most ordinary" in s


def test_system_prompt_dresses_for_weather_cooks_rarely_poses_confidently():
    s = build_system_prompt(load_character())
    assert "Dress for today's LA weather" in s
    assert "only when it is genuinely cold" in s
    assert "Never a sweater on a warm day" in s
    assert "cooks at home at most once a week" in s
    assert "cooking a Korean dish at home" not in s
    assert "Natural but confident" in s
    assert "Candid, unposed moments only" not in s
    assert "kimchi jar thread is over" in s


def test_character_style_is_weather_driven_not_sweaters():
    c = load_character()
    assert "dressed for the actual LA weather" in c.persona["style"]
    assert not c.persona["style"].startswith("Cozy")
    assert "not posed" not in c.style_suffix


def test_public_places_have_people_in_the_background():
    from keira.reels.catalog import Catalog
    from keira.reels.planner import _system

    for prompt in (build_system_prompt(load_character()), _system("persona", Catalog())):
        assert "Public places look lived in" in prompt and "other people in the background" in prompt
