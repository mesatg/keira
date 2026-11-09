import json
import logging
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest
from fakes import FakeWhatsApp
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

from keira import jobs
from keira.app import create_app
from keira.budget import BudgetGuard
from keira.config import Settings
from keira.reels.catalog import BASE_TOOLS
from keira.reels.models import Edit, ReelRequest, StepRecord
from keira.reels.montage_check import montage_check
from keira.reels.produce import ReelRunner, RefusedByBudget, load_state, save_state

ADMIN = {"Authorization": "Bearer adm"}
GOOD_ID = "r20261108-abc123"
IDEA = SimpleNamespace(id="i1", analysis=object())


class Runner(ReelRunner):
    """The real runner with its long, paid run replaced by a record."""

    def __init__(self, data_dir: Path, *, refuse=False):
        super().__init__(
            data_dir, None, None, None, BudgetGuard(Path(data_dir) / "ledger.jsonl"), None, None,
            Path(data_dir) / "ref.png", self._idea,
        )
        self.refuse = refuse
        self.runs: list[str] = []
        self.unfinished_calls = 0

    @staticmethod
    def _idea(week, idea_id):
        return (IDEA, []) if (week, idea_id) == ("2026-11-08", "i1") else (None, [])

    def start(self, request, *, cap_usd=5.0):
        if self.refuse:
            raise RefusedByBudget("no money")
        return super().start(request, cap_usd=cap_usd)

    def run(self, reel_id):
        self.runs.append(reel_id)
        return load_state(self.data_dir, reel_id)


@pytest.fixture
def world(tmp_path):
    runner = Runner(tmp_path)
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    app = create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None, reels=runner)
    return SimpleNamespace(client=TestClient(app), runner=runner, data_dir=tmp_path, app=app)


@pytest.fixture
def busy():
    lock = jobs._LOCKS["reels"]
    lock.acquire()
    yield
    lock.release()


def post_produce(world, **body):
    return world.client.post("/admin/reels/produce", json=body, headers=ADMIN)


def stored(world, status="done", **fields):
    state = world.runner.start(ReelRequest(brief="b"))
    state.status = status
    for name, value in fields.items():
        setattr(state, name, value)
    save_state(world.data_dir, state)
    return state


@pytest.mark.parametrize(
    "method, path",
    [
        ("post", "/admin/reels/produce"),
        ("get", f"/admin/reels/{GOOD_ID}"),
        ("get", f"/admin/reels/{GOOD_ID}/video"),
        ("post", f"/admin/reels/{GOOD_ID}/resume"),
        ("post", f"/admin/reels/{GOOD_ID}/redo"),
        ("post", "/admin/reels/montage-check"),
    ],
)
def test_all_reel_routes_require_admin(world, method, path):
    assert getattr(world.client, method)(path).status_code == 403


# --- produce


@pytest.mark.parametrize("body", [{}, {"note": "x"}, {"brief": "   "}, {"idea_id": "i1"}, {"week": "2026-11-08"}])
def test_produce_needs_idea_or_brief(world, body):
    assert post_produce(world, **body).status_code == 400
    assert world.runner.runs == []


def test_produce_idea_without_week_is_refused_even_with_a_brief(world):
    assert post_produce(world, idea_id="i1", brief="b").status_code == 400


def test_produce_unknown_idea_404(world):
    assert post_produce(world, week="2026-11-08", idea_id="nope").status_code == 404


def test_produce_runs_in_the_background_under_the_reels_lock(world):
    seen = []
    original = world.runner.run
    world.runner.run = lambda reel_id: (seen.append(jobs.is_running("reels")), original(reel_id))[1]
    body = post_produce(world, week="2026-11-08", idea_id="i1", note="n", cap_usd=3.5).json()
    assert body["ok"] is True and world.runner.runs == [body["reel_id"]] and seen == [True]
    state = load_state(world.data_dir, body["reel_id"])
    assert state.cap_usd == 3.5 and state.request.idea_id == "i1" and state.request.note == "n"
    assert jobs.is_running("reels") is False


