import json

import anthropic
import pydantic
import pytest

from fakes import FakeClaude
from keira.character import Scene
from keira.claude_gateway import ClaudeError
from keira.config import PRICES_USD, REEL_QA_EST_USD
from keira.reels.catalog import Catalog, PlanInvalid
from keira.reels.models import PlannedScene, ReelPlan, ReelRequest, Sound, Step, ToolEntry
from keira.reels.planner import PlanOverBudget, estimate_plan, write_plan
from keira.trends.models import AudioNote, ProductionNote, TrendAnalysis, TrendIdea

KEYFRAME_USD = PRICES_USD["lora_render"]


pytestmark = pytest.mark.usefixtures("only_keyframe_in_base")


def tool(name, unit="per_second", usd=0.07, verified="2026-11-08", provider="fal"):
    return ToolEntry(
        name=name, endpoint=f"fal-ai/{name}", provider=provider, unit=unit, usd=usd, verified_on=verified,
        input_note=f"{name} note.",
    )


def catalog(video_usd=0.07, voice_usd=0.30):
    return Catalog([
        tool("kling_i2v", usd=video_usd),
        tool("elevenlabs_tts", unit="per_1k_chars", usd=voice_usd, provider="elevenlabs"),
    ])


def kf():
    return Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e")


def scene(sid="a", dur=5.0, inputs=None, line=None, keyframes=1, tool_name="kling_i2v"):
    return PlannedScene(
        id=sid,
        goal="g",
        duration_s=dur,
        keyframes=[kf() for _ in range(keyframes)],
        steps=[Step(tool=tool_name, inputs={"image_url": "$keyframe:0", **(inputs or {})})],
        line=line,
    )


def plan(*scenes):
    return ReelPlan(
        concept="c", trend_mechanic="t", sound=Sound(mode="none"), scenes=list(scenes) or [scene()]
    )


def invalid_plan():
    return plan(scene(tool_name="no_such_tool"))


def expensive_plan():
    # Over budget once video costs 1 $/s (see catalog(video_usd=1.0)).
    return plan(*[scene(sid=f"s{i}", dur=7.0, keyframes=2) for i in range(8)])


def analysis():
    return TrendAnalysis(
        summary="girl flips a jacket",
        hook="jacket hits the lens",
        structure="2 cuts, 8 seconds",
        why_it_works="the match cut lands on the beat",
        kei_version="Keira in the vintage shop",
        audio=AudioNote(name="fast flip sound", kind="music", language_bound=False),
        production=ProductionNote(difficulty="easy", technique="i2v", est_trial_usd=1.0),
        kei_fit="high",
    )


def idea(with_analysis=True):
    return TrendIdea(
        id="idea-1",
        title="Jacket flip",
        kind="format",
        signals=[],
        countries=["US"],
        regions=["na"],
        platforms=["tiktok"],
        score=1.0,
        score_parts={},
        lifecycle="rising",
        analysis=analysis() if with_analysis else None,
    )


def run(fake, request=None, *, the_idea=None, frames=None, cat=None, weather="Sunny, 24 C"):
    return write_plan(
        request or ReelRequest(brief="a free brief about thrift finds"),
        idea=the_idea,
        frames=frames or [],
        catalog=cat or catalog(),
        claude=fake,
        reel_id="reel-1",
        weather_text=weather,
    )


def text_of(call):
    return "\n".join(b["text"] for b in call["content"] if b["type"] == "text")


def images_of(call):
    return [b for b in call["content"] if b["type"] == "image"]


def call_system(fake):
    run(fake)
    return fake.calls[0]["system"]


@pytest.fixture
def fake():
    return FakeClaude([plan()])


def test_system_prompt_has_open_format_and_fixed_rules(fake):
    s = call_system(fake)
    for needle in ["what makes this trend work", "any technique", "never ask a video model to write text", "dressed for"]:
        assert needle in s
    for banned in ["dance video type", "outfit video type"]:
        assert banned not in s


def test_system_prompt_carries_the_remaining_rules(fake):
    s = call_system(fake)
    for needle in [
        "6-20 seconds",
        "2-5 scenes",
        "60 seconds",
        "9:16",
        "closest honest version",
        "owns the frame",
        "logos",
        "never embedded",
        "$reference",
        "$sound_guide",
        "$keyframe:<i>",
        "$prev",
        "$voice",
        "start_s",
        "align_note",
        "photo_sequence",
    ]:
        assert needle in s, needle


def test_system_prompt_allows_stills_only_scenes_at_no_video_cost(fake):
    s = call_system(fake)
    assert "stills only" in s
    assert "no video cost" in s
    assert "runs its keyframe through a tool" not in s
    assert "at least one step" not in s


def test_system_prompt_states_the_budget_limit(fake):
    assert "$3.5" in call_system(fake)


