import ast
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeClaude, FakeGateway, FakeVoice

from keira.budget import BudgetGuard
from keira.character import Scene, load_character
from keira.config import ENDPOINTS, PRICES_USD, REEL_CAP_USD, REEL_SCENE_ATTEMPTS
from keira.content import QAResult
from keira.fal_gateway import GatewayError, GatewayUnknownOutcome
from keira.lora import LoraInfo
from keira.reels import produce
from keira.reels.montage import MontageError
from keira.reels.models import PlannedScene, ReelPlan, ReelRequest, ReelState, Sound, Step, StepRecord, ToolEntry
from keira.reels.produce import RefusedByBudget, ReelRunner, load_state, save_state
from keira.reels.quality import SceneVerdict
from keira.schedule import LA

VIDEO_USD_PER_S = 0.07


def tool(name, unit="per_second", usd=VIDEO_USD_PER_S, verified="2026-11-08", provider="fal"):
    return ToolEntry(name=name, endpoint=f"fal-ai/{name}", provider=provider, unit=unit, usd=usd, verified_on=verified)


pytestmark = pytest.mark.usefixtures("only_keyframe_in_base")

TOOLS = [
    tool("kling_i2v"),
    tool("lipsync"),
    tool("elevenlabs_tts", unit="per_1k_chars", usd=0.30, provider="elevenlabs"),
]


def kf():
    return Scene(setting="s", outfit="o", lighting="l", framing="f", expression="e")


