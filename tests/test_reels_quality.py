import base64
import json
import subprocess
from pathlib import Path

import pytest

from keira.character import Scene
from keira.claude_gateway import ClaudeError
from keira.content import QAResult
from keira.reels.models import PlannedScene, ReelPlan, Sound
from keira.reels.quality import SceneVerdict, check_final, check_keyframe, check_scene
from tests.fakes import FakeClaude


def _scene(visible=True) -> Scene:
    return Scene(setting="kitchen", outfit="sweatpants", lighting="warm", framing="medium",
                 expression="smile", keira_visible=visible)


def _planned(visible=True) -> PlannedScene:
    return PlannedScene(id="s1", goal="she flips a pancake", duration_s=5, keyframes=[_scene(visible)], steps=[])


def _plan(speech=False, mode=None) -> ReelPlan:
    scene = _planned()
    if speech:
        scene.line = "good morning"
    return ReelPlan(concept="pancake morning", trend_mechanic="flip",
                    sound=Sound(mode=mode or ("speech" if speech else "none")), scenes=[scene])


def _files(tmp_path: Path):
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"ref")
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"vid")
    return ref, clip


def _ffprobe_json(width=1080, height=1920, fps="30/1", duration="10.0", audio=False):
    streams = [{"codec_type": "video", "width": width, "height": height, "r_frame_rate": fps}]
    if audio:
        streams.append({"codec_type": "audio"})
    return json.dumps({"streams": streams, "format": {"duration": duration}})


class FakeRun:
    def __init__(self, probe_out=None, black_stderr="", fail_frames=False):
        self.probe_out = probe_out or _ffprobe_json()
        self.black_stderr = black_stderr
        self.fail_frames = fail_frames
        self.calls: list[list[str]] = []
        self.timeouts: list = []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        self.timeouts.append(kw.get("timeout"))
        if argv[0] == "ffprobe":
            if "-show_streams" in argv:
                return subprocess.CompletedProcess(argv, 0, self.probe_out, "")
            return subprocess.CompletedProcess(argv, 0, "10.0\n", "")
        if "-an" in argv:
            return subprocess.CompletedProcess(argv, 0, "", self.black_stderr)
        if self.fail_frames:
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        Path(argv[-1]).write_bytes(b"jpg")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _ok() -> SceneVerdict:
    return SceneVerdict(passed=True, issues=[])


def _texts(call) -> str:
    return " ".join(b.get("text", "") for b in call["content"] if b["type"] == "text")


def test_scene_check_sends_reference_and_frames(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([_ok()])
    verdict = check_scene(claude, ref, clip, _planned(), tmp_path / "w", reel_id="r1", run=FakeRun())
    assert verdict.passed
    call = claude.calls[0]
    images = [b for b in call["content"] if b["type"] == "image"]
    assert len(images) == 6
    assert images[0]["source"]["data"] == base64.standard_b64encode(b"ref").decode()
    assert images[1]["source"]["data"] == base64.standard_b64encode(b"jpg").decode()
    assert call["schema"] is SceneVerdict


def test_scene_prompt_covers_face_hands_and_goal(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([_ok()])
    check_scene(claude, ref, clip, _planned(), tmp_path / "w", reel_id="r1", run=FakeRun())
    call = claude.calls[0]
    text = (call["system"] + " " + _texts(call)).lower()
    for word in ("beauty mark", "left cheek", "hands", "warp", "lettering", "motion", "she flips a pancake"):
        assert word in text


def test_scene_face_check_skipped_when_keira_not_visible(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([_ok()])
    check_scene(claude, ref, clip, _planned(visible=False), tmp_path / "w", reel_id="r1", run=FakeRun())
    assert "skip the face check" in _texts(claude.calls[0]).lower()


def test_scene_still_image_passes_without_claude(tmp_path):
    ref, _ = _files(tmp_path)
    still = tmp_path / "still.png"
    still.write_bytes(b"x")
    claude = FakeClaude([])
    verdict = check_scene(claude, ref, still, _planned(), tmp_path / "w", reel_id="r1")
    assert verdict == SceneVerdict(passed=True, issues=[])
    assert claude.calls == []


def test_scene_frame_failure_is_a_failed_verdict(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])
    verdict = check_scene(claude, ref, clip, _planned(), tmp_path / "w", reel_id="r1", run=FakeRun(fail_frames=True))
    assert not verdict.passed
    assert "frame" in verdict.issues[0].lower()
    assert claude.calls == []


def test_final_wrong_resolution_fails_without_paying(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])
    run = FakeRun(probe_out=_ffprobe_json(width=720, height=1280))
    verdict = check_final(claude, ref, clip, _plan(), tmp_path / "w", reel_id="r1", run=run)
    assert not verdict.passed
    assert any("1080x1920" in i for i in verdict.issues)
    assert claude.calls == []


def test_final_wrong_fps_fails(tmp_path):
    ref, clip = _files(tmp_path)
    verdict = check_final(FakeClaude([]), ref, clip, _plan(), tmp_path / "w", reel_id="r1",
                          run=FakeRun(probe_out=_ffprobe_json(fps="24/1")))
    assert not verdict.passed and any("fps" in i for i in verdict.issues)


def test_final_too_long_fails(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])
    verdict = check_final(claude, ref, clip, _plan(), tmp_path / "w", reel_id="r1",
                          run=FakeRun(probe_out=_ffprobe_json(duration="65.5")))
    assert not verdict.passed and any("long" in i for i in verdict.issues)
    assert claude.calls == []