def test_persona_is_in_prompt(fake):
    assert "Keira" in call_system(fake) and "Korean" in fake.calls[0]["system"]


def test_catalog_is_in_prompt():
    fake = FakeClaude([plan()])
    run(fake, cat=Catalog([tool("kling_i2v"), tool("brand_new_model"), tool("hidden_model", verified="")]))
    s = fake.calls[0]["system"]
    assert "brand_new_model note." in s
    assert "kling_i2v" in s
    assert "hidden_model" not in s


def test_brief_only_works_without_idea(fake):
    result = run(fake, ReelRequest(brief="a free brief about thrift finds"))
    assert isinstance(result, ReelPlan)
    call = fake.calls[0]
    assert "a free brief about thrift finds" in text_of(call)
    assert call["schema"] is ReelPlan
    assert call["effort"] == "high"


def test_idea_analysis_reaches_the_prompt(fake):
    run(fake, ReelRequest(idea_id="idea-1"), the_idea=idea())
    text = text_of(fake.calls[0])
    for needle in ["Jacket flip", "jacket hits the lens", "2 cuts, 8 seconds", "the match cut lands on the beat",
                   "Keira in the vintage shop", "fast flip sound"]:
        assert needle in text


def test_weather_and_note_reach_the_prompt(fake):
    run(fake, ReelRequest(brief="b", note="make it funnier"), weather="Rain, 12 C")
    text = text_of(fake.calls[0])
    assert "Rain, 12 C" in text
    assert "make it funnier" in text


def test_missing_weather_is_reported_as_unknown(fake):
    run(fake, weather=None)
    assert "LA weather: unknown" in text_of(fake.calls[0])


def test_frames_are_sent_as_images_in_order(tmp_path, fake):
    first = tmp_path / "çerçeve1.jpg"
    second = tmp_path / "çerçeve2.jpg"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    run(fake, ReelRequest(idea_id="idea-1"), the_idea=idea(), frames=[first, tmp_path / "missing.jpg", second])
    images = images_of(fake.calls[0])
    assert [i["source"]["data"] for i in images] == ["b25l", "dHdv"]
    assert images[0]["source"]["media_type"] == "image/jpeg"


def test_frames_are_capped(tmp_path, fake):
    frames = []
    for i in range(20):
        frames.append(tmp_path / f"{i}.jpg")
        frames[-1].write_bytes(b"x")
    run(fake, ReelRequest(idea_id="idea-1"), the_idea=idea(), frames=frames)
    assert len(images_of(fake.calls[0])) == 15


def test_idea_without_analysis_and_no_brief_fails_before_paying():
    fake = FakeClaude([plan()])
    with pytest.raises(ValueError):
        run(fake, ReelRequest(idea_id="idea-1"), the_idea=idea(with_analysis=False))
    assert fake.calls == []


@pytest.mark.parametrize("brief", [None, "", "   "])
def test_no_idea_and_no_usable_brief_fails_before_paying(brief):
    fake = FakeClaude([plan()])
    with pytest.raises(ValueError):
        run(fake, ReelRequest(brief=brief))
    assert fake.calls == []


def test_idea_without_analysis_but_with_a_brief_works(fake):
    run(fake, ReelRequest(idea_id="idea-1", brief="my own take"), the_idea=idea(with_analysis=False))
    assert "my own take" in text_of(fake.calls[0])


def test_expensive_plan_gets_one_shorter_retry_then_stops():
    fake = FakeClaude([expensive_plan(), expensive_plan(), plan()])
    with pytest.raises(PlanOverBudget):
        run(fake, cat=catalog(video_usd=1.0))
    assert len(fake.calls) == 2
    retry = text_of(fake.calls[1])
    assert "shorter" in retry
    estimate = estimate_plan(expensive_plan(), catalog(video_usd=1.0))
    assert f"${estimate:.2f}" in retry
    assert "shorter" not in text_of(fake.calls[0])


def test_expensive_plan_then_cheap_plan_is_returned():
    cheap = plan(scene(dur=1.0))
    fake = FakeClaude([expensive_plan(), cheap])
    assert run(fake, cat=catalog(video_usd=1.0)) is cheap
    assert len(fake.calls) == 2


def test_invalid_plan_gets_one_retry_with_the_reason():
    fake = FakeClaude([invalid_plan(), invalid_plan(), plan()])
    with pytest.raises(PlanInvalid):
        run(fake)
    assert len(fake.calls) == 2
    assert "unknown tool: no_such_tool" in text_of(fake.calls[1])


def test_invalid_plan_then_good_plan_is_returned():
    good = plan()
    fake = FakeClaude([invalid_plan(), good])
    assert run(fake) is good