def video_scene(sid="s1", dur=5.0, line=None, keyframes=1, steps=None):
    return PlannedScene(
        id=sid, goal="g", duration_s=dur, keyframes=[kf() for _ in range(keyframes)], line=line,
        steps=steps if steps is not None else [Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0"})],
    )


def still_scene(sid="s2"):
    return PlannedScene(id=sid, goal="g", duration_s=2.0, keyframes=[kf()], steps=[])


def make_plan(*scenes):
    return ReelPlan(concept="c", trend_mechanic="t", sound=Sound(mode="none"), scenes=list(scenes) or [video_scene()])


def good_qa():
    return QAResult(passed=True, same_person=True, beauty_mark="left_cheek", issues=[])


def bad_qa():
    return QAResult(passed=False, same_person=True, beauty_mark="left_cheek", issues=["melted hand"])


def _append(ledger: Path, row: dict) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": datetime.now(UTC).isoformat(), **row}) + "\n")


class ReelFal(FakeGateway):
    """Answers by kind, ledgers like run_priced, and snapshots state.json right after on_submit."""

    def __init__(self, data_dir: Path, ledger: Path, *, fail_video: Exception | None = None, video_result=None,
                 fail_download: str | None = None):
        super().__init__()
        self.fail_download = fail_download
        self.data_dir = data_dir
        self.ledger = ledger
        self.fail_video = fail_video
        self.video_result = video_result or {"video": {"url": "https://fal/v.mp4"}}
        self.uploads: list[Path] = []
        self.after_submit: list[ReelState] = []

    def upload(self, path: Path) -> str:
        self.uploads.append(path)
        return "https://up/" + path.name

    def download(self, url: str, dest: Path) -> Path:
        if self.fail_download is not None and self.fail_download in dest.name:
            raise GatewayError("download broke")
        return super().download(url, dest)

    def run_priced(self, kind, endpoint, arguments, usd, *, extra=None, on_submit=None):
        def spy(request_id):
            on_submit(request_id)
            self.after_submit.append(load_state(self.data_dir, extra["reel_id"]))

        if kind == "reels_keyframe":
            self.results.append({"images": [{"url": "https://fal/i.png"}], "has_nsfw_concepts": [False]})
        else:
            self.results.append(self.video_result)
        result = super().run_priced(kind, endpoint, arguments, usd, extra=extra, on_submit=spy)
        if kind == "reels_video" and self.fail_video is not None:
            raise self.fail_video
        _append(self.ledger, {**extra, "kind": kind, "usd": usd})
        return result

    def resume_priced(self, kind, endpoint, request_id, usd, *, extra=None):
        if kind == "reels_keyframe":
            self.results.append({"images": [{"url": "https://fal/i.png"}], "has_nsfw_concepts": [False]})
        else:
            self.results.append(self.video_result)
        result = super().resume_priced(kind, endpoint, request_id, usd, extra=extra)
        if kind == "reels_video" and self.fail_video is not None:
            raise self.fail_video
        _append(self.ledger, {**extra, "kind": kind, "usd": usd})
        return result

    def kinds(self) -> list[str]:
        return [c["kind"] for c in self.priced_calls]

    def of(self, kind: str) -> list[dict]:
        return [c for c in self.priced_calls if c["kind"] == kind]


class ReelClaude(FakeClaude):
    """Answers by schema; with usd set, every call is ledgered like the real gateway."""

    def __init__(self, plan: ReelPlan, ledger: Path, *, usd=0.0, keyframe_verdicts=()):
        super().__init__()
        self.plan = plan
        self.ledger = ledger
        self.usd = usd
        self.keyframe_verdicts = list(keyframe_verdicts)

    def parse(self, kind, *, system, content, schema, effort, extra=None):
        if schema is ReelPlan:
            self.results.append(self.plan)
        else:
            self.results.append(self.keyframe_verdicts.pop(0) if self.keyframe_verdicts else good_qa())
        result = super().parse(kind, system=system, content=content, schema=schema, effort=effort, extra=extra)
        if self.usd:
            _append(self.ledger, {**(extra or {}), "kind": kind, "usd": self.usd})
        return result


class World:
    def __init__(self, tmp_path, monkeypatch, plan, *, claude_usd=0.0, monthly=100.0, keyframe_verdicts=(),
                 scene_verdict=None, final_verdict=None, load_idea=None, fail_video=None, video_result=None,
                 fail_download=None):
        self.data_dir = tmp_path
        self.ledger = tmp_path / "ledger.jsonl"
        self.fal = ReelFal(
            tmp_path, self.ledger, fail_video=fail_video, video_result=video_result, fail_download=fail_download
        )
        self.claude = ReelClaude(plan, self.ledger, usd=claude_usd, keyframe_verdicts=keyframe_verdicts)
        self.voice = FakeVoice(ledger_path=self.ledger)
        self.guard = BudgetGuard(self.ledger, monthly_limit=monthly)
        self.reference = tmp_path / "ref.png"
        self.reference.write_bytes(b"ref")
        self.scene_checks: list[Path] = []
        self.final_checks: list[Path] = []
        self.montages: list[dict] = []
        self.idea_calls: list[tuple[str, str]] = []
        self._load_idea = load_idea or (lambda week, idea_id: (None, []))
        scene_verdict = scene_verdict or SceneVerdict(passed=True, issues=[])
        final_verdict = final_verdict or SceneVerdict(passed=True, issues=[])

        def check_scene(claude, reference, clip, planned, workdir, *, reel_id):
            self.scene_checks.append(clip)
            return scene_verdict

        def check_final(claude, reference, video, plan, workdir, *, reel_id):
            self.final_checks.append(video)
            return final_verdict

        def run_montage(plan, clips, voice, workdir, out):
            self.montages.append({"clips": clips, "voice": voice, "workdir": workdir})
            out.write_bytes(b"mp4")
            return out

        monkeypatch.setattr(produce, "check_scene", check_scene)
        monkeypatch.setattr(produce, "check_final", check_final)
        monkeypatch.setattr(produce, "run_montage", run_montage)
        monkeypatch.setattr(produce, "la_forecast", lambda d: "sunny, 18-27 C")

        self.media_lengths: dict[str, float] = {}  # seconds of the media in a folder of the reel
        self.media_error: Exception | None = None
        self.trims: list[dict] = []

        def media_seconds(path):
            if self.media_error is not None:
                raise self.media_error
            return self.media_lengths.get(path.parent.name, 1.0)

        def trim_media(source, target, seconds):
            self.trims.append({"source": source, "target": target, "seconds": seconds})
            target.write_bytes(source.read_bytes())
            return target

        monkeypatch.setattr(produce, "media_seconds", media_seconds)
        monkeypatch.setattr(produce, "trim_media", trim_media)

        def tracking_load_idea(week, idea_id):
            self.idea_calls.append((week, idea_id))
            return self._load_idea(week, idea_id)

        self.runner = ReelRunner(
            self.data_dir, self.fal, self.claude, self.voice, self.guard,
            LoraInfo(url="https://lora", trigger_word="kei", trained_at=datetime.now(UTC), image_count=20),
            load_character(), self.reference, tracking_load_idea,
        )

    def go(self, *, cap=REEL_CAP_USD, **request) -> ReelState:
        request.setdefault("brief", "a free brief")
        request.setdefault("extra_tools", TOOLS)
        state = self.runner.start(ReelRequest(**request), cap_usd=cap)
        return self.runner.run(state.id)

    def reel_dir(self, state: ReelState) -> Path:
        return self.data_dir / "reels" / state.id

    def no_spend(self) -> bool:
        return not self.claude.calls and not self.fal.calls and not self.voice.calls and not self.ledger.exists()


@pytest.fixture
def world(tmp_path, monkeypatch):
    def build(plan=None, **kw):
        return World(tmp_path, monkeypatch, plan or make_plan(), **kw)

    return build


def test_happy_path_ends_done_with_final_mp4(world):
    w = world(make_plan(video_scene(line="hi there"), still_scene()))
    state = w.go()
    assert state.status == "done" and state.error is None
    assert re.fullmatch(r"r\d{8}-[0-9a-f]{6}", state.id)
    folder = w.reel_dir(state)
    assert (folder / "final.mp4").read_bytes() == b"mp4"
    assert (folder / "plan.json").exists()
    assert set(state.steps) == {
        "plan", "s1/keyframe/0", "s1/voice", "s1/step/0", "s1/qa", "s2/keyframe/0", "s2/qa", "montage", "final_qa",
    }
    assert all(r.status == "done" for r in state.steps.values())
    assert load_state(w.data_dir, state.id) == state
    (montage,) = w.montages
    assert montage["clips"]["s1"].parent == folder / "clips" and montage["clips"]["s1"].suffix == ".mp4"
    assert montage["voice"]["s1"].parent == folder / "voice" and set(montage["voice"]) == {"s1"}
    assert w.final_checks == [folder / "final.mp4"]


def test_stills_only_scene_uses_its_keyframe_and_costs_no_video(world):
    w = world(make_plan(still_scene("s1")))
    state = w.go()
    assert state.status == "done" and not w.fal.of("reels_video")
    keyframe = w.reel_dir(state) / state.steps["s1/keyframe/0"].output
    assert keyframe.parent.name == "keyframes" and w.montages[0]["clips"]["s1"] == keyframe


def test_keyframes_go_through_lora_with_reel_kind(world):
    w = world()
    _append(w.ledger, {"kind": "lora_render", "usd": 5.0})  # today's story budget is used up
    state = w.go()
    assert state.status == "done"
    (call,) = w.fal.of("reels_keyframe")
    assert call["endpoint"] == ENDPOINTS["lora_render"] and call["usd"] == PRICES_USD["lora_render"]
    assert call["arguments"]["image_size"] == "portrait_16_9"
    assert call["arguments"]["loras"] == [{"path": "https://lora", "scale": 1.0}]
    assert call["extra"]["reel_id"] == state.id
    assert w.guard.day_spend(datetime.now(LA).date()) == 5.0


def test_placeholders_resolve_to_uploaded_urls(world, tmp_path):
    steps = [
        Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "tail_image_url": "$keyframe:1", "prompt": "spin"}),
        Step(tool="lipsync", inputs={"video_url": "$prev", "audio_url": "$voice", "duration": 3}),
        Step(tool="lipsync", inputs={"video_url": "$reference", "audio_url": "$sound_guide"}),
    ]
    w = world(make_plan(video_scene(line="hello", keyframes=2, steps=steps)))
    guides = tmp_path / "reels" / "references"
    guides.mkdir(parents=True)
    (guides / "guide.mp3").write_bytes(b"sound")
    state = w.go(reference_video="https://stock.example/dance.mp4", sound_guide="guide.mp3")
    assert state.status == "done", state.error
    first, second, third = (c["arguments"] for c in w.fal.of("reels_video"))

    def name(key):
        return Path(state.steps[key].output).name

    assert first == {
        "image_url": "https://up/" + name("s1/keyframe/0"),
        "tail_image_url": "https://up/" + name("s1/keyframe/1"),
        "prompt": "spin",
    }
    assert second == {
        "video_url": "https://up/" + name("s1/step/0"),
        "audio_url": "https://up/" + name("s1/voice"),
        "duration": 3,
    }
    reference, guide = w.trims
    assert third == {"video_url": "https://up/" + reference["target"].name, "audio_url": "https://up/" + guide["target"].name}
    assert guide["source"] == guides / "guide.mp3" and reference["target"].suffix == ".mp4"
    assert guide["target"].suffix == ".m4a" and reference["seconds"] == guide["seconds"] == 5.0


