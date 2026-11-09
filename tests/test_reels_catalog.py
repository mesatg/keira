import pytest

from keira.character import Scene
from keira.reels.catalog import Catalog, PlanInvalid, ToolRefused, validate_plan
from keira.reels.models import Edit, Overlay, PlannedScene, ReelPlan, Sound, Step, ToolEntry


def tool(name="x", unit="per_call", usd=1.0, verified="2026-11-08"):
    return ToolEntry(name=name, endpoint=f"fal-ai/{name}", provider="fal", unit=unit, usd=usd, verified_on=verified)


def kf():
    return Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e")


def scene(sid="a", dur=5.0, steps=None, line=None, keyframes=1):
    return PlannedScene(
        id=sid,
        goal="g",
        duration_s=dur,
        keyframes=[kf() for _ in range(keyframes)],
        steps=steps if steps is not None else [Step(tool="plain", inputs={"p": "$keyframe:0"})],
        line=line,
    )


def plan(scenes, overlays=None, edits=None):
    return ReelPlan(
        concept="c",
        trend_mechanic="t",
        sound=Sound(mode="none"),
        scenes=scenes,
        overlays=overlays or [],
        edits=edits or [],
    )


def check(p, ref=False, guide=False):
    validate_plan(p, Catalog([tool("plain")]), has_reference=ref, has_sound_guide=guide)


def test_unverified_tool_is_refused():
    with pytest.raises(ToolRefused):
        Catalog([tool(verified="")]).get("x")


def test_unknown_tool_is_refused():
    with pytest.raises(ToolRefused):
        Catalog().get("nope")


def test_extra_verified_tool_is_callable_without_code():
    assert Catalog([tool()]).get("x").endpoint == "fal-ai/x"


def test_base_flux_keyframe_is_per_call():
    assert Catalog().get("flux_keyframe").unit == "per_call"


def test_cost_by_unit():
    c = Catalog([tool("ps", "per_second", 0.07), tool("pk", "per_1k_chars", 0.3), tool("pc", usd=0.5)])
    assert c.cost("ps", seconds=5) == pytest.approx(0.35)
    assert c.cost("pk", chars=500) == pytest.approx(0.15)
    assert c.cost("pc") == pytest.approx(0.5)


def test_prompt_text_lists_verified_only():
    text = Catalog([tool(), tool("hidden", verified="")]).prompt_text()
    assert "flux_keyframe" in text and "- x " in text and "hidden" not in text


def test_valid_default_plan_passes():
    check(plan([scene("a"), scene("b")]))


def test_plan_over_60_seconds_rejected():
    with pytest.raises(PlanInvalid, match="60"):
        check(plan([scene("a", 40), scene("b", 25)]))


def test_longer_than_default_plan_is_allowed():
    check(plan([scene(str(i), 5.0) for i in range(6)]))


def test_reference_placeholder_needs_reference():
    p = plan([scene(steps=[Step(tool="plain", inputs={"v": "$reference"})])])
    with pytest.raises(PlanInvalid, match="reference"):
        check(p)
    check(p, ref=True)


def test_sound_guide_placeholder_needs_sound_guide():
    p = plan([scene(steps=[Step(tool="plain", inputs={"v": "$sound_guide"})])])
    with pytest.raises(PlanInvalid, match="sound"):
        check(p)
    check(p, guide=True)


def test_voice_needs_line():
    p = plan([scene(steps=[Step(tool="plain", inputs={"v": "$voice"})])])
    with pytest.raises(PlanInvalid, match="voice"):
        check(p)
    check(plan([scene(line="hi", steps=[Step(tool="plain", inputs={"v": "$voice"})])]))


def test_prev_on_first_step_rejected_but_ok_later():
    with pytest.raises(PlanInvalid, match="prev"):
        check(plan([scene(steps=[Step(tool="plain", inputs={"v": "$prev"})])]))
    check(plan([scene(steps=[Step(tool="plain", inputs={"p": "$keyframe:0"}), Step(tool="plain", inputs={"v": "$prev"})])]))


def test_unknown_tool_in_plan_rejected():
    with pytest.raises(PlanInvalid):
        check(plan([scene(steps=[Step(tool="nope")])]))