def test_final_voiced_plan_needs_audio(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])
    verdict = check_final(claude, ref, clip, _plan(speech=True), tmp_path / "w", reel_id="r1", run=FakeRun())
    assert not verdict.passed and any("audio" in i for i in verdict.issues)
    assert claude.calls == []


def test_final_black_video_fails(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])
    run = FakeRun(black_stderr="[blackdetect @ 0x1] black_start:2 black_end:3 black_duration:1")
    verdict = check_final(claude, ref, clip, _plan(), tmp_path / "w", reel_id="r1", run=run)
    assert not verdict.passed and any("black" in i for i in verdict.issues)
    assert claude.calls == []
    black = [c for c in run.calls if any("blackdetect" in a for a in c)][0]
    assert "d=0.5" in " ".join(black) and "pix_th=0.10" in " ".join(black)
    assert 120 in run.timeouts


def test_final_good_video_goes_to_claude_with_eight_frames(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([_ok()])
    verdict = check_final(claude, ref, clip, _plan(speech=True), tmp_path / "w", reel_id="r1",
                          run=FakeRun(probe_out=_ffprobe_json(audio=True)))
    assert verdict.passed
    call = claude.calls[0]
    assert len([b for b in call["content"] if b["type"] == "image"]) == 9  # reference + 8 frames
    assert call["effort"] == "medium" and call["schema"] is SceneVerdict
    assert "pancake morning" in _texts(call)


def test_claude_unavailable_is_not_a_pass(tmp_path):
    ref, clip = _files(tmp_path)
    with pytest.raises(ClaudeError):
        check_scene(FakeClaude([ClaudeError("down")]), ref, clip, _planned(), tmp_path / "w", reel_id="r1",
                    run=FakeRun())
    with pytest.raises(ClaudeError):
        check_final(FakeClaude([ClaudeError("down")]), ref, clip, _plan(), tmp_path / "w", reel_id="r1",
                    run=FakeRun())


def test_ledger_kind_and_reel_id(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([QAResult(passed=True, same_person=True, beauty_mark="not_visible"), _ok(), _ok()])
    kf = tmp_path / "kf.png"
    kf.write_bytes(b"kf")
    check_keyframe(claude, ref, kf, _scene(), reel_id="r9")
    check_scene(claude, ref, clip, _planned(), tmp_path / "w", reel_id="r9", run=FakeRun())
    check_final(claude, ref, clip, _plan(), tmp_path / "w2", reel_id="r9", run=FakeRun())
    assert [c["kind"] for c in claude.calls] == ["reels_qa"] * 3
    assert [c["extra"] for c in claude.calls] == [{"reel_id": "r9"}] * 3


def test_final_trend_sound_without_lines_needs_no_audio(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([_ok()])
    verdict = check_final(claude, ref, clip, _plan(mode="trend_sound"), tmp_path / "w", reel_id="r1", run=FakeRun())
    assert verdict.passed
    assert len(claude.calls) == 1


def test_final_blackdetect_failure_is_a_failed_verdict(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])

    def failing(argv, **kw):
        if "-an" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        return FakeRun()(argv, **kw)

    verdict = check_final(claude, ref, clip, _plan(), tmp_path / "w", reel_id="r1", run=failing)
    assert not verdict.passed and "black" in verdict.issues[0]
    assert claude.calls == []


def test_final_blackdetect_timeout_is_a_failed_verdict(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])

    def slow(argv, **kw):
        if "-an" in argv:
            raise subprocess.TimeoutExpired(argv, 120)
        return FakeRun()(argv, **kw)

    verdict = check_final(claude, ref, clip, _plan(), tmp_path / "w", reel_id="r1", run=slow)
    assert not verdict.passed and "black" in verdict.issues[0]
    assert claude.calls == []


def test_final_probe_failure_is_a_failed_verdict(tmp_path):
    ref, clip = _files(tmp_path)
    claude = FakeClaude([])

    def broken(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "no such file")

    verdict = check_final(claude, ref, clip, _plan(), tmp_path / "w", reel_id="r1", run=broken)
    assert not verdict.passed and "could not read" in verdict.issues[0]
    assert claude.calls == []


def test_scene_prompt_allows_background_signs_but_not_caption_text():
    from keira.reels.quality import FINAL_SYSTEM, SCENE_SYSTEM

    assert "neon signs" in SCENE_SYSTEM and "caption-like text" in SCENE_SYSTEM
    assert "any text, letters, logos or captions anywhere in the clip is a failure" not in SCENE_SYSTEM
    assert "brand visible" in SCENE_SYSTEM and "Signs and other writing that belong to the scene are fine" in FINAL_SYSTEM