def test_per_second_price_uses_numeric_duration_then_scene_length(world):
    steps = [
        Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "duration": "3"}),
        Step(tool="kling_i2v", inputs={"image_url": "$prev", "duration": "long"}),
    ]
    w = world(make_plan(video_scene(dur=5.0, steps=steps)))
    timed = tool("kling_i2v").model_copy(update={"allowed_durations": ["3", "long"]})
    w.go(extra_tools=[timed, *TOOLS[1:]])
    assert [c["usd"] for c in w.fal.of("reels_video")] == pytest.approx([0.21, 0.35])


def test_voice_is_priced_from_the_catalog_and_tagged(world):
    w = world(make_plan(video_scene(line="x" * 100)))
    state = w.go()
    (call,) = w.voice.calls
    assert call["text"] == "x" * 100 and call["usd"] == pytest.approx(0.03)
    assert call["extra"]["reel_id"] == state.id


def test_fal_calls_are_tagged_and_recorded_submitted_before_waiting(world):
    w = world()
    state = w.go()
    (call,) = w.fal.of("reels_video")
    assert call["endpoint"] == "fal-ai/kling_i2v" and call["extra"]["reel_id"] == state.id
    during = next(s for s in w.fal.after_submit if "s1/step/0" in s.steps)
    assert during.steps["s1/step/0"].status == "submitted"
    assert during.steps["s1/step/0"].request_id == state.steps["s1/step/0"].request_id is not None