def test_duplicate_scene_ids_rejected():
    with pytest.raises(PlanInvalid, match="duplicate"):
        check(plan([scene("a"), scene("a")]))


def test_overlay_pointing_to_unknown_scene_rejected():
    with pytest.raises(PlanInvalid, match="unknown scene"):
        check(plan([scene("a")], [Overlay(text="t", scene="zz", start_s=0, end_s=1)]))


def test_keyframe_placeholder_out_of_range_rejected():
    with pytest.raises(PlanInvalid, match="keyframe"):
        check(plan([scene(steps=[Step(tool="plain", inputs={"p": "$keyframe:1"})])]))


def test_plan_with_no_scenes_rejected():
    with pytest.raises(PlanInvalid, match="no scenes"):
        check(plan([]))


def test_scene_with_neither_steps_nor_keyframes_rejected():
    with pytest.raises(PlanInvalid, match="no steps and no keyframes"):
        check(plan([scene(steps=[], keyframes=0)]))


def test_stills_only_scene_is_valid():
    check(plan([scene(steps=[], keyframes=1)]))
    check(plan([scene("a", steps=[], keyframes=2), scene("b")]))


def test_scene_with_steps_but_no_keyframes_is_valid():
    check(plan([scene(steps=[Step(tool="plain", inputs={"v": "$reference"})], keyframes=0)]), ref=True)


@pytest.mark.parametrize("dur", [0, -1.0, float("nan")])
def test_scene_without_a_positive_duration_rejected(dur):
    with pytest.raises(PlanInvalid, match="duration"):
        check(plan([scene(dur=dur)]))


def test_scene_with_more_than_two_keyframes_rejected():
    with pytest.raises(PlanInvalid, match="keyframes"):
        check(plan([scene(keyframes=3)]))
    check(plan([scene(keyframes=2)]))


def test_step_with_no_inputs_rejected():
    with pytest.raises(PlanInvalid, match="no inputs"):
        check(plan([scene(steps=[Step(tool="plain")])]))


@pytest.mark.parametrize("start,end", [(2.0, 2.0), (3.0, 1.0)])
def test_edit_with_an_empty_span_rejected(start, end):
    p = plan([scene("a")])
    p.edits = [Edit(op="trim", scenes=["a"], start_s=start, end_s=end)]
    with pytest.raises(PlanInvalid, match="end_s"):
        check(p)


def test_edit_without_both_times_is_allowed():
    p = plan([scene("a")])
    p.edits = [Edit(op="trim", scenes=["a"], start_s=2.0), Edit(op="reverse", scenes=["a"])]
    check(p)


@pytest.mark.parametrize("start,end", [(2.0, 2.0), (3.0, 1.0)])
def test_overlay_with_an_empty_span_rejected(start, end):
    with pytest.raises(PlanInvalid, match="end_s"):
        check(plan([scene("a")], [Overlay(text="t", scene="a", start_s=start, end_s=end)]))


def test_placeholders_are_checked_in_list_shaped_inputs():
    step = Step(tool="plain", inputs=[{"name": "v", "value": "$reference"}])
    with pytest.raises(PlanInvalid, match="reference"):
        check(plan([scene(steps=[step])]))


ABC = ["a", "b", "c"]


@pytest.mark.parametrize(
    "edits,match",
    [
        ([Edit(op="crossfade", scenes=["a", "c"])], "adjacent"),
        ([Edit(op="split", scenes=["a"])], "split"),
        ([Edit(op="crossfade", scenes=["a"])], "crossfade"),
        ([Edit(op="photo_sequence", scenes=["a"])], "photo_sequence"),
        ([Edit(op="split", scenes=["a", "b"]), Edit(op="photo_sequence", scenes=["b", "c"])], "scene b"),
        ([Edit(op="trim", scenes=["a"], end_s=1.0), Edit(op="trim", scenes=["a"], end_s=2.0)], "trim"),
        ([Edit(op="trim", scenes=["a"], start_s=1.0, end_s=5.5)], "trim"),
        ([Edit(op="speed", scenes=["a"])], "speed"),
        ([Edit(op="speed", scenes=["a"], factor=0)], "speed"),
        ([Edit(op="speed", scenes=["a"], factor=0.24)], "speed"),
        ([Edit(op="speed", scenes=["a"], factor=4.1)], "speed"),
        ([Edit(op="speed", scenes=["a"], factor=float("nan"))], "speed"),
        ([Edit(op="speed", scenes=["a"], factor=float("inf"))], "speed"),
        ([Edit(op="freeze", scenes=["a"], start_s=5.0)], "freeze"),
    ],
)
def test_structural_edit_errors_are_rejected_at_plan_time(edits, match):
    with pytest.raises(PlanInvalid, match=match):
        check(plan([scene(s) for s in ABC], edits=edits))