def test_produce_from_a_brief_uses_the_default_cap(world):
    body = post_produce(world, brief="b").json()
    assert load_state(world.data_dir, body["reel_id"]).cap_usd == 5.0


def test_produce_while_busy_409(world, busy):
    assert post_produce(world, brief="b").status_code == 409
    assert not (world.data_dir / "reels").exists()


def test_second_request_before_the_first_job_starts_is_refused(world, monkeypatch):
    """Nothing is left queued (and paid for at the next restart) when two requests arrive together."""
    captured = []
    monkeypatch.setattr(BackgroundTasks, "add_task", lambda self, func, *a, **k: captured.append((func, a, k)))
    assert post_produce(world, brief="b").status_code == 200
    assert post_produce(world, brief="c").status_code == 409
    monkeypatch.undo()
    func, args, kwargs = captured[0]
    func(*args, **kwargs)  # the first job runs and gives the slot back
    assert post_produce(world, brief="d").status_code == 200


def test_produce_over_monthly_budget_reports_reason(tmp_path):
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    runner = Runner(tmp_path, refuse=True)
    client = TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None, reels=runner))
    response = client.post("/admin/reels/produce", json={"brief": "b"}, headers=ADMIN)
    assert response.json() == {"ok": False, "reason": "budget"}
    assert runner.runs == [] and jobs.is_running("reels") is False


def test_budget_refusal_frees_the_slot_for_the_next_request(tmp_path):
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    runner = Runner(tmp_path, refuse=True)
    client = TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None, reels=runner))
    client.post("/admin/reels/produce", json={"brief": "b"}, headers=ADMIN)
    runner.refuse = False
    assert client.post("/admin/reels/produce", json={"brief": "b"}, headers=ADMIN).json()["ok"] is True


@pytest.mark.parametrize("cap", [0, -1])
def test_produce_rejects_a_cap_that_is_not_positive(world, cap):
    assert post_produce(world, brief="b", cap_usd=cap).status_code == 422


def test_produce_refuses_a_cap_above_the_default(world):
    assert post_produce(world, brief="b", cap_usd=5.01).status_code == 400
    assert world.runner.runs == []


def test_status_redacts_the_query_of_https_sources(world):
    request = ReelRequest(
        brief="b", reference_video="https://x.example/a.mp4?token=s3cret", sound_guide="https://x.example/b.mp3?sig=s3cret"
    )
    state = stored(world, request=request)
    response = world.client.get(f"/admin/reels/{state.id}", headers=ADMIN)
    body = response.json()
    assert "s3cret" not in response.text
    assert body["request"]["reference_video"] == "https://x.example/a.mp4"


@pytest.mark.parametrize("field", ["reference_video", "sound_guide"])
@pytest.mark.parametrize(
    "value", ["../secret.mp4", "a/b.mp4", "a\\b.mp4", "..", "http://x.example/a.mp4", "C:evil.mp4", "missing.mp4", "https://", "https://[bad/a.mp4", "a" * 5000]
)
def test_produce_rejects_unsafe_reference(world, field, value):
    assert post_produce(world, brief="b", **{field: value}).status_code == 400
    assert world.runner.runs == []


def test_produce_accepts_https_or_a_file_in_references(world):
    folder = world.data_dir / "reels" / "references"
    folder.mkdir(parents=True)
    (folder / "dans 1.mp4").write_bytes(b"x")
    assert post_produce(world, brief="b", reference_video="https://x.example/a.mp4").json()["ok"] is True
    assert post_produce(world, brief="b", reference_video="dans 1.mp4").json()["ok"] is True


def test_not_configured_503(tmp_path):
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    client = TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None))
    assert client.post("/admin/reels/produce", json={"brief": "b"}, headers=ADMIN).status_code == 503
    assert client.post(f"/admin/reels/{GOOD_ID}/resume", json={"cap_usd": 9}, headers=ADMIN).status_code == 503
    assert client.post(f"/admin/reels/{GOOD_ID}/redo", json={"scenes": ["a"]}, headers=ADMIN).status_code == 503


# --- status and video


