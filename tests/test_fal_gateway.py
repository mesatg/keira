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