def test_bad_keyframe_is_rerendered_before_any_video_spend(world):
    w = world(keyframe_verdicts=[bad_qa(), good_qa()])
    state = w.go()
    assert state.status == "done"
    assert w.fal.kinds() == ["reels_keyframe", "reels_keyframe", "reels_video"]
    assert state.steps["s1/keyframe/0"].attempts == 2
    assert any("melted hand" in n for n in state.quality_notes)


def test_keyframe_that_keeps_failing_stops_before_video(world):
    w = world(keyframe_verdicts=[bad_qa()] * REEL_SCENE_ATTEMPTS)
    state = w.go()
    assert state.status == "failed" and "s1/keyframe/0" in state.error
    assert w.fal.kinds() == ["reels_keyframe"] * REEL_SCENE_ATTEMPTS
    assert state.steps["s1/keyframe/0"].status == "failed"


def test_every_keyframe_is_checked_before_the_first_video(world):
    w = world(make_plan(video_scene("s1"), video_scene("s2")))
    w.go()
    assert w.fal.kinds() == ["reels_keyframe", "reels_keyframe", "reels_video", "reels_video"]


def test_stops_before_call_that_would_pass_cap(world):
    # planning 0.35 + reserve 0.20 = 0.55 fits; keyframe 0.035 + video 0.35 + reserve 0.20 = 0.585 does not
    w = world()
    state = w.go(cap=0.56)
    assert state.status == "needs_budget" and "cap" in state.error
    assert not w.fal.of("reels_video")
    assert state.steps["s1/keyframe/0"].status == "done"
    assert (w.reel_dir(state) / state.steps["s1/keyframe/0"].output).exists()
    assert load_state(w.data_dir, state.id).status == "needs_budget"


def test_stops_before_the_paid_scene_check(world):
    # video gate: 0.035 + 0.35 + 0.20 = 0.585 fits; QA gate: 0.385 + 0.05 + 0.20 = 0.635 does not
    w = world()
    state = w.go(cap=0.6)
    assert state.status == "needs_budget" and w.fal.of("reels_video") and not w.scene_checks


def test_cap_counts_claude_and_voice_too(world):
    # fal alone would fit: 0.035 + 0.35 + 0.20 = 0.585. Claude 0.10 x 2 and voice 0.30 push it over 1.0.
    w = world(make_plan(video_scene(line="x" * 1000)), claude_usd=0.10)
    state = w.go(cap=1.0)
    assert state.status == "needs_budget"
    assert len(w.voice.calls) == 1 and not w.fal.of("reels_video")


def test_planning_is_gated_at_the_planning_estimate(world):
    w = world()
    state = w.go(cap=0.54)  # 0.35 + reserve 0.20 = 0.55
    assert state.status == "needs_budget" and not w.claude.calls


def test_invalid_plan_retry_is_stopped_by_the_cap(world):
    # first call: 0 + 0.35 + 0.20 fits 0.8; the retry: 0.30 spent + 0.35 + 0.20 = 0.85 does not
    bad_tool = [Step(tool="no_such_tool", inputs={"image_url": "$keyframe:0"})]
    w = world(make_plan(video_scene(steps=bad_tool)), claude_usd=0.30)
    state = w.go(cap=0.8)
    assert state.status == "needs_budget" and "cap" in state.error
    assert len(w.claude.calls) == 1
    assert state.steps["plan"].status == "pending" and state.steps["plan"].attempts == 1