def test_status_shows_steps_and_leaks_no_tokens(world):
    steps = {"a/step/0": StepRecord(key="a/step/0", status="submitted", request_id="fal-secret-id", tool="kling_i2v")}
    state = stored(world, status="producing", steps=steps, quality_notes=["note"])
    row = {"usd": 1.25, "kind": "reels_video", "reel_id": state.id}
    (world.data_dir / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    response = world.client.get(f"/admin/reels/{state.id}", headers=ADMIN)
    body = response.json()
    assert body["status"] == "producing" and body["spent_usd"] == 1.25 and body["quality_notes"] == ["note"]
    assert body["steps"]["a/step/0"]["status"] == "submitted" and body["steps"]["a/step/0"]["tool"] == "kling_i2v"
    assert "fal-secret-id" not in response.text and "request_id" not in response.text and "adm" not in response.text


def test_status_of_unknown_reel_404(world):
    assert world.client.get(f"/admin/reels/{GOOD_ID}", headers=ADMIN).status_code == 404


def test_video_404_until_done(world):
    state = stored(world, status="producing")
    url = f"/admin/reels/{state.id}/video"
    assert world.client.get(url, headers=ADMIN).status_code == 404
    (world.data_dir / "reels" / state.id / "final.mp4").write_bytes(b"movie")
    assert world.client.get(url, headers=ADMIN).status_code == 404  # on disk, but its final check has not run
    state.status = "done"
    save_state(world.data_dir, state)
    response = world.client.get(url, headers=ADMIN)
    assert response.status_code == 200 and response.content == b"movie"
    assert response.headers["content-type"] == "video/mp4"


def test_video_of_a_reel_that_failed_its_final_check_is_served(world):
    steps = {"final_qa": StepRecord(key="final_qa", status="failed")}
    state = stored(world, status="failed", error="failed the check", steps=steps)
    (world.data_dir / "reels" / state.id / "final.mp4").write_bytes(b"movie")
    assert world.client.get(f"/admin/reels/{state.id}/video", headers=ADMIN).status_code == 200


def test_video_of_a_reel_that_failed_elsewhere_is_not_served(world):
    steps = {"final_qa": StepRecord(key="final_qa", status="done"), "a/qa": StepRecord(key="a/qa", status="failed")}
    state = stored(world, status="failed", error="scene failed", steps=steps)
    (world.data_dir / "reels" / state.id / "final.mp4").write_bytes(b"movie")
    assert world.client.get(f"/admin/reels/{state.id}/video", headers=ADMIN).status_code == 404


def test_video_of_a_reel_with_a_failure_and_no_final_check_is_not_served(world):
    state = stored(world, status="failed", error="scene failed")
    (world.data_dir / "reels" / state.id / "final.mp4").write_bytes(b"movie")
    assert world.client.get(f"/admin/reels/{state.id}/video", headers=ADMIN).status_code == 404


@pytest.mark.parametrize("reel_id", ["..%5C..%5Csecret", "%2e%2e", "r2026-abc", "r20261108-ABC123", "r20261108-abc1234"])
@pytest.mark.parametrize("suffix", ["", "/video"])
def test_reel_id_path_traversal_rejected(world, reel_id, suffix):
    (world.data_dir / "state.json").write_text("{}", encoding="utf-8")
    response = world.client.get(f"/admin/reels/{reel_id}{suffix}", headers=ADMIN)
    assert response.status_code == 404


@pytest.mark.parametrize("action, body", [("resume", {"cap_usd": 9}), ("redo", {"scenes": ["a"]})])
def test_bad_reel_id_on_post_routes_404(world, action, body):
    assert world.client.post(f"/admin/reels/r1/{action}", json=body, headers=ADMIN).status_code == 404


# --- resume


def test_resume_runs_stopped_reel_under_the_new_cap(world):
    state = stored(world, status="needs_budget")
    response = world.client.post(f"/admin/reels/{state.id}/resume", json={"cap_usd": 9}, headers=ADMIN)
    assert response.json() == {"ok": True, "reel_id": state.id}
    assert world.runner.runs == [state.id] and load_state(world.data_dir, state.id).cap_usd == 9


def test_resume_unknown_reel_404(world):
    response = world.client.post(f"/admin/reels/{GOOD_ID}/resume", json={"cap_usd": 9}, headers=ADMIN)
    assert response.status_code == 404


@pytest.mark.parametrize("status, cap", [("done", 9), ("producing", 9), ("needs_budget", 0)])
def test_resume_refused_is_400_and_changes_nothing(world, status, cap):
    state = stored(world, status=status)
    response = world.client.post(f"/admin/reels/{state.id}/resume", json={"cap_usd": cap}, headers=ADMIN)
    assert response.status_code == 400
    assert world.runner.runs == [] and load_state(world.data_dir, state.id).cap_usd == 5.0
    assert post_produce(world, brief="b").status_code == 200  # the refusal gave the slot back


def test_resume_while_busy_409(world, busy):
    state = stored(world, status="needs_budget")
    response = world.client.post(f"/admin/reels/{state.id}/resume", json={"cap_usd": 9}, headers=ADMIN)
    assert response.status_code == 409


def test_failure_in_the_background_job_is_logged_and_frees_the_slot(world, caplog):
    def boom(reel_id):
        raise RuntimeError("late")

    world.runner.run = boom
    with caplog.at_level(logging.ERROR):
        assert post_produce(world, brief="b").json()["ok"] is True
    assert "reel job failed" in caplog.text and jobs.is_running("reels") is False
    world.runner.run = lambda reel_id: None
    assert post_produce(world, brief="b").status_code == 200


# --- redo


def _with_plan(world, status="done"):
    state = stored(world, status=status)
    folder = world.data_dir / "reels" / state.id
    plan = {
        "concept": "c", "trend_mechanic": "m", "sound": {"mode": "none"}, "edits": [], "overlays": [],
        "scenes": [{"id": "a", "goal": "g", "duration_s": 3, "keyframes": [], "steps": []}],
    }
    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    state.steps["plan"] = StepRecord(key="plan", status="done", output="plan.json")
    save_state(world.data_dir, state)
    return state


def test_redo_prepares_then_runs_in_the_background(world):
    state = _with_plan(world)
    response = world.client.post(f"/admin/reels/{state.id}/redo", json={"scenes": ["a"], "note": "n"}, headers=ADMIN)
    assert response.json() == {"ok": True, "reel_id": state.id}
    assert world.runner.runs == [state.id]
    saved = load_state(world.data_dir, state.id)
    assert saved.status == "queued" and saved.quality_notes == ["n"]


def test_redo_unknown_scene_400(world):
    state = _with_plan(world)
    response = world.client.post(f"/admin/reels/{state.id}/redo", json={"scenes": ["z"]}, headers=ADMIN)
    assert response.status_code == 400 and world.runner.runs == []


def test_redo_unknown_reel_404(world):
    response = world.client.post(f"/admin/reels/{GOOD_ID}/redo", json={"scenes": ["a"]}, headers=ADMIN)
    assert response.status_code == 404


def test_redo_while_busy_409_and_leaves_the_reel_alone(world, busy):
    state = _with_plan(world)
    response = world.client.post(f"/admin/reels/{state.id}/redo", json={"scenes": ["a"]}, headers=ADMIN)
    assert response.status_code == 409 and load_state(world.data_dir, state.id).status == "done"


# --- startup


def _boot(tmp_path, resume):
    runner = Runner(tmp_path)
    runner.resume_unfinished = resume
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    return create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None, reels=runner)