def test_post_edit_length_over_the_limit_is_rejected_at_plan_time():
    scenes = [scene(f"s{i}") for i in range(11)]  # 55 s as planned, 70 s once s0 is slowed
    with pytest.raises(PlanInvalid, match="60"):
        check(plan(scenes, edits=[Edit(op="speed", scenes=["s0"], factor=0.25)]))


def test_post_edit_length_counts_crossfade_overlap():
    scenes = [scene(f"s{i}") for i in range(12)]  # 60.26 s slowed, 59.76 s after the crossfade
    edits = [Edit(op="speed", scenes=["s0"], factor=0.95), Edit(op="crossfade", scenes=["s0", "s1"])]
    check(plan(scenes, edits=edits))


@pytest.mark.parametrize(
    "edits",
    [
        [Edit(op="speed", scenes=["a"], factor=0.25)],
        [Edit(op="speed", scenes=["a"], factor=4)],
        [Edit(op="trim", scenes=["a"], start_s=1.0, end_s=5.0)],
        [Edit(op="crossfade", scenes=["a", "b", "c"])],
        [Edit(op="split", scenes=["a", "b"]), Edit(op="crossfade", scenes=["b", "c"])],
        [Edit(op="photo_sequence", scenes=["a", "b"]), Edit(op="cut", scenes=["b", "c"])],
        [Edit(op="freeze", scenes=["a"], start_s=1.0, end_s=2.0)],
    ],
)
def test_sound_structures_pass_plan_validation(edits):
    check(plan([scene(s) for s in ABC], edits=edits))


@pytest.mark.parametrize("sid", ["../up", "a/b", "a\\b", "a:b", "a b", "", "x" * 41, "s1\n"])
def test_scene_ids_that_are_unsafe_in_file_paths_are_rejected(sid):
    with pytest.raises(PlanInvalid, match="scene id"):
        check(plan([scene(sid=sid)]))


@pytest.mark.parametrize("sid", ["s1", "Hook_2", "a-b", "x" * 40])
def test_plain_scene_ids_are_accepted(sid):
    check(plan([scene(sid=sid)]))


# What a tool needs before it can be trusted with money


@pytest.mark.parametrize("update", [{"endpoint": ""}, {"usd": 0.0}, {"usd": -1.0}, {"usd": float("nan")}])
def test_get_refuses_a_verified_tool_without_endpoint_or_price(update):
    with pytest.raises(ToolRefused):
        Catalog([tool().model_copy(update=update)]).get("x")


@pytest.mark.parametrize("name", ["flux_keyframe", "kling_i2v", "elevenlabs_tts"])
def test_extra_tool_cannot_reuse_a_base_name(name):
    with pytest.raises(ToolRefused, match=name):
        Catalog([tool(name)])


def test_prompt_text_leaves_out_a_tool_that_cannot_run():
    assert "- x " not in Catalog([tool().model_copy(update={"endpoint": ""})]).prompt_text()


def _strict():
    return tool("t", "per_second", 0.07).model_copy(
        update={"required_inputs": ["image", "duration"], "allowed_durations": ["5", "10"]}
    )


def _plan_with(inputs):
    return plan([scene(steps=[Step(tool="t", inputs=inputs)])])


def test_step_missing_a_required_input_is_invalid():
    with pytest.raises(PlanInvalid, match="image"):
        validate_plan(_plan_with({"duration": "5"}), Catalog([_strict()]), has_reference=False, has_sound_guide=False)


