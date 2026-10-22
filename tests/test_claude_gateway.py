import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from pydantic import BaseModel

from keira.claude_gateway import ClaudeError, ClaudeGateway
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


def test_parse_returns_model_and_ledgers_cost(tmp_path, monkeypatch):
    fake_resp = SimpleNamespace(parsed_output=Echo(text="hi"), stop_reason="end_turn", stop_details=None,
                                usage=SimpleNamespace(input_tokens=1000, output_tokens=500))
    gw = _gw(tmp_path)
    seen = {}

    def fake_parse(**kw):
        seen.update(kw)
        return fake_resp

    monkeypatch.setattr(gw._client.messages, "parse", fake_parse)
    assert gw.parse("plan_day", system="s", content="u", schema=Echo, effort="high").text == "hi"
    line = _last_line(tmp_path)
    assert line["kind"] == "plan_day" and line["service"] == "anthropic"
    assert line["model"] == "claude-opus-5-5" and "ts" in line
    assert line["usd"] == pytest.approx(1000 * 4 / 1e6 + 500 * 20 / 1e6)
    assert seen["output_config"] == {"effort": "high"} and seen["output_format"] is Echo
    assert seen["messages"] == [{"role": "user", "content": "u"}]
    for banned in ("thinking", "temperature", "top_p", "top_k"):
        assert banned not in seen


def test_parse_refusal_raises(tmp_path, monkeypatch):
    fake_resp = SimpleNamespace(parsed_output=None, stop_reason="refusal",
                                stop_details=SimpleNamespace(category="general_harms", explanation="x"),
                                usage=SimpleNamespace(input_tokens=10, output_tokens=0))
    gw = _gw(tmp_path)
    monkeypatch.setattr(gw._client.messages, "parse", lambda **kw: fake_resp)
    with pytest.raises(ClaudeError, match="refusal: general_harms"):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert "usd" in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")


def test_parse_truncation_and_missing_output_raise_but_ledger(tmp_path, monkeypatch):
    gw = _gw(tmp_path)
    usage = SimpleNamespace(input_tokens=1, output_tokens=1)
    resp = SimpleNamespace(parsed_output=None, stop_reason="max_tokens", stop_details=None, usage=usage)
    monkeypatch.setattr(gw._client.messages, "parse", lambda **kw: resp)
    with pytest.raises(ClaudeError, match="max_tokens"):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    resp2 = SimpleNamespace(parsed_output=None, stop_reason="end_turn", stop_details=None, usage=usage)
    monkeypatch.setattr(gw._client.messages, "parse", lambda **kw: resp2)
    with pytest.raises(ClaudeError, match="no parsed output"):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert len((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()) == 2


def test_parse_wraps_api_errors(tmp_path, monkeypatch):
    gw = _gw(tmp_path)

    def boom(**kw):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))

    monkeypatch.setattr(gw._client.messages, "parse", boom)
    with pytest.raises(ClaudeError):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert not (tmp_path / "ledger.jsonl").exists()


def test_ledger_write_failure_warns_not_raises(tmp_path, monkeypatch, capsys):
    resp = SimpleNamespace(parsed_output=Echo(text="hi"), stop_reason="end_turn", stop_details=None,
                           usage=SimpleNamespace(input_tokens=1, output_tokens=1))
    gw = ClaudeGateway(Settings(anthropic_api_key="k", data_dir=tmp_path), ledger_path=tmp_path)  # a dir: OSError
    monkeypatch.setattr(gw._client.messages, "parse", lambda **kw: resp)
    assert gw.parse("qa", system="s", content="u", schema=Echo, effort="low").text == "hi"
    err = capsys.readouterr().err
    assert "warning" in err