def test_startup_resumes_unfinished_in_background(tmp_path):
    release, entered, finished = threading.Event(), threading.Event(), threading.Event()
    seen = []

    def resume():
        seen.append(jobs.is_running("reels"))
        entered.set()
        assert release.wait(5)
        finished.set()

    with TestClient(_boot(tmp_path, resume)) as client:  # the app is up while the resume still runs
        assert entered.wait(5)
        assert client.get("/health").json() == {"ok": True}
        assert client.post("/admin/reels/produce", json={"brief": "b"}, headers=ADMIN).status_code == 409
        release.set()
        assert finished.wait(5)
    assert seen == [True]
    for _ in range(500):
        if not jobs.is_running("reels"):
            break
        threading.Event().wait(0.01)
    assert jobs.is_running("reels") is False


def test_startup_resume_failure_is_logged_never_fatal(tmp_path, caplog):
    done = threading.Event()

    def resume():
        done.set()
        raise RuntimeError("disk gone")

    with caplog.at_level(logging.ERROR):
        with TestClient(_boot(tmp_path, resume)) as client:
            assert done.wait(5)
            assert client.get("/health").json() == {"ok": True}
        for _ in range(500):
            if "resume of unfinished reels failed" in caplog.text:
                break
            threading.Event().wait(0.01)
    assert "resume of unfinished reels failed" in caplog.text


