import logging

import pytest
from fakes import FakeVoice
from test_reels_produce import TOOLS, ReelFal, World, _append, bad_qa, make_plan, still_scene, tool, video_scene

from keira import fal_gateway
from keira.budget import spent_for
from keira.config import ENDPOINTS, REEL_CAP_USD, REEL_SCENE_ATTEMPTS
from keira.fal_gateway import GatewayError, GatewayUnknownOutcome
from keira.reels import produce
from keira.reels.models import ReelRequest, ReelState, Step, StepRecord, ToolEntry
from keira.reels.produce import load_state, save_state
from keira.reels.quality import SceneVerdict
from keira.reels.voice import VoiceError

GOOD = SceneVerdict(passed=True, issues=[])
BAD = SceneVerdict(passed=False, issues=["melted hand"])
UNFINISHED = ["queued", "planning", "producing", "montage", "checking"]


class ScriptedFal(ReelFal):
    """Each priced call takes the next scripted failure; None or an empty script means it succeeds."""

    def __init__(self, data_dir, ledger):
        super().__init__(data_dir, ledger)
        self.video_failures: list[Exception | None] = []
        self.resume_failures: list[Exception | None] = []
        self.keyframe_failures: list[Exception | None] = []
        self.charge_on_failure = 0.0
        self.unknown_charged: set[str] = set()

    def _book_failure(self, exc, extra, usd):
        if isinstance(exc, GatewayUnknownOutcome) and exc.request_id not in self.unknown_charged:
            self.unknown_charged.add(exc.request_id)  # the real gateway books an unknown outcome once per request id
            _append(self.ledger, {**extra, "kind": "reels_video", "usd": usd})
        elif self.charge_on_failure:
            _append(self.ledger, {**extra, "kind": "reels_video", "usd": self.charge_on_failure})

    def run_priced(self, kind, endpoint, arguments, usd, *, extra=None, on_submit=None):
        if kind == "reels_keyframe" and self.keyframe_failures:
            failure = self.keyframe_failures.pop(0)
            if failure is not None:
                self.priced_calls.append({"op": "run", "kind": kind, "endpoint": endpoint, "extra": extra})
                on_submit(f"fake-req-{len(self.priced_calls)}")
                raise failure
        self.fail_video = None
        if kind == "reels_video" and self.video_failures:
            self.fail_video = self.video_failures.pop(0)
        if self.fail_video is not None:
            self._book_failure(self.fail_video, extra, usd)
        return super().run_priced(kind, endpoint, arguments, usd, extra=extra, on_submit=on_submit)

    def resume_priced(self, kind, endpoint, request_id, usd, *, extra=None):
        self.fail_video = self.resume_failures.pop(0) if self.resume_failures else None
        if self.fail_video is not None:
            self._book_failure(self.fail_video, extra, usd)
        return super().resume_priced(kind, endpoint, request_id, usd, extra=extra)

    def ops(self, kind="reels_video"):
        return [c["op"] for c in self.of(kind)]

    def endpoints(self):
        return [c["endpoint"] for c in self.of("reels_video")]

    def video_prompts(self):
        return [c["arguments"].get("prompt") for c in self.of("reels_video") if c["op"] == "run"]


class FlakyVoice(FakeVoice):
    def __init__(self, ledger_path, failures):
        super().__init__(ledger_path=ledger_path)
        self.failures = list(failures)

    def speak(self, text, dest, *, usd, extra):
        self.fail = self.failures.pop(0) if self.failures else None
        return super().speak(text, dest, usd=usd, extra=extra)


@pytest.fixture
def world(tmp_path, monkeypatch):
    def build(plan=None, *, verdicts=None, voice_failures=()):
        w = World(tmp_path, monkeypatch, plan or make_plan())
        w.fal = w.runner.fal = ScriptedFal(tmp_path, w.ledger)
        w.voice = w.runner.voice = FlakyVoice(w.ledger, voice_failures)
        w.verdicts = {sid: list(v) for sid, v in (verdicts or {}).items()}

        def check_scene(claude, reference, clip, planned, workdir, *, reel_id):
            w.scene_checks.append(clip)
            scripted = w.verdicts.get(planned.id)
            return scripted.pop(0) if scripted else GOOD

        monkeypatch.setattr(produce, "check_scene", check_scene)
        return w

    return build


pytestmark = pytest.mark.usefixtures("only_keyframe_in_base")


def saved(w, plan=None, *, tools=TOOLS, cap=REEL_CAP_USD, status="producing", done_keyframes=True) -> ReelState:
    """A reel that was interrupted after planning and, by default, after its keyframes."""
    plan = plan or make_plan()
    state = w.runner.start(ReelRequest(brief="b", extra_tools=tools), cap_usd=cap)
    folder = w.reel_dir(state)
    (folder / "plan.json").write_text(plan.model_dump_json(), encoding="utf-8")
    state.steps["plan"] = StepRecord(key="plan", status="done", output="plan.json")
    if done_keyframes:
        (folder / "keyframes").mkdir()
        for number, scene in enumerate(plan.scenes):
            (folder / "keyframes" / f"{number}_0.png").write_bytes(b"img")
            key = f"{scene.id}/keyframe/0"
            state.steps[key] = StepRecord(key=key, status="done", output=f"keyframes/{number}_0.png", attempts=1)
    state.status = status
    save_state(w.data_dir, state)
    return state