def test_retries_are_counted_separately_and_notes_accumulate():
    good = plan(scene(dur=1.0))
    fake = FakeClaude([expensive_plan(), invalid_plan(), good])
    assert run(fake, cat=catalog(video_usd=1.0)) is good
    assert len(fake.calls) == 3
    last = text_of(fake.calls[2])
    assert "shorter" in last
    assert "unknown tool: no_such_tool" in last


def test_retry_keeps_frames(tmp_path):
    frame = tmp_path / "f.jpg"
    frame.write_bytes(b"x")
    fake = FakeClaude([invalid_plan(), plan()])
    run(fake, ReelRequest(idea_id="idea-1"), the_idea=idea(), frames=[frame])
    assert len(images_of(fake.calls[1])) == 1


def test_line_without_a_verified_voice_tool_is_an_invalid_plan():
    voiced = plan(scene(line="hi"))
    silent = plan()
    fake = FakeClaude([voiced, silent])
    assert run(fake, cat=Catalog([tool("kling_i2v")])) is silent
    assert "elevenlabs_tts" in text_of(fake.calls[1])


def test_claude_errors_propagate():
    fake = FakeClaude([ClaudeError("refusal: x")])
    with pytest.raises(ClaudeError):
        run(fake)


def test_ledger_tag(fake):
    run(fake)
    assert fake.calls[0]["kind"] == "reels_plan"
    assert fake.calls[0]["extra"] == {"reel_id": "reel-1"}


def reference_plan():
    return plan(scene(inputs={"video_url": "$reference"}))


def guide_plan():
    return plan(scene(inputs={"audio_url": "$sound_guide"}))


def test_reference_placeholder_needs_a_reference_on_the_request():
    good = reference_plan()
    fake = FakeClaude([good])
    assert run(fake, ReelRequest(brief="b", reference_video="ref.mp4")) is good
    assert "$reference is available" in text_of(fake.calls[0])

    fake = FakeClaude([reference_plan(), reference_plan()])
    with pytest.raises(PlanInvalid):
        run(fake, ReelRequest(brief="b"))
    assert "no reference video" in text_of(fake.calls[0]).lower()


def test_sound_guide_placeholder_needs_a_guide_on_the_request():
    good = guide_plan()
    fake = FakeClaude([good])
    assert run(fake, ReelRequest(brief="b", sound_guide="s.mp3")) is good
    assert "$sound_guide is available" in text_of(fake.calls[0])

    fake = FakeClaude([guide_plan(), guide_plan()])
    with pytest.raises(PlanInvalid):
        run(fake, ReelRequest(brief="b"))
    assert "no sound guide" in text_of(fake.calls[0]).lower()


def qa(keyframes, scenes):
    return (keyframes + scenes + 2) * REEL_QA_EST_USD


def test_estimate_uses_scene_duration_without_a_duration_input():
    assert estimate_plan(plan(scene(dur=5.0)), catalog()) == pytest.approx(
        KEYFRAME_USD + 0.35 + qa(1, 1)
    )


@pytest.mark.parametrize("duration", [10, 10.0, "10"])
def test_estimate_uses_a_numeric_duration_input(duration):
    assert estimate_plan(plan(scene(dur=5.0, inputs={"duration": duration})), catalog()) == pytest.approx(
        KEYFRAME_USD + 0.70 + qa(1, 1)
    )


@pytest.mark.parametrize("duration", ["$prev", "nan", "inf", 0, -3, True])
def test_estimate_falls_back_to_the_scene_on_an_unusable_duration(duration):
    assert estimate_plan(plan(scene(dur=5.0, inputs={"duration": duration})), catalog()) == pytest.approx(
        KEYFRAME_USD + 0.35 + qa(1, 1)
    )


def test_estimate_counts_voice_keyframes_and_checks_for_every_scene():
    p = plan(
        scene("a", dur=5.0, line="x" * 500, keyframes=2),
        scene("b", dur=2.0, keyframes=1),
    )
    expected = 3 * KEYFRAME_USD + 0.07 * 7.0 + 0.30 * 0.5 + qa(3, 2)
    assert estimate_plan(p, catalog()) == pytest.approx(expected)


def test_estimate_adds_nothing_for_a_stills_only_scene():
    still = PlannedScene(id="a", goal="g", duration_s=3.0, keyframes=[kf()], steps=[])
    assert estimate_plan(plan(still), catalog()) == pytest.approx(KEYFRAME_USD + qa(1, 1))


def test_stills_only_plan_passes_write_plan():
    still = plan(PlannedScene(id="a", goal="g", duration_s=3.0, keyframes=[kf()], steps=[]))
    fake = FakeClaude([still])
    assert run(fake) is still
    assert len(fake.calls) == 1


def test_estimate_charges_per_call_steps_once():
    cat = Catalog([tool("once", unit="per_call", usd=0.5)])
    assert estimate_plan(plan(scene(tool_name="once")), cat) == pytest.approx(KEYFRAME_USD + 0.5 + qa(1, 1))