def test_startup_without_a_runner_starts_no_resume(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, "with_lock", lambda *a, **k: calls.append(a))
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    with TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None)) as client:
        assert client.get("/health").json() == {"ok": True}
    assert calls == []


# --- wiring


def test_reels_lock_is_not_a_schedulable_job():
    assert "reels" in jobs._LOCKS and "reels" not in jobs.JOB_NAMES


def test_make_reel_runner_wires_the_trend_store(tmp_path, monkeypatch):
    from keira.reels import voice as voice_module
    from keira.trends.report import save_report

    import keira.claude_gateway
    import keira.fal_gateway
    import keira.lora

    monkeypatch.setattr(keira.fal_gateway, "FalGateway", lambda s: "fal")
    monkeypatch.setattr(keira.claude_gateway, "ClaudeGateway", lambda s: "claude")
    monkeypatch.setattr(voice_module, "VoiceGateway", lambda s: "voice")
    monkeypatch.setattr(keira.lora, "load_lora", lambda path: "lora")
    settings = Settings(data_dir=tmp_path, _env_file=None)
    runner = jobs.make_reel_runner(settings)
    assert (runner.fal, runner.claude, runner.voice, runner.lora) == ("fal", "claude", "voice", "lora")
    assert runner.data_dir == tmp_path and runner.guard.ledger_path == tmp_path / "ledger.jsonl"

    from datetime import datetime, timezone

    from keira.trends.models import TrendIdea, TrendReport

    idea = TrendIdea(
        id="i1", title="t", kind="dance", signals=[], countries=[], regions=[], platforms=[], score=1.0,
        score_parts={}, lifecycle="rising", frame_names=["frame_1.jpg", "frame_2.jpg"],
    )
    now = datetime(2026, 11, 8, tzinfo=timezone.utc)
    save_report(tmp_path, TrendReport(
        week="2026-11-08", token="t", status="done", started_at=now, finished_at=now, attempts=1, notes=[], ideas=[idea],
        spent_usd=0.0,
    ))
    frames = tmp_path / "trends" / "2026-11-08" / "frames" / "i1"
    frames.mkdir(parents=True)
    (frames / "frame_1.jpg").write_bytes(b"x")

    found, paths = runner.load_idea("2026-11-08", "i1")
    assert found.id == "i1" and paths == [frames / "frame_1.jpg"]
    assert runner.load_idea("2026-11-08", "nope") == (None, [])
    assert runner.load_idea("not-a-week", "i1") == (None, [])


def _production_settings(tmp_path, **keys):
    return Settings(
        _env_file=None, data_dir=tmp_path, wa_token="t", wa_phone_number_id="1", wa_to="1", ig_user_id="1",
        ig_access_token="t", **keys,
    )


def test_build_default_app_builds_the_runner_only_with_fal_and_anthropic_keys(tmp_path, monkeypatch):
    import keira.app as app_module

    calls = []
    monkeypatch.setenv("KEIRA_DISABLE_SCHEDULER", "1")
    monkeypatch.setattr(app_module.jobs, "make_reel_runner", lambda s: calls.append(s) or None)
    monkeypatch.setattr(app_module, "Settings", lambda: _production_settings(tmp_path, fal_key="f"))
    app_module.build_default_app()
    assert calls == []
    monkeypatch.setattr(
        app_module, "Settings", lambda: _production_settings(tmp_path, fal_key="f", anthropic_api_key="a")
    )
    app_module.build_default_app()
    assert len(calls) == 1