def with_record(w, state, key, **fields) -> ReelState:
    state.steps[key] = StepRecord(key=key, **fields)
    save_state(w.data_dir, state)
    return state


def mid_kling(w, *, tools=TOOLS, cap=REEL_CAP_USD, status="producing", tool_name="kling_i2v") -> ReelState:
    state = saved(w, tools=tools, cap=cap, status=status)
    return with_record(w, state, "s1/step/0", status="submitted", request_id="req-9", attempts=1, tool=tool_name)


def backed_up(fallback="backup_i2v", backup_usd=0.05):
    primary = ToolEntry(name="kling_i2v", endpoint="fal-ai/kling_i2v", provider="fal", unit="per_second", usd=0.07,
                        verified_on="2026-11-08", fallback=fallback)
    return [primary, tool("backup_i2v", usd=backup_usd), TOOLS[-1]]


# Resuming submitted requests


def test_restart_mid_kling_uses_resume_not_new_request(world):
    w = world()
    state = mid_kling(w)
    assert w.runner.resume_unfinished() == [state.id]
    (call,) = w.fal.of("reels_video")
    assert call["op"] == "resume" and call["request_id"] == "req-9"
    assert call["endpoint"] == "fal-ai/kling_i2v" and call["usd"] == pytest.approx(0.35)
    assert call["extra"] == {"reel_id": state.id, "step": "s1/step/0"}
    final = load_state(w.data_dir, state.id)
    assert final.status == "done" and final.steps["s1/step/0"].attempts == 1
    assert not w.fal.uploads  # a resume sends no inputs


def test_restart_mid_keyframe_uses_resume_not_new_request(world):
    w = world()
    state = saved(w, done_keyframes=False)
    with_record(w, state, "s1/keyframe/0", status="submitted", request_id="req-3")
    w.runner.resume_unfinished()
    (call,) = w.fal.of("reels_keyframe")
    assert call["op"] == "resume" and call["request_id"] == "req-3"
    assert call["endpoint"] == ENDPOINTS["lora_render"]
    final = load_state(w.data_dir, state.id)
    assert final.status == "done" and final.steps["s1/keyframe/0"].attempts == 1


def test_failed_reel_with_a_submitted_record_is_resumed_on_the_next_run(world):
    w = world()
    state = mid_kling(w, status="failed")
    assert w.runner.run(state.id).status == "done"
    assert w.fal.ops() == ["resume"]


def test_resume_of_a_submitted_request_is_not_blocked_by_the_gate(world):
    # a new video would be refused: 0.35 + reserve 0.20 > 0.4
    w = world()
    state = w.runner.run(mid_kling(w, cap=0.4).id)
    assert w.fal.ops() == ["resume"]
    assert state.status == "needs_budget"  # the paid scene check after it is gated as usual
    assert state.steps["s1/step/0"].status == "done"


def test_resume_uses_the_tool_the_request_was_sent_to(world):
    w = world()
    state = w.runner.run(mid_kling(w, tools=backed_up(), tool_name="backup_i2v").id)
    (call,) = w.fal.of("reels_video")
    assert state.status == "done"
    assert call["endpoint"] == "fal-ai/backup_i2v" and call["usd"] == pytest.approx(0.25)


def test_clip_that_could_not_be_saved_is_fetched_on_the_next_run(world):
    w = world()
    w.fal.fail_download = ".mp4"
    stopped = w.runner.run(saved(w).id)
    assert stopped.status == "failed" and stopped.steps["s1/step/0"].status == "submitted"
    assert w.fal.ops() == ["run"]  # not paid again in the same run
    w.fal.fail_download = None
    assert w.runner.run(stopped.id).status == "done"
    assert w.fal.ops() == ["run", "resume"]


def test_tool_used_is_recorded_before_waiting_for_the_result(world):
    w = world()
    w.runner.run(saved(w).id)
    during = next(s for s in w.fal.after_submit if "s1/step/0" in s.steps)
    assert during.steps["s1/step/0"].tool == "kling_i2v"


def test_done_steps_are_not_paid_again(world):
    w = world(make_plan(video_scene(line="hi")))
    state = w.go()
    calls, voices = len(w.fal.priced_calls), len(w.voice.calls)
    del state.steps["final_qa"]
    state.status = "checking"
    save_state(w.data_dir, state)
    assert w.runner.resume_unfinished() == [state.id]
    assert load_state(w.data_dir, state.id).status == "done"
    assert (len(w.fal.priced_calls), len(w.voice.calls)) == (calls, voices)


# Scene retries


def test_only_bad_scene_is_regenerated(world):
    w = world(make_plan(video_scene("s1", line="one"), video_scene("s2", line="two")), verdicts={"s2": [BAD, GOOD]})
    state = w.go()
    assert state.status == "done", state.error
    assert [c["extra"]["step"] for c in w.fal.of("reels_video")] == ["s1/step/0", "s2/step/0", "s2/step/0"]
    assert len(w.fal.of("reels_keyframe")) == 2 and len(w.voice.calls) == 2  # keyframes and voice are kept
    assert state.scene_attempts == {"s2": 1}
    assert state.steps["s2/step/0"].status == state.steps["s2/qa"].status == "done"
    assert state.steps["s2/step/0"].attempts == 1  # a fresh record
    assert any("s2/qa" in n and "melted hand" in n for n in state.quality_notes)