def test_monthly_limit_mid_run_stops_before_planning(world):
    w = world(monthly=10.0)
    state = w.runner.start(ReelRequest(brief="b", extra_tools=TOOLS), cap_usd=5.0)
    _append(w.ledger, {"kind": "video", "usd": 9.99})
    state = w.runner.run(state.id)
    assert state.status == "needs_budget" and not w.claude.calls


def test_monthly_limit_refuses_start(world):
    w = world(monthly=10.0)
    _append(w.ledger, {"kind": "video", "usd": 5.01})
    with pytest.raises(RefusedByBudget):
        w.runner.start(ReelRequest(brief="b"), cap_usd=5.0)
    assert not (w.data_dir / "reels").exists()
    assert not w.claude.calls and not w.fal.calls


def test_start_only_writes_state(world):
    w = world()
    state = w.runner.start(ReelRequest(brief="b"), cap_usd=3.0)
    assert state.status == "queued" and state.cap_usd == 3.0
    assert load_state(w.data_dir, state.id) == state
    assert w.no_spend()


def test_missing_reference_fails_before_spending(world):
    w = world()
    state = w.go(reference_video="missing.mp4")
    assert state.status == "failed" and "missing.mp4" in state.error
    assert w.no_spend()


def test_missing_sound_guide_fails_before_spending(world):
    w = world()
    state = w.go(sound_guide="nope.mp3")
    assert state.status == "failed" and "nope.mp3" in state.error
    assert w.no_spend()


@pytest.mark.parametrize("name", ["../secret.txt", "http://plain.example/a.mp4"])
def test_reference_outside_the_folder_is_refused(world, tmp_path, name):
    w = world()
    (tmp_path / "reels" / "references").mkdir(parents=True)
    (tmp_path / "reels" / "secret.txt").write_text("private", encoding="utf-8")
    state = w.go(reference_video=name)
    assert state.status == "failed" and w.no_spend() and not w.fal.uploads


def test_refused_unverified_tool_fails_before_spending(world):
    w = world()
    state = w.go(extra_tools=[*TOOLS, tool("new_model", verified="")])
    assert state.status == "failed" and "new_model" in state.error
    assert w.no_spend()


def _saved_plan_state(w, plan, *, cap=REEL_CAP_USD, **request) -> ReelState:
    state = w.runner.start(ReelRequest(brief="b", extra_tools=TOOLS, **request), cap_usd=cap)
    folder = w.reel_dir(state)
    (folder / "plan.json").write_text(plan.model_dump_json(), encoding="utf-8")
    state.steps["plan"] = StepRecord(key="plan", status="done", output="plan.json")
    save_state(w.data_dir, state)
    return state


def test_saved_plan_with_refused_tool_fails_before_spending(world):
    w = world()
    plan = make_plan(video_scene(steps=[Step(tool="not_in_catalog", inputs={"image_url": "$keyframe:0"})]))
    state = w.runner.run(_saved_plan_state(w, plan).id)
    assert state.status == "failed" and "not_in_catalog" in state.error
    assert w.no_spend()


def test_line_without_a_verified_voice_tool_fails_before_spending(world):
    w = world()
    state = w.runner.start(ReelRequest(brief="b", extra_tools=[tool("kling_i2v")]))
    folder = w.reel_dir(state)
    (folder / "plan.json").write_text(make_plan(video_scene(line="hi")).model_dump_json(), encoding="utf-8")
    state.steps["plan"] = StepRecord(key="plan", status="done", output="plan.json")
    save_state(w.data_dir, state)
    state = w.runner.run(state.id)
    assert state.status == "failed" and "elevenlabs_tts" in state.error
    assert w.no_spend()


def test_step_on_a_non_fal_tool_fails_before_spending(world):
    w = world()
    plan = make_plan(video_scene(steps=[Step(tool="elevenlabs_tts", inputs={"text": "hi"})]))
    state = w.runner.run(_saved_plan_state(w, plan).id)
    assert state.status == "failed" and "elevenlabs_tts" in state.error
    assert w.no_spend()


def test_saved_plan_is_used_without_replanning(world):
    w = world()
    state = w.runner.run(_saved_plan_state(w, make_plan()).id)
    assert state.status == "done"
    assert all(c["schema"] is not ReelPlan for c in w.claude.calls)
    assert not w.idea_calls  # the idea is only needed to write a plan


