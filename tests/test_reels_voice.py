import json

import httpx
import pytest

from keira.config import Settings
from keira.reels.voice import VoiceError, VoiceGateway

KEY = "sk-secret-key-123"


def _settings(tmp_path, **kw):
    return Settings(elevenlabs_api_key=KEY, kei_voice_id="voice42", data_dir=tmp_path, **kw)


def _gateway(tmp_path, handler, **kw):
    return VoiceGateway(_settings(tmp_path, **kw), transport=httpx.MockTransport(handler))


def _ledger(tmp_path):
    p = tmp_path / "ledger.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def test_speak_posts_to_voice_and_ledgers(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=b"MP3DATA")

    dest = tmp_path / "out" / "v.mp3"
    out = _gateway(tmp_path, handler).speak("hello", dest, usd=0.05, extra={"plan": "p1"})
    assert out == dest and dest.read_bytes() == b"MP3DATA"
    req = seen[0]
    assert str(req.url) == "https://api.elevenlabs.io/v1/text-to-speech/voice42"
    assert req.headers["xi-api-key"] == KEY
    body = json.loads(req.content)
    assert body["text"] == "hello" and body["model_id"] == "eleven_multilingual_v2"
    (row,) = _ledger(tmp_path)
    assert row["kind"] == "reels_voice" and row["service"] == "elevenlabs"
    assert row["usd"] == 0.05 and row["plan"] == "p1" and "ts" in row


def test_core_ledger_keys_override_extra(tmp_path):
    g = _gateway(tmp_path, lambda r: httpx.Response(200, content=b"x"))
    g.speak("hi", tmp_path / "v.mp3", usd=0.05, extra={"kind": "evil", "usd": 99})
    (row,) = _ledger(tmp_path)
    assert row["kind"] == "reels_voice" and row["usd"] == 0.05


@pytest.mark.parametrize("field", ["elevenlabs_api_key", "kei_voice_id"])
def test_missing_key_or_voice_raises_before_any_request(tmp_path, field):
    calls = []
    s = _settings(tmp_path)
    setattr(s, field, "")
    g = VoiceGateway(s, transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200)))
    with pytest.raises(VoiceError):
        g.speak("hi", tmp_path / "v.mp3", usd=0.05, extra={})
    assert calls == [] and _ledger(tmp_path) == []


def test_http_error_is_voice_error_without_key_in_message(tmp_path):
    g = _gateway(tmp_path, lambda r: httpx.Response(401, text=f"bad key {KEY}"))
    dest = tmp_path / "v.mp3"
    with pytest.raises(VoiceError) as e:
        g.speak("hi", dest, usd=0.05, extra={})
    assert "401" in str(e.value) and KEY not in str(e.value) and "xi-api-key" not in str(e.value)
    assert not dest.exists() and _ledger(tmp_path) == []


def test_transport_error_is_voice_error_and_not_charged(tmp_path):
    def handler(request):
        raise httpx.ConnectError(f"boom {KEY}", request=request)

    with pytest.raises(VoiceError) as e:
        _gateway(tmp_path, handler).speak("hi", tmp_path / "v.mp3", usd=0.05, extra={})
    assert KEY not in str(e.value) and _ledger(tmp_path) == []


def test_file_written_atomically(tmp_path):
    dest = tmp_path / "v.mp3"
    dest.write_bytes(b"OLD")
    g = _gateway(tmp_path, lambda r: httpx.Response(500))
    with pytest.raises(VoiceError):
        g.speak("hi", dest, usd=0.05, extra={})
    assert dest.read_bytes() == b"OLD"
    g = _gateway(tmp_path, lambda r: httpx.Response(200, content=b"NEW"))
    g.speak("hi", dest, usd=0.05, extra={})
    assert dest.read_bytes() == b"NEW" and not dest.with_name("v.mp3.part").exists()


def test_ledger_failure_is_warning_not_failure(tmp_path, capsys):
    g = _gateway(tmp_path, lambda r: httpx.Response(200, content=b"x"))
    g.ledger_path = tmp_path / "ledger.jsonl"
    g.ledger_path.mkdir()  # appending to a directory raises OSError
    out = g.speak("hi", tmp_path / "v.mp3", usd=0.05, extra={})
    assert out.read_bytes() == b"x"
    err = capsys.readouterr().err
    assert "ledger" in err and KEY not in err