def test_scene_attempts_stop_at_three(world):
    w = world(verdicts={"s1": [BAD] * 10})
    state = w.go()
    assert state.status == "failed" and "s1" in state.error and "melted hand" in state.error
    assert len(w.fal.of("reels_video")) == REEL_SCENE_ATTEMPTS == 3
    assert state.scene_attempts == {"s1": 3}
    assert len(w.scene_checks) == 3 and not w.montages


def test_every_step_of_the_bad_scene_is_regenerated(world):
    steps = [
        Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0"}),
        Step(tool="lipsync", inputs={"video_url": "$prev"}),
    ]
    w = world(make_plan(video_scene(steps=steps)), verdicts={"s1": [BAD]})
    state = w.go()
    assert state.status == "done"
    assert [c["extra"]["step"] for c in w.fal.of("reels_video")] == ["s1/step/0", "s1/step/1"] * 2


def test_issues_go_into_the_prompt_of_regenerated_steps(world):
    steps = [Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "prompt": "spin"})]
    w = world(make_plan(video_scene(steps=steps)), verdicts={"s1": [BAD, GOOD]})
    state = w.go()
    assert w.fal.video_prompts() == ["spin", "spin avoid: melted hand"]
    assert load_state(w.data_dir, state.id).scene_avoid == {"s1": "avoid: melted hand"}


def test_two_rejections_leave_one_avoid_clause(world):
    steps = [Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "prompt": "spin"})]
    first = SceneVerdict(passed=False, issues=["melted hand"])
    second = SceneVerdict(passed=False, issues=["warped face"])
    w = world(make_plan(video_scene(steps=steps)), verdicts={"s1": [first, second, GOOD]})
    state = w.go()
    assert state.status == "done", state.error
    assert w.fal.video_prompts() == ["spin", "spin avoid: melted hand", "spin avoid: warped face"]


def test_a_prompt_that_says_avoid_itself_is_left_alone(world):
    steps = [Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "prompt": "spin avoid: logos"})]
    w = world(make_plan(video_scene(steps=steps)), verdicts={"s1": [BAD, BAD, GOOD]})
    w.go()
    assert w.fal.video_prompts()[-1] == "spin avoid: logos avoid: melted hand"


def test_avoid_clause_survives_a_stop_and_resume(world):
    steps = [Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "prompt": "spin"})]
    w = world(make_plan(video_scene(steps=steps)), verdicts={"s1": [BAD, GOOD]})
    stopped = w.runner.run(saved(w, make_plan(video_scene(steps=steps)), cap=0.62).id)
    assert stopped.status == "needs_budget"
    w.runner.resume(stopped.id, cap_usd=9.0)
    assert w.fal.video_prompts()[-1] == "spin avoid: melted hand"


def test_step_without_a_prompt_input_gets_no_suffix(world):
    w = world(verdicts={"s1": [BAD, GOOD]})
    w.go()
    first, second = (c["arguments"] for c in w.fal.of("reels_video"))
    assert first == second and set(first) == {"image_url"}


def test_issue_text_cannot_become_a_placeholder_and_stays_short(world):
    steps = [Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "prompt": "spin"})]
    verdict = SceneVerdict(passed=False, issues=["looks like $prev\nand $voice", "x" * 500])
    w = world(make_plan(video_scene(line="hi", steps=steps)), verdicts={"s1": [verdict, GOOD]})
    state = w.go()
    assert state.status == "done", state.error
    second = w.fal.video_prompts()[1]
    assert "$" not in second and "\n" not in second and len(second) < 250


def test_regeneration_passes_the_budget_gate(world):
    # first video fits 0.62: 0.35 + 0.20; the check fits too: 0.35 + 0.05 + 0.20; a second video does not
    w = world(verdicts={"s1": [BAD]})
    state = w.runner.run(saved(w, cap=0.62).id)
    assert state.status == "needs_budget" and state.scene_attempts == {"s1": 1}
    assert len(w.fal.of("reels_video")) == 1
    assert state.steps["s1/step/0"].status == "pending" and state.steps["s1/step/0"].attempts == 0


def test_scene_out_of_attempts_is_not_paid_for_again_on_resume(world):
    w = world(verdicts={"s1": [BAD] * 3})
    failed = w.go()
    videos, checks = len(w.fal.of("reels_video")), len(w.scene_checks)
    state = w.runner.resume(failed.id, cap_usd=9.0)
    assert state.status == "failed" and "s1" in state.error
    assert len(w.fal.of("reels_video")) == videos and len(w.scene_checks) == checks


def test_stopped_regeneration_continues_without_losing_its_count(world):
    w = world(verdicts={"s1": [BAD, BAD, GOOD]})
    stopped = w.runner.run(saved(w, cap=0.62).id)
    assert stopped.status == "needs_budget" and stopped.scene_attempts == {"s1": 1}
    state = w.runner.resume(stopped.id, cap_usd=9.0)
    assert state.status == "done", state.error
    assert state.scene_attempts == {"s1": 2} and len(w.fal.of("reels_video")) == 3


# Technical failures


def test_technical_error_retries_twice_then_fallback(world):
    w = world()
    w.fal.video_failures = [GatewayError("boom")] * 3
    state = w.go(extra_tools=backed_up())
    assert state.status == "done", state.error
    assert w.fal.endpoints() == ["fal-ai/kling_i2v"] * 3 + ["fal-ai/backup_i2v"]
    assert w.fal.of("reels_video")[-1]["usd"] == pytest.approx(0.25)
    assert state.steps["s1/step/0"].tool == "backup_i2v" and state.steps["s1/step/0"].attempts == 4