def test_idea_and_frames_reach_the_planner(world, monkeypatch):
    frame = Path("frame.jpg")
    idea = SimpleNamespace(analysis=object())
    w = world(load_idea=lambda week, idea_id: (idea, [frame]))
    plan = make_plan()
    seen = {}

    def fake_write_plan(request, **kw):
        seen.update(kw)
        return plan

    monkeypatch.setattr(produce, "write_plan", fake_write_plan)
    state = w.go(brief=None, week="2026-W45", idea_id="idea-1")
    assert state.status == "done", state.error
    assert w.idea_calls == [("2026-W45", "idea-1")]
    assert seen["idea"] is idea and seen["frames"] == [frame]
    assert seen["reel_id"] == state.id and seen["weather_text"] == "sunny, 18-27 C"


def test_unknown_idea_fails_before_spending(world):
    w = world()
    state = w.go(week="2026-W45", idea_id="gone")
    assert state.status == "failed" and "gone" in state.error
    assert w.no_spend()


def test_idea_without_analysis_fails_before_spending_even_with_a_brief(world):
    w = world(load_idea=lambda week, idea_id: (SimpleNamespace(analysis=None), []))
    state = w.go(brief="a brief too", week="2026-W45", idea_id="idea-1")
    assert state.status == "failed" and "idea-1" in state.error
    assert w.no_spend()


def test_unknown_idea_fails_before_spending_even_with_a_brief(world):
    w = world()
    state = w.go(brief="a brief too", week="2026-W45", idea_id="gone")
    assert state.status == "failed" and w.no_spend()


def test_request_without_idea_or_brief_fails_before_spending(world):
    w = world()
    state = w.go(brief=None)
    assert state.status == "failed" and w.no_spend()


def test_failure_names_the_step_and_keeps_the_request_id(world):
    w = world(fail_video=GatewayError("model exploded"))
    state = w.go()
    assert state.status == "failed"
    assert "s1/step/0" in state.error and "model exploded" in state.error
    assert state.steps["s1/step/0"].status == "failed"
    assert state.steps["s1/step/0"].request_id is not None
    assert state.steps["s1/keyframe/0"].status == "done"
    assert load_state(w.data_dir, state.id).status == "failed"


def _assert_left_submitted(state, key):
    assert state.status == "failed" and key in state.error
    assert state.steps[key].status == "submitted"
    assert state.steps[key].request_id is not None


def test_unknown_outcome_stays_submitted_with_its_request_id(world):
    w = world(fail_video=GatewayUnknownOutcome("outcome unknown", "req-1"))
    state = w.go()
    _assert_left_submitted(state, "s1/step/0")
    assert "outcome unknown" in state.error
    _assert_left_submitted(load_state(w.data_dir, state.id), "s1/step/0")


def test_failed_clip_download_stays_submitted_with_its_request_id(world):
    w = world(fail_download=".mp4")
    state = w.go()
    _assert_left_submitted(state, "s1/step/0")
    assert "download broke" in state.error
    assert state.steps["s1/step/0"].output is None


def test_failed_keyframe_download_stays_submitted_with_its_request_id(world):
    w = world(fail_download=".png")
    state = w.go()
    _assert_left_submitted(state, "s1/keyframe/0")
    assert not w.fal.of("reels_video")


def test_nsfw_flagged_tool_output_is_refused_and_not_saved(world):
    w = world(video_result={"video": {"url": "https://fal/v.mp4"}, "has_nsfw_concepts": [True]})
    state = w.go()
    assert state.status == "failed" and "s1/step/0" in state.error and "nsfw" in state.error
    assert state.steps["s1/step/0"].status == "failed"
    assert not (w.reel_dir(state) / "clips").exists()


@pytest.mark.parametrize("flags", [[False], [], None])
def test_tool_output_without_an_nsfw_flag_is_saved(world, flags):
    w = world(video_result={"video": {"url": "https://fal/v.mp4"}, "has_nsfw_concepts": flags})
    assert w.go().status == "done"


def test_failure_without_a_message_still_says_what_happened(world):
    w = world(fail_video=GatewayError(""))
    state = w.go()
    assert state.error == "s1/step/0: GatewayError"


def test_result_without_output_url_fails_the_step(world):
    w = world(video_result={"nothing": True})
    state = w.go()
    assert state.status == "failed" and "s1/step/0" in state.error


def test_bad_scene_fails_the_reel_and_names_it(world):
    w = world(scene_verdict=SceneVerdict(passed=False, issues=["warped face"]))
    state = w.go()
    assert state.status == "failed" and "s1/qa" in state.error and "warped face" in state.error
    assert not w.montages