@pytest.mark.parametrize("duration", ["7", 5, "5.0"])
def test_step_with_a_duration_the_tool_does_not_offer_is_invalid(duration):
    with pytest.raises(PlanInvalid, match="duration"):
        validate_plan(
            _plan_with({"image": "x", "duration": duration}), Catalog([_strict()]),
            has_reference=False, has_sound_guide=False,
        )


def test_step_with_required_inputs_and_an_allowed_duration_is_valid():
    validate_plan(
        _plan_with({"image": "x", "duration": "10"}), Catalog([_strict()]), has_reference=False, has_sound_guide=False
    )


def test_kling_fixes_audio_off_and_requires_a_real_duration():
    kling = Catalog().get("kling_i2v")
    assert kling.fixed_inputs == {"generate_audio": False} and kling.allowed_durations == ["5", "10"]
    assert set(kling.required_inputs) == {"prompt", "start_image_url", "duration"}


def test_paid_fal_tools_declare_their_required_inputs_and_motion_limits():
    catalog = Catalog()
    assert set(catalog.get("motion_transfer").required_inputs) == {"image_url", "video_url", "character_orientation"}
    assert catalog.get("motion_transfer").reference_limits == {
        "character_orientation=image": 10.0, "character_orientation=video": 30.0,
    }
    assert set(catalog.get("lipsync").required_inputs) == {"video_url", "audio_url"}


# Final review: clip length, and what may be a plan step


def _clipped(dur, *durations):
    steps = [Step(tool="plain", inputs={"p": "$keyframe:0", **d}) for d in durations]
    return plan([scene(dur=dur, steps=steps)])


@pytest.mark.parametrize("value", ["5", 5, 5.0])
def test_scene_longer_than_its_last_clip_is_rejected(value):
    with pytest.raises(PlanInvalid, match="duration"):
        check(_clipped(5.5, {"duration": value}))


@pytest.mark.parametrize("dur", [5.0, 5.05, 3.0])
def test_scene_within_its_clip_is_valid(dur):
    check(_clipped(dur, {"duration": "5"}))


def test_only_the_last_step_sets_the_clip_length():
    check(_clipped(8.0, {"duration": "5"}, {}))
    with pytest.raises(PlanInvalid):
        check(_clipped(8.0, {"duration": "10"}, {"duration": "5"}))


@pytest.mark.parametrize("value", ["soon", True, "0", "-1"])
def test_a_duration_that_is_no_length_sets_no_limit(value):
    check(_clipped(8.0, {"duration": value}))


def test_keyframe_tool_cannot_be_a_plan_step():
    p = plan([scene(steps=[Step(tool="flux_keyframe", inputs={"p": "$keyframe:0"})])])
    with pytest.raises(PlanInvalid, match="flux_keyframe"):
        check(p)


def test_voice_tool_cannot_be_a_plan_step():
    p = plan([scene(steps=[Step(tool="elevenlabs_tts", inputs={"text": "hi"})])])
    with pytest.raises(PlanInvalid, match="elevenlabs_tts"):
        check(p)


def test_voice_is_in_the_catalog_by_default():
    assert Catalog().get("elevenlabs_tts").provider == "elevenlabs"
    assert "elevenlabs_tts" in Catalog().prompt_text()


def test_voice_not_ready_leaves_the_voice_tool_out():
    catalog = Catalog(voice_ready=False)
    assert "elevenlabs_tts" not in catalog.prompt_text()
    with pytest.raises(ToolRefused):
        catalog.get("elevenlabs_tts")


def test_a_line_is_invalid_when_the_voice_is_not_ready():
    catalog = Catalog([tool("plain")], voice_ready=False)
    silent = plan([scene(steps=[Step(tool="plain", inputs={"p": "$keyframe:0"})])])
    validate_plan(silent, catalog, has_reference=False, has_sound_guide=False)
    spoken = plan([scene(line="hi", steps=[Step(tool="plain", inputs={"p": "$keyframe:0"})])])
    with pytest.raises(PlanInvalid, match="elevenlabs_tts"):
        validate_plan(spoken, catalog, has_reference=False, has_sound_guide=False)