def test_retry_succeeds_on_the_same_tool(world):
    w = world()
    w.fal.video_failures = [GatewayError("boom"), None]
    state = w.go()
    assert state.status == "done" and w.fal.ops() == ["run", "run"]


def test_fallback_gets_the_same_retries_once_and_is_not_chained(world):
    w = world()
    backup = ToolEntry(name="backup_i2v", endpoint="fal-ai/backup_i2v", provider="fal", unit="per_second", usd=0.05,
                       verified_on="2026-11-08", fallback="kling_i2v")
    w.fal.video_failures = [GatewayError("boom")] * 20
    state = w.go(extra_tools=[backed_up()[0], backup, TOOLS[-1]])
    assert state.status == "failed" and "s1/step/0" in state.error and "boom" in state.error
    assert w.fal.endpoints() == ["fal-ai/kling_i2v"] * 3 + ["fal-ai/backup_i2v"] * 3


@pytest.mark.parametrize("fallback", ["no_such_tool", "unverified_tool", "elevenlabs_tts"])
def test_fallback_that_cannot_run_is_not_used(world, fallback, monkeypatch):
    from keira.reels import catalog

    monkeypatch.setattr(catalog, "BASE_TOOLS", [*catalog.BASE_TOOLS, tool("unverified_tool", verified="")])
    w = world()
    w.fal.video_failures = [GatewayError("boom")] * 20
    state = w.go(extra_tools=backed_up(fallback=fallback))
    assert state.status == "failed" and len(w.fal.of("reels_video")) == 3


def test_every_retry_passes_the_budget_gate(world):
    # first try: 0.35 + 0.20 fits 0.6; after a failure booked at 0.10 the retry would pass it
    w = world()
    w.fal.video_failures = [GatewayError("boom")] * 3
    w.fal.charge_on_failure = 0.10
    state = w.runner.run(saved(w, cap=0.6).id)
    assert state.status == "needs_budget" and len(w.fal.of("reels_video")) == 1


def test_failure_names_the_step(world):
    w = world()
    w.fal.video_failures = [GatewayError("model exploded")] * 3
    state = w.go()
    assert state.status == "failed" and "s1/step/0" in state.error and "model exploded" in state.error
    assert state.steps["s1/step/0"].status == "failed" and state.steps["s1/step/0"].attempts == 3
    assert load_state(w.data_dir, state.id).error == state.error


def test_failed_resume_sends_a_new_request_on_the_same_tool(world):
    w = world()
    w.fal.resume_failures = [GatewayError("fal job failed: x")]
    state = w.runner.run(mid_kling(w, tools=backed_up(), tool_name="backup_i2v").id)
    assert state.status == "done"
    assert w.fal.ops() == ["resume", "run"] and set(w.fal.endpoints()) == {"fal-ai/backup_i2v"}


def test_nsfw_output_is_not_paid_for_again(world):
    w = world()
    w.fal.video_result = {"video": {"url": "https://fal/v.mp4"}, "has_nsfw_concepts": [True]}
    state = w.go(extra_tools=backed_up())
    assert state.status == "failed" and "nsfw" in state.error and len(w.fal.of("reels_video")) == 1


def test_voice_error_retries_twice(world):
    w = world(make_plan(video_scene(line="hi")), voice_failures=[VoiceError("502"), VoiceError("502")])
    state = w.go()
    assert state.status == "done" and len(w.voice.calls) == 3


def test_voice_that_keeps_failing_names_the_step(world):
    w = world(make_plan(video_scene(line="hi")), voice_failures=[VoiceError("502")] * 9)
    state = w.go()
    assert state.status == "failed" and "s1/voice" in state.error and "502" in state.error
    assert len(w.voice.calls) == 3 and not w.fal.of("reels_video")


def test_keyframe_error_is_retried_without_using_up_its_quality_attempts(world):
    w = world()
    w.fal.keyframe_failures = [GatewayError("boom"), GatewayError("boom")]
    state = w.go()
    assert state.status == "done", state.error
    assert w.fal.ops("reels_keyframe") == ["run"] * 3
    assert state.steps["s1/keyframe/0"].attempts == 1


def test_nsfw_keyframe_is_not_paid_for_again(world):
    w = world()
    w.fal.keyframe_failures = [fal_gateway.NsfwRefused("nsfw")]
    state = w.go()
    assert state.status == "failed" and "nsfw" in state.error and len(w.fal.of("reels_keyframe")) == 1


def test_keyframe_that_keeps_erroring_names_the_step(world):
    w = world()
    w.fal.keyframe_failures = [GatewayError("boom")] * 9
    state = w.go()
    assert state.status == "failed" and "s1/keyframe/0" in state.error
    assert len(w.fal.of("reels_keyframe")) == 3 and not w.fal.of("reels_video")


# Unknown outcomes


def test_unknown_outcome_is_counted_and_not_blindly_retried(world):
    w = world()
    state = saved(w)
    unknown = GatewayUnknownOutcome("outcome unknown", "fake-req-1")
    w.fal.video_failures = [unknown]
    w.fal.resume_failures = [unknown, unknown]
    stopped = w.runner.run(state.id)
    assert stopped.status == "failed" and "s1/step/0" in stopped.error
    assert w.fal.ops() == ["run", "resume"]
    record = stopped.steps["s1/step/0"]
    assert record.status == "submitted" and record.request_id == "fake-req-1"
    assert spent_for(w.ledger, state.id) == pytest.approx(0.35)
    assert w.runner.run(state.id).status == "failed"  # the next run tries that id again, once
    assert w.fal.ops() == ["run", "resume", "resume"]
    assert spent_for(w.ledger, state.id) == pytest.approx(0.35)