def test_broken_runner_setup_does_not_stop_the_app(tmp_path, monkeypatch, caplog):
    import keira.app as app_module

    def broken(settings):
        raise FileNotFoundError("run `keira lora train` first")

    monkeypatch.setenv("KEIRA_DISABLE_SCHEDULER", "1")
    monkeypatch.setattr(app_module.jobs, "make_reel_runner", broken)
    monkeypatch.setattr(
        app_module, "Settings", lambda: _production_settings(tmp_path, fal_key="f", anthropic_api_key="a")
    )
    with caplog.at_level(logging.ERROR):
        app = app_module.build_default_app()
    assert "reel runner" in caplog.text
    assert TestClient(app).get("/health").json() == {"ok": True}


# --- catalog prices


def test_every_verified_tool_has_an_endpoint_and_a_price():
    verified = [t for t in BASE_TOOLS if t.verified_on]
    assert verified
    for tool in verified:
        assert tool.endpoint and tool.usd > 0, tool.name


def test_paid_tools_are_verified_with_their_input_fields():
    tools = {t.name: t for t in BASE_TOOLS}
    assert tools["kling_i2v"].verified_on == "2026-11-08" and "start_image_url" in tools["kling_i2v"].input_note
    assert tools["kling_i2v"].fixed_inputs == {"generate_audio": False}
    assert "video_url" in tools["motion_transfer"].input_note and "image_url" in tools["motion_transfer"].input_note
    assert "audio_url" in tools["lipsync"].input_note
    assert tools["elevenlabs_tts"].unit == "per_1k_chars"


# --- montage check


class FakeFfmpeg:
    """Stands in for subprocess.run: ffmpeg writes its target, ffprobe describes a finished reel."""

    def __init__(self, fail_on=None, size=(1080, 1920)):
        self.fail_on = fail_on
        self.size = size
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0] == "ffprobe":
            width, height = self.size
            stdout = json.dumps({
                "format": {"duration": "2.5"},
                "streams": [
                    {"codec_type": "video", "width": width, "height": height, "r_frame_rate": "30/1"},
                    {"codec_type": "audio"},
                ],
            })
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        if self.fail_on and self.fail_on in " ".join(argv):
            return SimpleNamespace(returncode=1, stdout="", stderr="x" * 5000)
        Path(argv[-1]).write_bytes(b"made")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


CASES = {*get_args(Edit.model_fields["op"].annotation), "overlays_and_voiceless"}


def test_montage_check_runs_every_op_and_overlays():
    fake = FakeFfmpeg()
    report = montage_check(run=fake)
    assert report["ok"] is True and set(report["results"]) == CASES
    for result in report["results"].values():
        assert result == {"ok": True, "error": "", "width": 1080, "height": 1920, "duration": 2.5}


def test_montage_check_uses_turkish_overlay_and_a_voiced_next_to_a_voiceless_scene(monkeypatch):
    seen = {}
    import keira.reels.montage_check as module

    real = module.run_montage

    def spy(plan, clips, voice, workdir, out, *, run):
        if plan.overlays:
            seen.update(text=plan.overlays[0].text, voice=set(voice), scenes={s.id for s in plan.scenes})
        return real(plan, clips, voice, workdir, out, run=run)

    monkeypatch.setattr(module, "run_montage", spy)
    montage_check(run=FakeFfmpeg())
    assert set("şğıİçöü") <= set(seen["text"])
    assert seen["voice"] and seen["voice"] < seen["scenes"]


def test_montage_check_reports_one_failing_op_with_a_short_error():
    report = montage_check(run=FakeFfmpeg(fail_on="reverse"))
    assert report["ok"] is False
    failed = report["results"]["reverse"]
    assert failed["ok"] is False and 0 < len(failed["error"]) <= 300 and failed["width"] is None
    assert report["results"]["trim"]["ok"] is True


def test_montage_check_flags_a_wrong_size():
    report = montage_check(run=FakeFfmpeg(size=(720, 1280)))
    assert report["ok"] is False and "720x1280" in report["results"]["trim"]["error"]