def test_system_prompt_describes_inputs_as_name_value_pairs(fake):
    assert "list of name/value pairs" in call_system(fake)


def test_step_built_from_a_dict_exposes_args():
    step = Step(tool="t", inputs={"prompt": "walk", "duration": 5, "loop": True})
    assert [(i.name, i.value) for i in step.inputs] == [("prompt", "walk"), ("duration", 5), ("loop", True)]
    assert step.args == {"prompt": "walk", "duration": 5, "loop": True}


def test_step_without_inputs_has_empty_args():
    assert Step(tool="t").args == {}


def test_duplicate_input_names_are_rejected():
    with pytest.raises(pydantic.ValidationError, match="duplicate"):
        Step(tool="t", inputs=[{"name": "a", "value": 1}, {"name": "a", "value": 2}])


def _resolve(schema, root):
    if "$ref" in schema:
        return root["$defs"][schema["$ref"].rsplit("/", 1)[-1]]
    return schema


def test_wire_schema_lets_claude_fill_step_inputs():
    # Regression: a dict field became an object with no properties, so Claude could only send empty inputs.
    root = anthropic.transform_schema(ReelPlan)
    inputs = _resolve(root["$defs"]["Step"]["properties"]["inputs"], root)
    assert inputs["type"] == "array"
    item = _resolve(inputs["items"], root)
    assert set(item["required"]) >= {"name", "value"}


def test_plan_in_the_wire_shape_gives_the_expected_args():
    wire = {
        "concept": "c",
        "trend_mechanic": "t",
        "sound": {"mode": "none"},
        "scenes": [
            {
                "id": "a",
                "goal": "g",
                "duration_s": 5.0,
                "keyframes": [kf().model_dump()],
                "steps": [
                    {
                        "tool": "kling_i2v",
                        "inputs": [
                            {"name": "image_url", "value": "$keyframe:0"},
                            {"name": "prompt", "value": "she spins"},
                            {"name": "duration", "value": 5},
                            {"name": "loop", "value": False},
                        ],
                    }
                ],
            }
        ],
    }
    parsed = ReelPlan.model_validate_json(json.dumps(wire))
    assert parsed.scenes[0].steps[0].args == {
        "image_url": "$keyframe:0", "prompt": "she spins", "duration": 5, "loop": False,
    }
    assert estimate_plan(parsed, catalog()) == pytest.approx(KEYFRAME_USD + 0.35 + qa(1, 1))


def test_system_prompt_asks_for_required_inputs_with_the_real_kling_field():
    fake = FakeClaude([plan()])
    run(fake)
    system = fake.calls[0]["system"] if isinstance(fake.calls[0]["system"], str) else str(fake.calls[0]["system"])
    assert "each required input, and optional ones you use" in system
    assert 'name "start_image_url"' in system and 'name "image_url"' not in system


# Final review


@pytest.mark.parametrize(
    "phrase",
    [
        "cut or held to duration_s",
        "choose duration_s to match the clip",
        "about 2.5 words per second",
        "0.4 s",
        "overrides duration_s",
        "freeze does not lengthen",
        "seconds after edits",
        "0.25 to 4",
        "within the scene",
        "[A-Za-z0-9_-]{1,40}",
        "at most 10 s",
    ],
)
def test_system_prompt_states_the_montage_rules(fake, phrase):
    assert phrase in call_system(fake)


def test_scene_longer_than_its_clip_gets_the_free_retry():
    good = plan(scene(dur=5.0, inputs={"duration": "5"}))
    fake = FakeClaude([plan(scene(dur=8.0, inputs={"duration": "5"})), good])
    assert run(fake) is good and len(fake.calls) == 2


def test_a_line_without_a_voice_gets_the_free_retry():
    silent = plan(scene())
    fake = FakeClaude([plan(scene(line="hi")), silent])
    cat = Catalog([tool("kling_i2v")], voice_ready=False)
    assert run(fake, cat=cat) is silent and len(fake.calls) == 2
    assert "elevenlabs_tts" in text_of(fake.calls[1])


def test_system_prompt_allows_faceless_pet_scenes_without_giving_her_a_pet():
    from keira.reels.catalog import Catalog
    from keira.reels.planner import _system

    text = _system("persona", Catalog())
    assert "Her face does not have to appear" in text and "keira_visible false" in text
    assert "never one presented as her own" in text


def test_system_prompt_copies_the_meme_instead_of_moving_it_into_her_life():
    from keira.reels.catalog import Catalog
    from keira.reels.planner import _system

    text = _system("persona", Catalog())
    assert "doing the meme itself" in text and "she plays basketball" in text
    assert "set in her world" not in text
