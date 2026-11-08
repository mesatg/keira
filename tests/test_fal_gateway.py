import json

import pytest

from keira.config import Settings
from keira.fal_gateway import FalGateway, GatewayError


def test_gateway_requires_key(tmp_path):
    with pytest.raises(GatewayError, match="FAL_KEY"):
        FalGateway(Settings(fal_key="", data_dir=tmp_path))


def test_run_appends_ledger_and_sums(tmp_path, monkeypatch):
    monkeypatch.setattr("fal_client.subscribe", lambda ep, arguments, **kw: {"images": []})
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    g.run("reference_edit", {"prompt": "p"})
    g.run("reference_edit", {"prompt": "p"})
    lines = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["endpoint"] == "fal-ai/flux-pro/kontext"
    assert g.spent_usd() == pytest.approx(0.08)


def test_run_wraps_fal_errors(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("503")

    monkeypatch.setattr("fal_client.subscribe", boom)
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    with pytest.raises(GatewayError, match="503"):
        g.run("reference_edit", {})
    assert not (tmp_path / "ledger.jsonl").exists()


def test_upload_handles_non_ascii_path(tmp_path, monkeypatch):
    f = tmp_path / "Masaüstü" / "a.webp"
    f.parent.mkdir()
    f.write_bytes(b"x")
    monkeypatch.setattr("fal_client.upload_file", lambda p: "https://fal/a.webp")
    assert FalGateway(Settings(fal_key="x", data_dir=tmp_path)).upload(f) == "https://fal/a.webp"


def test_download_writes_file(tmp_path, monkeypatch):
    class R:
        content = b"data"

        def raise_for_status(self):
            pass

    monkeypatch.setattr("httpx.get", lambda url, **kw: R())
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    out = g.download("https://x/y", tmp_path / "sub" / "y.bin")
    assert out.read_bytes() == b"data"


def test_fake_gateway(tmp_path):
    from fakes import FakeGateway

    g = FakeGateway(results=[{"a": 1}, {"b": 2}], fail_on_call=1)
    assert g.run("reference_edit", {"p": 1}) == {"a": 1}
    with pytest.raises(GatewayError, match="fake failure"):
        g.run("reference_edit", {})
    assert g.run("lora_render", {}) == {"b": 2}
    assert g.spent_usd() == pytest.approx(0.04 + 0.035)
    assert g.upload(tmp_path / "a.webp") == "https://fake/a.webp"
    assert g.download("u", tmp_path / "d" / "x.png").read_bytes() == b"img"
    assert [c[0] for c in g.calls] == ["reference_edit", "reference_edit", "lora_render"]


def test_run_records_and_prints_request_id(tmp_path, monkeypatch, capsys):
    def fake_subscribe(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-123")
        return {"ok": 1}

    monkeypatch.setattr("fal_client.subscribe", fake_subscribe)
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    assert g.run("reference_edit", {}) == {"ok": 1}
    assert "fal request fal-ai/flux-pro/kontext req-123" in capsys.readouterr().err
    lines = [json.loads(x) for x in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[0]["event"] == "enqueued" and lines[0]["request_id"] == "req-123"
    assert lines[0]["kind"] == "reference_edit" and "ts" in lines[0]
    assert g.spent_usd() == pytest.approx(0.04)


def test_enqueued_lines_alone_cost_nothing(tmp_path, monkeypatch):
    def fake_subscribe(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-1")
        raise RuntimeError("timeout")

    monkeypatch.setattr("fal_client.subscribe", fake_subscribe)
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    with pytest.raises(GatewayError):
        g.run("reference_edit", {})
    assert g.spent_usd() == 0.0


def test_run_survives_ledger_write_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("fal_client.subscribe", lambda ep, arguments, **kw: {"ok": 1})
    g = FalGateway(Settings(fal_key="x", data_dir=tmp_path))
    ledger = g.ledger_path
    real_open = type(ledger).open

    def failing_open(self, *a, **k):
        if self == ledger:
            raise OSError("disk full")
        return real_open(self, *a, **k)

    monkeypatch.setattr(type(ledger), "open", failing_open)
    assert g.run("reference_edit", {}) == {"ok": 1}
    err = capsys.readouterr().err
    assert "warning" in err and "reference_edit" in err and "fal-ai/flux-pro/kontext" in err


# --- priced calls (reels) ---

import fal_client  # noqa: E402

from keira import fal_gateway  # noqa: E402
from keira.budget import spent_for  # noqa: E402
from keira.fal_gateway import GatewayUnknownOutcome  # noqa: E402


def _rows(tmp_path):
    p = tmp_path / "ledger.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def _gw(tmp_path):
    return FalGateway(Settings(fal_key="x", data_dir=tmp_path))


def test_run_priced_ledgers_given_price_and_reel_id(monkeypatch, tmp_path):
    def sub(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-1")
        return {"video": {"url": "u"}}

    monkeypatch.setattr("fal_client.subscribe", sub)
    out = _gw(tmp_path).run_priced("reels_video", "fal-ai/x", {"p": 1}, 1.23, extra={"reel_id": "r1"})
    assert out == {"video": {"url": "u"}}
    rows = _rows(tmp_path)
    assert rows[0]["event"] == "enqueued" and rows[0]["request_id"] == "req-1" and rows[0]["reel_id"] == "r1"
    assert rows[1]["usd"] == 1.23 and rows[1]["endpoint"] == "fal-ai/x" and rows[1]["reel_id"] == "r1"
    assert rows[1]["kind"] == "reels_video" and "event" not in rows[1]
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.23)


def test_run_priced_reports_request_id_before_waiting(monkeypatch, tmp_path):
    seen = []

    def sub(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-9")
        assert seen == ["req-9"]
        return {}

    monkeypatch.setattr("fal_client.subscribe", sub)
    _gw(tmp_path).run_priced("reels_video", "e", {}, 1.0, on_submit=seen.append)
    assert seen == ["req-9"]


def test_resume_priced_sends_no_new_request(monkeypatch, tmp_path):
    def no_sub(*a, **k):
        raise AssertionError("subscribe must not be called on resume")

    monkeypatch.setattr("fal_client.subscribe", no_sub)
    monkeypatch.setattr("fal_client.submit", no_sub)
    monkeypatch.setattr("fal_client.status", lambda ep, rid, **k: fal_client.Completed(logs=None, metrics={}))
    monkeypatch.setattr("fal_client.result", lambda ep, rid: {"ok": 1})
    out = _gw(tmp_path).resume_priced("reels_video", "e", "req-1", 2.0, extra={"reel_id": "r1"})
    assert out == {"ok": 1}
    rows = _rows(tmp_path)
    assert len(rows) == 1 and rows[0]["usd"] == 2.0 and rows[0]["reel_id"] == "r1"


def test_resume_priced_waits_through_queue(monkeypatch, tmp_path):
    states = iter([fal_client.Queued(position=1), fal_client.InProgress(logs=None),
                   fal_client.Completed(logs=None, metrics={})])
    monkeypatch.setattr("fal_client.status", lambda ep, rid, **k: next(states))
    monkeypatch.setattr("fal_client.result", lambda ep, rid: {"ok": 1})
    monkeypatch.setattr("keira.fal_gateway.time.sleep", lambda s: None)
    assert _gw(tmp_path).resume_priced("k", "e", "r", 1.0) == {"ok": 1}


def test_failed_submit_is_not_charged(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("refused")

    monkeypatch.setattr("fal_client.subscribe", boom)
    with pytest.raises(GatewayError, match="refused") as ei:
        _gw(tmp_path).run_priced("reels_video", "e", {}, 1.0, extra={"reel_id": "r1"})
    assert not isinstance(ei.value, GatewayUnknownOutcome)
    assert _rows(tmp_path) == []


def test_lost_result_after_submit_is_charged(monkeypatch, tmp_path):
    def sub(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-1")
        raise TimeoutError("lost")

    def bad_status(*a, **k):
        raise ConnectionError("down")

    monkeypatch.setattr("fal_client.subscribe", sub)
    monkeypatch.setattr("fal_client.status", bad_status)
    with pytest.raises(GatewayUnknownOutcome):
        _gw(tmp_path).run_priced("reels_video", "e", {}, 1.5, extra={"reel_id": "r1"})
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.5)


def test_definite_job_error_after_submit_is_not_charged(monkeypatch, tmp_path):
    def sub(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-1")
        raise RuntimeError("job failed")

    monkeypatch.setattr("fal_client.subscribe", sub)
    monkeypatch.setattr(
        "fal_client.status", lambda ep, rid, **k: fal_client.Completed(logs=None, metrics={}, error="bad input")
    )
    with pytest.raises(GatewayError, match="bad input") as ei:
        _gw(tmp_path).run_priced("reels_video", "e", {}, 1.5, extra={"reel_id": "r1"})
    assert not isinstance(ei.value, GatewayUnknownOutcome)
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == 0.0


def test_resume_priced_job_error_not_charged_and_lost_result_charged(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "fal_client.status", lambda ep, rid, **k: fal_client.Completed(logs=None, metrics={}, error="nope")
    )
    with pytest.raises(GatewayError, match="nope"):
        _gw(tmp_path).resume_priced("k", "e", "r", 1.0, extra={"reel_id": "r1"})
    assert _rows(tmp_path) == []

    monkeypatch.setattr("fal_client.status", lambda ep, rid, **k: fal_client.Completed(logs=None, metrics={}))

    def bad(*a, **k):
        raise ConnectionError("x")

    monkeypatch.setattr("fal_client.result", bad)
    with pytest.raises(GatewayUnknownOutcome):
        _gw(tmp_path).resume_priced("k", "e", "r", 1.0, extra={"reel_id": "r1"})
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.0)


def test_resume_priced_malformed_status_is_unknown_and_charged(monkeypatch, tmp_path):
    def bad(*a, **k):
        raise ValueError("Unknown status: WAT")

    monkeypatch.setattr("fal_client.status", bad)
    with pytest.raises(GatewayUnknownOutcome):
        _gw(tmp_path).resume_priced("k", "e", "r", 1.0, extra={"reel_id": "r1"})
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.0)


def test_existing_run_unchanged(monkeypatch, tmp_path):
    monkeypatch.setattr("fal_client.subscribe", lambda ep, arguments, **kw: {"images": []})
    _gw(tmp_path).run("reference_edit", {"prompt": "p"})
    row = _rows(tmp_path)[0]
    assert set(row) == {"ts", "kind", "endpoint", "usd"} and row["usd"] == 0.04


def test_spent_for_sums_only_that_reel(tmp_path):
    p = tmp_path / "ledger.jsonl"
    rows = [
        {"ts": "t", "kind": "reels_video", "usd": 1.0, "reel_id": "a"},
        {"ts": "t", "kind": "reels_plan", "usd": 0.5, "reel_id": "a", "service": "anthropic"},
        {"ts": "t", "kind": "reels_video", "usd": 9.0, "reel_id": "b"},
        {"ts": "t", "kind": "reels_video", "event": "enqueued", "request_id": "r", "reel_id": "a", "usd": 7.0},
        {"ts": "t", "kind": "video", "usd": 3.0},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n[1]\n"
                 + json.dumps({"reel_id": "a", "usd": "bad"}) + "\n", encoding="utf-8")
    assert spent_for(p, "a") == pytest.approx(1.5)
    assert spent_for(p, "zzz") == 0.0
    assert spent_for(tmp_path / "missing.jsonl", "a") == 0.0


def _charge_rows(tmp_path):
    return [r for r in _rows(tmp_path) if r.get("event") != "enqueued"]


def _completed(monkeypatch, result=None):
    monkeypatch.setattr("fal_client.status", lambda ep, rid, **k: fal_client.Completed(logs=None, metrics={}))
    monkeypatch.setattr("fal_client.result", lambda ep, rid: result or {"ok": 1})


def test_run_priced_then_resume_same_id_charges_once(monkeypatch, tmp_path):
    def sub(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-1")
        return {"a": 1}

    monkeypatch.setattr("fal_client.subscribe", sub)
    g = _gw(tmp_path)
    g.run_priced("reels_video", "e", {}, 1.0, extra={"reel_id": "r1"})
    _completed(monkeypatch, {"a": 1})
    assert g.resume_priced("reels_video", "e", "req-1", 1.0, extra={"reel_id": "r1"}) == {"a": 1}
    rows = _charge_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["request_id"] == "req-1"
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.0)


def test_unknown_outcome_then_resume_success_charges_once(monkeypatch, tmp_path):
    def sub(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-1")
        raise TimeoutError("lost")

    def bad(*a, **k):
        raise ConnectionError("down")

    monkeypatch.setattr("fal_client.subscribe", sub)
    monkeypatch.setattr("fal_client.status", bad)
    g = _gw(tmp_path)
    with pytest.raises(GatewayUnknownOutcome):
        g.run_priced("reels_video", "e", {}, 1.0, extra={"reel_id": "r1"})
    _completed(monkeypatch)
    assert g.resume_priced("reels_video", "e", "req-1", 1.0, extra={"reel_id": "r1"}) == {"ok": 1}
    assert len(_charge_rows(tmp_path)) == 1
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.0)


def test_two_unknown_resumes_charge_once(monkeypatch, tmp_path):
    def bad(*a, **k):
        raise ConnectionError("down")

    monkeypatch.setattr("fal_client.status", bad)
    g = _gw(tmp_path)
    for _ in range(2):
        with pytest.raises(GatewayUnknownOutcome):
            g.resume_priced("reels_video", "e", "req-1", 1.0, extra={"reel_id": "r1"})
    assert len(_charge_rows(tmp_path)) == 1
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.0)


def test_wait_limit_is_thirty_minutes():
    assert fal_gateway.FAL_WAIT_LIMIT_S == 1800


def test_run_priced_gives_subscribe_the_wait_limit(monkeypatch, tmp_path):
    seen = {}

    def sub(ep, arguments, on_enqueue=None, **kw):
        seen.update(kw)
        on_enqueue("req-1")
        return {"ok": 1}

    monkeypatch.setattr("fal_client.subscribe", sub)
    _gw(tmp_path).run_priced("reels_video", "e", {}, 1.0, extra={"reel_id": "r1"})
    assert seen["client_timeout"] == 1800


def test_run_priced_past_the_wait_limit_is_unknown_and_charged_once(monkeypatch, tmp_path):
    def sub(ep, arguments, on_enqueue=None, **kw):
        on_enqueue("req-1")
        raise TimeoutError("waited too long")

    monkeypatch.setattr("fal_client.subscribe", sub)
    monkeypatch.setattr("fal_client.status", lambda ep, rid, **k: fal_client.InProgress(logs=None))
    with pytest.raises(GatewayUnknownOutcome) as caught:
        _gw(tmp_path).run_priced("reels_video", "e", {}, 1.0, extra={"reel_id": "r1"})
    assert caught.value.request_id == "req-1"
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.0)


def test_resume_priced_stops_polling_past_the_wait_limit(monkeypatch, tmp_path):
    clock = [0.0]
    polls = []

    def status(ep, rid, **k):
        polls.append(clock[0])
        assert len(polls) < 5000, "polling did not stop"
        return fal_client.InProgress(logs=None)

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr("fal_client.status", status)
    monkeypatch.setattr("keira.fal_gateway.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("keira.fal_gateway.time.sleep", sleep)
    gateway = _gw(tmp_path)
    for _ in range(2):
        clock[0] = 0.0
        with pytest.raises(GatewayUnknownOutcome) as caught:
            gateway.resume_priced("reels_video", "e", "req-1", 1.0, extra={"reel_id": "r1"})
        assert caught.value.request_id == "req-1"
    assert max(polls) == pytest.approx(1800.0, abs=fal_gateway.POLL_INTERVAL_S)
    assert spent_for(tmp_path / "ledger.jsonl", "r1") == pytest.approx(1.0)