def test_failed_final_check_keeps_the_video(world):
    w = world(final_verdict=SceneVerdict(passed=False, issues=["black stretch"]))
    state = w.go()
    assert state.status == "failed" and "final_qa" in state.error
    assert (w.reel_dir(state) / "final.mp4").exists()
    assert any("black stretch" in n for n in state.quality_notes)


def test_rerun_skips_done_steps_and_pays_only_for_the_rest(world):
    w = world()
    stopped = w.go(cap=0.56)
    assert stopped.status == "needs_budget"
    stopped.cap_usd = 5.0
    save_state(w.data_dir, stopped)
    state = w.runner.run(stopped.id)
    assert state.status == "done" and state.error is None
    assert w.fal.kinds() == ["reels_keyframe", "reels_video"]
    assert sum(c["schema"] is ReelPlan for c in w.claude.calls) == 1


def test_rendered_keyframe_is_not_paid_again_after_a_stop_before_its_check(world):
    # render gate 0.035 + 0.20 fits; QA gate 0.035 + 0.05 + 0.20 = 0.285 does not
    w = world()
    stopped = w.runner.run(_saved_plan_state(w, make_plan(), cap=0.27).id)
    assert stopped.status == "needs_budget" and w.fal.kinds() == ["reels_keyframe"]
    stopped.cap_usd = 5.0
    save_state(w.data_dir, stopped)
    state = w.runner.run(stopped.id)
    assert state.status == "done" and w.fal.kinds() == ["reels_keyframe", "reels_video"]
    assert state.steps["s1/keyframe/0"].attempts == 1


def test_final_check_that_already_passed_is_not_paid_again(world):
    w = world()
    state = w.go()
    state.status = "checking"  # stopped between the last step and the final save
    save_state(w.data_dir, state)
    assert w.runner.run(state.id).status == "done"
    assert len(w.final_checks) == 1


def test_finished_reel_is_not_run_again(world):
    w = world()
    state = w.go()
    calls = len(w.fal.calls)
    assert w.runner.run(state.id).status == "done" and len(w.fal.calls) == calls


def test_run_of_unknown_reel_raises(world):
    with pytest.raises(ValueError):
        world().runner.run("r20261108-abcdef")


def test_save_state_is_atomic_and_round_trips(tmp_path):
    state = ReelState(id="r20261108-abc123", status="queued", cap_usd=5.0, request=ReelRequest(brief="b"))
    save_state(tmp_path, state)
    save_state(tmp_path, state)
    folder = tmp_path / "reels" / state.id
    assert [p.name for p in folder.iterdir()] == ["state.json"]
    assert load_state(tmp_path, state.id) == state


@pytest.mark.parametrize("reel_id", ["../r20261108-abc123", "r20261108-abc123\n", "nope", "r20261108-ABC123"])
def test_load_state_ignores_malformed_ids(tmp_path, reel_id):
    assert load_state(tmp_path, reel_id) is None


def test_load_state_of_absent_reel_is_none(tmp_path):
    assert load_state(tmp_path, "r20261108-abc123") is None


def test_no_whatsapp_dependency():
    source = Path(produce.__file__).read_text(encoding="utf-8")
    assert "whatsapp" not in source.lower()
    assert all(node.arg != "wa" for node in ast.walk(ast.parse(source)) if isinstance(node, ast.arg))


# Booking what the tool will really bill


def motion_tool(**update):
    return tool("motion_transfer").model_copy(update=update)


MOTION_STEP = Step(tool="motion_transfer", inputs={"image_url": "$keyframe:0", "video_url": "$reference"})
LIPSYNC_STEP = Step(tool="lipsync", inputs={"video_url": "$prev", "audio_url": "$voice"})
KLING_STEP = Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0"})
LIPSYNC_STEP_FIRST = Step(tool="lipsync", inputs={"video_url": "$keyframe:0", "audio_url": "$voice"})


def test_fixed_inputs_are_merged_last_and_override_the_plan(world):
    step = Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "generate_audio": True})
    w = world(make_plan(video_scene(steps=[step])))
    fixed = tool("kling_i2v").model_copy(update={"fixed_inputs": {"generate_audio": False}})
    state = w.go(extra_tools=[fixed, *TOOLS[1:]])
    assert state.status == "done", state.error
    assert w.fal.of("reels_video")[0]["arguments"]["generate_audio"] is False


