import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from pydantic import BaseModel

from keira.claude_gateway import ClaudeError, ClaudeGateway, ClaudeUnavailable
from keira.config import Settings


class Echo(BaseModel):
    text: str


def _gw(tmp_path):
    return ClaudeGateway(Settings(anthropic_api_key="k", data_dir=tmp_path))


def _last_line(tmp_path):
    return json.loads((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[-1])


def test_requires_key(tmp_path):
    with pytest.raises(ClaudeError, match="ANTHROPIC_API_KEY"):
        ClaudeGateway(Settings(anthropic_api_key="", data_dir=tmp_path))


def _resp(text='{"text": "hi"}', stop_reason="end_turn", input_tokens=1000, output_tokens=500, details=None):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)] if text is not None else [],
        stop_reason=stop_reason, stop_details=details,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def _patch(gw, monkeypatch, resp, seen=None):
    def fake_create(**kw):
        if seen is not None:
            seen.update(kw)
        return resp

    monkeypatch.setattr(gw._client.messages, "create", fake_create)


def test_parse_returns_model_and_ledgers_cost(tmp_path, monkeypatch):
    gw = _gw(tmp_path)
    seen = {}
    _patch(gw, monkeypatch, _resp(), seen)
    assert gw.parse("plan_day", system="s", content="u", schema=Echo, effort="high").text == "hi"
    line = _last_line(tmp_path)
    assert line["kind"] == "plan_day" and line["service"] == "anthropic"
    assert line["model"] == "claude-opus-5-5" and "ts" in line
    assert line["usd"] == pytest.approx(1000 * 4 / 1e6 + 500 * 20 / 1e6)
    cfg = seen["output_config"]
    assert cfg["effort"] == "high"
    assert cfg["format"]["type"] == "json_schema"
    assert cfg["format"]["schema"]["properties"]["text"]["type"] == "string"
    assert seen["messages"] == [{"role": "user", "content": "u"}]
    for banned in ("thinking", "temperature", "top_p", "top_k", "output_format"):
        assert banned not in seen


def test_parse_refusal_is_ledgered_then_raises(tmp_path, monkeypatch):
    gw = _gw(tmp_path)
    resp = _resp(text=None, stop_reason="refusal", details=SimpleNamespace(category="general_harms"))
    _patch(gw, monkeypatch, resp)
    with pytest.raises(ClaudeError, match="refusal: general_harms"):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert "usd" in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")


def test_parse_truncation_is_ledgered_then_raises(tmp_path, monkeypatch):
    gw = _gw(tmp_path)
    _patch(gw, monkeypatch, _resp(text='{"te', stop_reason="max_tokens"))
    with pytest.raises(ClaudeError, match="max_tokens"):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert len((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_parse_invalid_json_is_ledgered_then_raises(tmp_path, monkeypatch):
    gw = _gw(tmp_path)
    _patch(gw, monkeypatch, _resp(text="not json"))
    with pytest.raises(ClaudeError, match="invalid output") as ei:
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert not isinstance(ei.value, ClaudeUnavailable)
    assert len((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_parse_missing_text_block_raises(tmp_path, monkeypatch):
    gw = _gw(tmp_path)
    _patch(gw, monkeypatch, _resp(text=None))
    with pytest.raises(ClaudeError, match="invalid output"):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")


def test_parse_wraps_api_errors_as_unavailable(tmp_path, monkeypatch):
    gw = _gw(tmp_path)

    def boom(**kw):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))

    monkeypatch.setattr(gw._client.messages, "create", boom)
    with pytest.raises(ClaudeUnavailable):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert not (tmp_path / "ledger.jsonl").exists()


def test_ledger_write_failure_warns_not_raises(tmp_path, monkeypatch, capsys):
    resp = _resp()
    gw = ClaudeGateway(Settings(anthropic_api_key="k", data_dir=tmp_path), ledger_path=tmp_path)  # a dir: OSError
    monkeypatch.setattr(gw._client.messages, "create", lambda **kw: resp)
    assert gw.parse("qa", system="s", content="u", schema=Echo, effort="low").text == "hi"
    err = capsys.readouterr().err
    assert "warning" in err


def test_claude_extra_lands_in_ledger(tmp_path, monkeypatch):
    gw = _gw(tmp_path)
    _patch(gw, monkeypatch, _resp())
    gw.parse("reels_plan", system="s", content="u", schema=Echo, effort="low", extra={"reel_id": "r1"})
    line = _last_line(tmp_path)
    assert line["reel_id"] == "r1" and line["kind"] == "reels_plan" and line["service"] == "anthropic"