def test_unknown_outcome_is_settled_by_one_resume(world):
    w = world()
    w.fal.video_failures = [GatewayUnknownOutcome("outcome unknown", "fake-req-1")]
    state = w.runner.run(saved(w).id)
    assert state.status == "done" and w.fal.ops() == ["run", "resume"]
    assert w.fal.of("reels_video")[1]["request_id"] == "fake-req-1"


def test_unknown_outcome_is_resumed_with_the_id_the_error_names(world):
    w = world()
    w.fal.video_failures = [GatewayUnknownOutcome("outcome unknown", "req-from-error")]
    state = w.runner.run(saved(w).id)
    assert state.status == "done" and w.fal.of("reels_video")[1]["request_id"] == "req-from-error"


def test_unknown_outcome_that_turns_out_failed_is_a_technical_failure(world):
    w = world()
    w.fal.video_failures = [GatewayUnknownOutcome("outcome unknown", "fake-req-1")]
    w.fal.resume_failures = [GatewayError("fal job failed: x")]
    state = w.runner.run(saved(w).id)
    assert state.status == "done" and w.fal.ops() == ["run", "resume", "run"]


def test_unknown_outcome_on_a_keyframe_is_resumed_not_rerun(world):
    w = world()
    w.fal.keyframe_failures = [GatewayUnknownOutcome("outcome unknown", "kf-1")]
    state = w.go()
    assert state.status == "done", state.error
    assert w.fal.ops("reels_keyframe") == ["run", "resume"]
    assert w.fal.of("reels_keyframe")[1]["request_id"] == "kf-1"


# Resume with a new cap


def test_resume_with_higher_cap_continues(world):
    w = world()
    stopped = w.go(cap=0.56)
    assert stopped.status == "needs_budget"
    state = w.runner.resume(stopped.id, cap_usd=5.0)
    assert state.status == "done" and state.cap_usd == 5.0 and state.error is None
    assert w.fal.kinds() == ["reels_keyframe", "reels_video"]
    assert load_state(w.data_dir, state.id).cap_usd == 5.0


def test_resume_of_a_failed_reel_runs_only_what_is_left(world):
    w = world()
    w.fal.video_failures = [GatewayError("boom")] * 3
    failed = w.go()
    assert failed.status == "failed"
    state = w.runner.resume(failed.id, cap_usd=REEL_CAP_USD)
    assert state.status == "done"
    assert w.fal.kinds() == ["reels_keyframe"] + ["reels_video"] * 4


@pytest.mark.parametrize("cap", [0.5, 1.0])
def test_resume_with_lower_cap_than_spent_refused(world, cap):
    w = world()
    state = saved(w, status="needs_budget", cap=2.0)
    _append(w.ledger, {"reel_id": state.id, "kind": "reels_video", "usd": 1.0})
    with pytest.raises(ValueError):
        w.runner.resume(state.id, cap_usd=cap)
    assert load_state(w.data_dir, state.id).cap_usd == 2.0 and not w.fal.priced_calls


def test_resume_of_unknown_reel_raises_key_error(world):
    with pytest.raises(KeyError):
        world().runner.resume("r20261108-abcdef", cap_usd=5.0)


@pytest.mark.parametrize("status", [*UNFINISHED, "done"])
def test_resume_applies_only_to_stopped_reels(world, status):
    w = world()
    state = saved(w, status=status)
    with pytest.raises(ValueError):
        w.runner.resume(state.id, cap_usd=5.0)
    assert not w.fal.priced_calls


# Redo


def _done_two_scenes(w) -> ReelState:
    state = w.go(cap=3.0)
    assert state.status == "done", state.error
    return state


def _prompted():
    return [Step(tool="kling_i2v", inputs={"image_url": "$keyframe:0", "prompt": "spin"})]


def _two_scene_plan():
    return make_plan(video_scene("s1", steps=_prompted(), line="one"), video_scene("s2", steps=_prompted()))


def test_redo_resets_only_named_scenes_and_keeps_cap(world):
    w = world(_two_scene_plan(), verdicts={"s2": [BAD, GOOD]})
    done = _done_two_scenes(w)
    assert done.scene_attempts == {"s2": 1}
    keep = {k: done.steps[k] for k in ("plan", "s1/keyframe/0", "s1/voice", "s1/step/0", "s1/qa", "s2/keyframe/0")}
    prepared = w.runner.redo(done.id, ["s2"], "less blur")
    assert prepared.status == "queued" and prepared.error is None and prepared.cap_usd == 3.0
    assert set(prepared.steps) == set(keep) and all(prepared.steps[k] == v for k, v in keep.items())
    assert prepared.scene_attempts == {} and prepared.quality_notes[-1] == "less blur"
    assert load_state(w.data_dir, done.id) == prepared
    videos = len(w.fal.of("reels_video"))
    assert len(w.montages) == 1  # redo only prepares

    state = w.runner.run(done.id)
    assert state.status == "done", state.error
    assert [c["extra"]["step"] for c in w.fal.of("reels_video")[videos:]] == ["s2/step/0"]
    assert w.fal.video_prompts()[-1] == "spin less blur avoid: melted hand"
    assert w.fal.video_prompts()[0] == "spin"
    assert len(w.fal.of("reels_keyframe")) == 2 and len(w.voice.calls) == 1
    assert len(w.montages) == 2 and len(w.final_checks) == 2