def test_long_reference_is_trimmed_and_booked_at_scene_length(world):
    w = world(make_plan(video_scene(dur=4.0, steps=[MOTION_STEP])))
    state = w.go(extra_tools=[motion_tool(), *TOOLS], reference_video="https://stock.example/long.mp4")
    assert state.status == "done", state.error
    (trim,) = w.trims
    assert trim["seconds"] == 4.0 and trim["target"].parent.name == "work"
    (call,) = w.fal.of("reels_video")
    assert call["usd"] == pytest.approx(0.28) and call["arguments"]["video_url"] == "https://up/" + trim["target"].name
    assert not trim["source"].exists()  # the downloaded original does not stay around


def test_reference_trim_keeps_the_limit_of_the_tool(world):
    step = Step(tool="motion_transfer", inputs={
        "image_url": "$keyframe:0", "video_url": "$reference", "character_orientation": "image",
    })
    w = world(make_plan(video_scene(dur=12.0, steps=[step])))
    limited = motion_tool(reference_limits={"character_orientation=image": 10.0, "character_orientation=video": 30.0})
    state = w.go(extra_tools=[limited, *TOOLS], reference_video="https://stock.example/long.mp4")
    assert state.status == "done", state.error
    assert w.trims[0]["seconds"] == 10.0
    assert w.fal.of("reels_video")[0]["usd"] == pytest.approx(0.84)  # still the scene's length


def test_lipsync_with_a_voice_longer_than_the_scene_books_the_voice(world):
    w = world(make_plan(video_scene(dur=3.0, line="hello", steps=[KLING_STEP, LIPSYNC_STEP])))
    w.media_lengths["voice"] = 8.0
    state = w.go()
    assert state.status == "done", state.error
    assert w.fal.of("reels_video")[1]["usd"] == pytest.approx(0.56)


def test_booking_past_the_cap_stops_before_spending(world):
    w = world(make_plan(video_scene(dur=3.0, line="hello", steps=[LIPSYNC_STEP_FIRST])))
    w.media_lengths["voice"] = 60.0
    state = w.go(cap=2.0)
    assert state.status == "needs_budget" and w.fal.of("reels_video") == []


def test_probe_failure_is_a_failed_step_before_spending(world):
    w = world(make_plan(video_scene(line="hello", steps=[LIPSYNC_STEP_FIRST])))
    w.media_error = MontageError("ffprobe failed")
    state = w.go()
    assert state.status == "failed" and "ffprobe failed" in state.error
    assert state.steps["s1/step/0"].status == "failed" and w.fal.of("reels_video") == []


def test_extra_tool_reusing_a_base_name_fails_before_spending(world):
    w = world()
    state = w.go(extra_tools=[*TOOLS, tool("flux_keyframe")])
    assert state.status == "failed" and "flux_keyframe" in state.error and w.no_spend()


@pytest.mark.parametrize("update", [{"endpoint": ""}, {"usd": 0.0}])
def test_extra_tool_without_endpoint_or_price_fails_before_spending(world, update):
    w = world()
    state = w.go(extra_tools=[tool("kling_i2v").model_copy(update=update), *TOOLS[1:]])
    assert state.status == "failed" and "kling_i2v" in state.error and w.no_spend()


def test_failed_reference_download_keeps_the_signed_query_out_of_status_and_state(world):
    from fakes import FakeWhatsApp
    from fastapi.testclient import TestClient

    from keira.app import create_app
    from keira.config import Settings

    signed = "https://x.example/a.mp4?token=s3cret"

    w = world(make_plan(video_scene(steps=[MOTION_STEP])))
    download = w.fal.download

    def refuse_reference(url, dest):
        if url == signed:
            raise GatewayError(f"Client error '403 Forbidden' for url '{url}'")
        return download(url, dest)

    w.fal.download = refuse_reference
    state = w.go(extra_tools=[motion_tool(), *TOOLS], reference_video=signed)
    assert state.status == "failed" and "403 Forbidden" in state.error and "https://x.example/a.mp4" in state.error
    assert "s3cret" not in state.error

    saved = json.loads((w.reel_dir(state) / "state.json").read_text(encoding="utf-8"))
    assert saved["request"].pop("reference_video") == signed  # kept here on purpose: a resume has to fetch it again
    assert "s3cret" not in json.dumps(saved)

    settings = Settings(data_dir=w.data_dir, _env_file=None, admin_token="adm")
    client = TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None))
    response = client.get(f"/admin/reels/{state.id}", headers={"Authorization": "Bearer adm"})
    assert response.status_code == 200 and "s3cret" not in response.text


def test_booked_price_is_saved_with_the_submitted_request(world):
    w = world()
    w.go()
    during = next(s for s in w.fal.after_submit if "s1/step/0" in s.steps)
    assert during.steps["s1/step/0"].booked_usd == pytest.approx(0.35)