def test_montage_check_without_ffmpeg_says_so_and_does_not_raise():
    def missing(argv, **kwargs):
        raise FileNotFoundError("ffmpeg")

    report = montage_check(run=missing)
    assert report["ok"] is False and report["results"]["setup"]["ok"] is False


def test_montage_check_cleans_up_after_itself():
    fake = FakeFfmpeg()
    montage_check(run=fake)
    workdirs = {Path(argv[-1]).parent for argv in fake.calls if argv[0] == "ffmpeg"}
    assert workdirs and not any(path.exists() for path in workdirs)


def test_montage_check_route_works_without_a_runner(tmp_path, monkeypatch):
    import keira.app as app_module

    monkeypatch.setattr(app_module, "montage_check", lambda: {"ok": True, "results": {}})
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    client = TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None))
    assert client.post("/admin/reels/montage-check", headers=ADMIN).json() == {"ok": True, "results": {}}


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_montage_check_with_real_ffmpeg():
    report = montage_check()
    assert report["ok"] is True, report
    assert set(report["results"]) == CASES


# --- final review


def test_status_includes_the_saved_plan(world):
    state = _with_plan(world)
    folder = world.data_dir / "reels" / state.id
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    plan["concept"] = "jacket flip"
    plan["sound"] = {"mode": "trend_sound", "name": "fast flip", "start_s": 2.5, "align_note": "cut on the snare"}
    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    body = world.client.get(f"/admin/reels/{state.id}", headers=ADMIN).json()
    assert body["plan"]["concept"] == "jacket flip"
    assert body["plan"]["sound"] == plan["sound"]


def test_status_plan_is_null_before_planning(world):
    state = stored(world, status="planning")
    assert world.client.get(f"/admin/reels/{state.id}", headers=ADMIN).json()["plan"] is None


def test_redo_route_accepts_an_empty_list(world):
    state = _with_plan(world)
    state.steps["a/qa"] = StepRecord(key="a/qa", status="done")
    state.steps["montage"] = StepRecord(key="montage", status="done", output="final.mp4")
    save_state(world.data_dir, state)
    response = world.client.post(f"/admin/reels/{state.id}/redo", json={"scenes": []}, headers=ADMIN)
    assert response.json() == {"ok": True, "reel_id": state.id} and world.runner.runs == [state.id]
    assert "montage" not in load_state(world.data_dir, state.id).steps


@pytest.mark.parametrize("body, expected", [({}, False), ({"rekey": False}, False), ({"rekey": True}, True)])
def test_redo_route_passes_rekey(world, body, expected):
    state = _with_plan(world)
    calls = []
    world.runner.redo = lambda reel_id, scenes, note, *, rekey: calls.append(rekey)
    world.client.post(f"/admin/reels/{state.id}/redo", json={"scenes": ["a"], **body}, headers=ADMIN)
    assert calls == [expected]


@pytest.mark.parametrize(
    "keys, ready",
    [
        ({}, False),
        ({"elevenlabs_api_key": "k"}, False),
        ({"kei_voice_id": "v"}, False),
        ({"elevenlabs_api_key": "k", "kei_voice_id": "v"}, True),
    ],
)
def test_make_reel_runner_knows_whether_the_voice_is_set_up(tmp_path, monkeypatch, keys, ready):
    import keira.claude_gateway
    import keira.fal_gateway
    import keira.lora
    from keira.reels import voice as voice_module

    monkeypatch.setattr(keira.fal_gateway, "FalGateway", lambda s: "fal")
    monkeypatch.setattr(keira.claude_gateway, "ClaudeGateway", lambda s: "claude")
    monkeypatch.setattr(voice_module, "VoiceGateway", lambda s: "voice")
    monkeypatch.setattr(keira.lora, "load_lora", lambda path: "lora")
    defaults = {"elevenlabs_api_key": "", "kei_voice_id": ""}
    settings = Settings(data_dir=tmp_path, _env_file=None, **{**defaults, **keys})
    assert jobs.make_reel_runner(settings).voice_ready is ready