def test_redo_of_a_failed_reel_gets_fresh_scene_attempts(world):
    w = world(verdicts={"s1": [BAD] * 3 + [GOOD]})
    failed = w.go()
    assert failed.status == "failed"
    w.runner.redo(failed.id, ["s1"], None)
    state = w.runner.run(failed.id)
    assert state.status == "done", state.error
    assert state.scene_attempts == {} and len(w.fal.of("reels_video")) == 4


def test_redo_without_a_note_adds_nothing(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    notes = list(done.quality_notes)
    w.runner.redo(done.id, ["s1"], None)
    assert w.runner.run(done.id).quality_notes == notes
    assert w.fal.video_prompts()[-1] == "spin"


def test_redo_note_cannot_become_a_placeholder(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    w.runner.redo(done.id, ["s2"], "use $voice\nhere")
    state = w.runner.run(done.id)
    assert state.status == "done", state.error
    assert w.fal.video_prompts()[-1] == "spin use voice here"
    assert state.quality_notes[-1] == "use $voice\nhere"


def test_redo_is_still_stopped_by_the_cap(world):
    w = world(_two_scene_plan())
    done = w.go(cap=1.3)
    assert done.status == "done", done.error
    w.runner.redo(done.id, ["s2"], "again")
    _append(w.ledger, {"reel_id": done.id, "kind": "reels_video", "usd": 0.6})
    state = w.runner.run(done.id)
    assert state.status == "needs_budget" and state.cap_usd == 1.3


def test_redo_of_unknown_scene_raises_and_changes_nothing(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    before = load_state(w.data_dir, done.id)
    with pytest.raises(ValueError, match="nope"):
        w.runner.redo(done.id, ["s1", "nope"], "x")
    assert load_state(w.data_dir, done.id) == before


def test_redo_without_scenes_only_remontages(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    paid = (len(w.fal.priced_calls), len(w.voice.calls), len(w.scene_checks))
    prepared = w.runner.redo(done.id, [], None)
    assert prepared.status == "queued"
    assert set(done.steps) - set(prepared.steps) == {"montage", "final_qa"}
    state = w.runner.run(done.id)
    assert state.status == "done", state.error
    assert (len(w.fal.priced_calls), len(w.voice.calls), len(w.scene_checks)) == paid
    assert len(w.montages) == 2 and len(w.final_checks) == 2


def test_redo_without_scenes_is_refused_while_a_scene_is_unfinished(world):
    w = world(verdicts={"s1": [BAD] * 3})
    failed = w.go()
    assert failed.status == "failed"
    before = load_state(w.data_dir, failed.id)
    with pytest.raises(ValueError, match="s1"):
        w.runner.redo(failed.id, [], None)
    assert load_state(w.data_dir, failed.id) == before


def test_redo_before_a_plan_exists_is_refused(world):
    w = world()
    state = w.runner.start(ReelRequest(brief="b", extra_tools=TOOLS))
    state.status = "failed"
    save_state(w.data_dir, state)
    with pytest.raises(ValueError):
        w.runner.redo(state.id, ["s1"], "x")


def test_redo_of_unknown_reel_raises_key_error(world):
    with pytest.raises(KeyError):
        world().runner.redo("r20261108-abcdef", ["s1"], None)


@pytest.mark.parametrize("status", [*UNFINISHED, "needs_budget"])
def test_redo_applies_only_to_finished_reels(world, status):
    w = world()
    state = saved(w, status=status)
    with pytest.raises(ValueError):
        w.runner.redo(state.id, ["s1"], None)


# Startup


@pytest.mark.parametrize("status", UNFINISHED)
def test_unfinished_reels_are_resumed(world, status):
    w = world()
    state = saved(w, status=status)
    assert w.runner.resume_unfinished() == [state.id]
    assert load_state(w.data_dir, state.id).status == "done"


@pytest.mark.parametrize("status", ["needs_budget", "failed", "done"])
def test_needs_budget_jobs_are_not_auto_resumed(world, status):
    w = world()
    state = saved(w, status=status)
    assert w.runner.resume_unfinished() == []
    assert load_state(w.data_dir, state.id).status == status and not w.fal.priced_calls


def test_corrupt_state_is_skipped_on_startup(world, caplog):
    w = world()
    good = saved(w)
    bad = saved(w, status="queued")
    (w.reel_dir(bad) / "state.json").write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert w.runner.resume_unfinished() == [good.id]
    assert any(bad.id in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


def test_startup_with_no_reels_does_nothing(world):
    assert world().runner.resume_unfinished() == []


def test_folders_without_a_state_are_ignored_on_startup(world):
    w = world()
    (w.data_dir / "reels" / "references").mkdir(parents=True)
    assert w.runner.resume_unfinished() == []


# Fix round 1


def test_keyframe_that_cannot_be_moved_into_place_stays_resumable(world):
    w = world()
    state = saved(w, done_keyframes=False)
    blocked = w.reel_dir(state) / "keyframes" / "0_0.png"
    blocked.mkdir(parents=True)  # the final rename onto a folder raises OSError after the paid render
    stopped = w.runner.run(state.id)
    assert stopped.status == "failed" and "s1/keyframe/0" in stopped.error
    assert stopped.steps["s1/keyframe/0"].status == "submitted"
    assert w.fal.ops("reels_keyframe") == ["run"]
    blocked.rmdir()
    assert w.runner.run(state.id).status == "done"
    assert w.fal.ops("reels_keyframe") == ["run", "resume"]


def test_request_on_a_fallback_no_longer_listed_stays_resumable(world):
    w = world()
    state = mid_kling(w, tool_name="backup_i2v")  # TOOLS has no backup_i2v
    stopped = w.runner.run(state.id)
    assert stopped.status == "failed" and "s1/step/0" in stopped.error and "backup_i2v" in stopped.error
    assert stopped.steps["s1/step/0"].status == "submitted" and not w.fal.of("reels_video")
    stopped.request.extra_tools = backed_up()
    save_state(w.data_dir, stopped)
    assert w.runner.run(state.id).status == "done"
    assert w.fal.ops() == ["resume"]


def test_nsfw_result_of_a_resumed_request_is_marked_failed(world):
    w = world()
    w.fal.video_result = {"video": {"url": "https://fal/v.mp4"}, "has_nsfw_concepts": [True]}
    state = w.runner.run(mid_kling(w).id)
    assert state.status == "failed" and "nsfw" in state.error
    assert state.steps["s1/step/0"].status == "failed" and w.fal.ops() == ["resume"]


def test_definite_failure_of_a_resumed_request_is_marked_failed(world):
    w = world()
    w.fal.resume_failures = [GatewayError("fal job failed: x")]
    w.fal.video_failures = [GatewayError("boom")] * 2
    state = w.runner.run(mid_kling(w).id)
    assert state.status == "failed" and state.steps["s1/step/0"].status == "failed"
    assert w.fal.ops() == ["resume", "run", "run"]


@pytest.mark.parametrize("cap", [float("nan"), float("inf")])
def test_resume_with_a_non_finite_cap_is_refused(world, cap):
    w = world()
    state = saved(w, status="needs_budget", cap=2.0)
    with pytest.raises(ValueError):
        w.runner.resume(state.id, cap_usd=cap)
    assert load_state(w.data_dir, state.id).cap_usd == 2.0 and not w.fal.priced_calls


def test_redo_note_is_capped_in_the_prompt_only(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    note = "n" * 400
    w.runner.redo(done.id, ["s2"], note)
    state = w.runner.run(done.id)
    assert state.status == "done", state.error
    assert w.fal.video_prompts()[-1] == "spin " + "n" * 300
    assert state.quality_notes[-1] == note


@pytest.mark.parametrize(
    "name, inputs, line",
    [
        ("motion_transfer", {"image_url": "$keyframe:0", "video_url": "$reference"}, None),
        ("lipsync", {"video_url": "$keyframe:0", "audio_url": "$voice"}, "hello"),
    ],
)
def test_awaiting_step_is_fetched_at_its_booked_price_without_touching_media(world, name, inputs, line):
    from keira.reels.montage import MontageError

    plan = make_plan(video_scene(line=line, steps=[Step(tool=name, inputs=inputs)]))
    w = world(plan)
    state = saved(w, plan, tools=[*TOOLS, tool("motion_transfer")])
    state.request.reference_video = "https://stock.example/long.mp4"
    with_record(
        w, state, "s1/step/0", status="submitted", request_id="req-9", attempts=1, tool=name, booked_usd=0.21,
    )
    fetched = []
    download = w.fal.download
    w.fal.download = lambda url, dest: (fetched.append(url), download(url, dest))[1]
    w.media_error = MontageError("no probe on a resume")

    w.runner.resume_unfinished()

    (call,) = w.fal.of("reels_video")
    assert call["op"] == "resume" and call["request_id"] == "req-9" and call["usd"] == pytest.approx(0.21)
    assert w.trims == [] and "https://stock.example/long.mp4" not in fetched
    assert load_state(w.data_dir, state.id).status == "done"


# Final review: startup guard


def test_a_boot_is_counted_and_saved_before_the_reel_runs(world):
    w = world()
    state = saved(w)
    seen = []
    original = w.runner.run
    w.runner.run = lambda reel_id: (seen.append(load_state(w.data_dir, reel_id).boot_attempts), original(reel_id))[1]
    assert w.runner.resume_unfinished() == [state.id]
    assert seen == [1] and load_state(w.data_dir, state.id).boot_attempts == 1


def test_a_second_boot_still_runs_the_reel(world):
    w = world()
    state = saved(w)
    state.boot_attempts = 1
    save_state(w.data_dir, state)
    assert w.runner.resume_unfinished() == [state.id]
    final = load_state(w.data_dir, state.id)
    assert final.status == "done" and final.boot_attempts == 2


def test_a_reel_at_two_boots_ends_failed_and_is_not_run(world):
    w = world()
    state = saved(w, done_keyframes=False)
    state.boot_attempts = 2
    save_state(w.data_dir, state)
    assert w.runner.resume_unfinished() == []
    final = load_state(w.data_dir, state.id)
    assert final.status == "failed" and "restart" in final.error and final.boot_attempts == 2
    assert not w.fal.priced_calls


def test_a_reel_stopped_by_boots_can_still_be_resumed_by_hand(world):
    w = world()
    state = saved(w)
    state.boot_attempts = 2
    save_state(w.data_dir, state)
    w.runner.resume_unfinished()
    assert w.runner.resume(state.id, cap_usd=REEL_CAP_USD).status == "done"


def test_resume_can_be_switched_off(world, monkeypatch):
    w = world()
    state = saved(w)
    monkeypatch.setenv("KEIRA_DISABLE_REEL_RESUME", "1")
    assert w.runner.resume_unfinished() == []
    final = load_state(w.data_dir, state.id)
    assert final.status == "producing" and final.boot_attempts == 0 and not w.fal.priced_calls


# Final review: voice not set up


def _voice_in_base(monkeypatch):
    from keira.reels import catalog

    voice = tool("elevenlabs_tts", unit="per_1k_chars", usd=0.30, provider="elevenlabs")
    monkeypatch.setattr(catalog, "BASE_TOOLS", [*catalog.BASE_TOOLS, voice])


def test_a_line_fails_planning_before_spending_when_the_voice_is_not_set_up(world, monkeypatch):
    _voice_in_base(monkeypatch)
    w = world(make_plan(video_scene(line="hi")))
    w.runner.voice_ready = False
    state = w.go(extra_tools=[tool("kling_i2v")])
    assert state.status == "failed" and "elevenlabs_tts" in state.error
    assert not w.fal.priced_calls and not w.voice.calls and len(w.claude.calls) == 2  # the plan got its retry


def test_a_silent_plan_runs_when_the_voice_is_not_set_up(world, monkeypatch):
    _voice_in_base(monkeypatch)
    w = world()
    w.runner.voice_ready = False
    assert w.go(extra_tools=[tool("kling_i2v")]).status == "done"


def test_a_line_runs_when_the_voice_is_set_up(world, monkeypatch):
    _voice_in_base(monkeypatch)
    w = world(make_plan(video_scene(line="hi")))
    state = w.go(extra_tools=[tool("kling_i2v")])
    assert state.status == "done", state.error
    assert len(w.voice.calls) == 1


# Final review: redo with new keyframes


def _keyframe_prompts(w):
    return [c["arguments"]["prompt"] for c in w.fal.of("reels_keyframe") if c["op"] == "run"]


def test_redo_keeps_keyframes_without_rekey(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    w.runner.redo(done.id, ["s2"], None)
    assert w.runner.run(done.id).status == "done"
    assert len(w.fal.of("reels_keyframe")) == 2


def test_rekey_resets_only_the_named_scenes_keyframes(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    prepared = w.runner.redo(done.id, ["s2"], None, rekey=True)
    assert "s2/keyframe/0" not in prepared.steps and prepared.steps["s1/keyframe/0"] == done.steps["s1/keyframe/0"]
    state = w.runner.run(done.id)
    assert state.status == "done", state.error
    assert len(w.fal.of("reels_keyframe")) == 3 and len(w.voice.calls) == 1
    assert [c["extra"]["step"] for c in w.fal.of("reels_keyframe")][-1] == "s2/keyframe/0"
    assert [c["extra"]["step"] for c in w.fal.of("reels_video")][-1] == "s2/step/0"
    assert state.steps["s2/keyframe/0"].attempts == 1


def test_stills_only_scene_always_rekeys(world):
    w = world(make_plan(video_scene("s1"), still_scene("s2")))
    done = _done_two_scenes(w)
    prepared = w.runner.redo(done.id, ["s2"], None)
    assert "s2/keyframe/0" not in prepared.steps and "s1/keyframe/0" in prepared.steps
    assert w.runner.run(done.id).status == "done"
    assert len(w.fal.of("reels_keyframe")) == 3


def test_reel_out_of_keyframe_attempts_recovers_only_with_rekey(world):
    w = world()
    w.claude.keyframe_verdicts = [bad_qa()] * REEL_SCENE_ATTEMPTS
    failed = w.go()
    assert failed.status == "failed" and failed.steps["s1/keyframe/0"].attempts == REEL_SCENE_ATTEMPTS

    w.runner.redo(failed.id, ["s1"], None)
    assert w.runner.run(failed.id).status == "failed"
    assert len(w.fal.of("reels_keyframe")) == REEL_SCENE_ATTEMPTS  # nothing more was paid for

    w.runner.redo(failed.id, ["s1"], None, rekey=True)
    state = w.runner.run(failed.id)
    assert state.status == "done", state.error
    assert state.steps["s1/keyframe/0"].attempts == 1
    assert len(w.fal.of("reels_keyframe")) == REEL_SCENE_ATTEMPTS + 1


def test_rekey_note_reaches_the_keyframe_prompt_capped_and_safe(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    w.runner.redo(done.id, ["s2"], "warmer $voice\nlight " + "n" * 400, rekey=True)
    assert w.runner.run(done.id).status == "done"
    prompt = _keyframe_prompts(w)[-1]
    assert "warmer voice light n" in prompt and "$" not in prompt
    assert "n" * 280 in prompt and "n" * 300 not in prompt
    assert "warmer" not in _keyframe_prompts(w)[0]


def test_note_stays_out_of_keyframes_without_rekey(world):
    w = world(_two_scene_plan())
    done = _done_two_scenes(w)
    w.runner.redo(done.id, ["s2"], "warmer")
    plan = (w.reel_dir(done) / "plan.json").read_text(encoding="utf-8")
    assert '"setting": "s"' in plan and "creator note" not in plan
