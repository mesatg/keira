import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from keira.config import Settings

API_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
MODEL_ID = "eleven_multilingual_v2"
TIMEOUT_S = 120


class VoiceError(Exception):
    pass


class VoiceGateway:
    """The only place that talks to ElevenLabs; every successful speech is logged to the cost ledger."""

    def __init__(
        self,
        settings: Settings,
        ledger_path: Path | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self._api_key = settings.elevenlabs_api_key
        self._voice_id = settings.kei_voice_id
        self.ledger_path = ledger_path or settings.data_dir / "ledger.jsonl"
        self._transport = transport

    def _append_ledger(self, entry: dict) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def speak(self, text: str, dest: Path, *, usd: float, extra: dict) -> Path:
        if not self._api_key:
            raise VoiceError("ELEVENLABS_API_KEY is not set (put it in .env)")
        if not self._voice_id:
            raise VoiceError("KEI_VOICE_ID is not set (put it in .env)")
        try:
            with httpx.Client(transport=self._transport, timeout=TIMEOUT_S) as client:
                resp = client.post(
                    API_URL.format(voice_id=self._voice_id),
                    headers={"xi-api-key": self._api_key, "Accept": "audio/mpeg"},
                    json={"text": text, "model_id": MODEL_ID},
                )
        except httpx.HTTPError as e:
            raise VoiceError(f"elevenlabs request failed: {type(e).__name__}") from None
        if resp.status_code != 200:
            raise VoiceError(f"elevenlabs returned HTTP {resp.status_code}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        part.write_bytes(resp.content)
        part.replace(dest)
        entry = {
            **extra,
            "ts": datetime.now(timezone.utc).isoformat(),
            "kind": "reels_voice",
            "service": "elevenlabs",
            "usd": usd,
        }
        try:
            self._append_ledger(entry)
        except OSError as e:
            print(f"warning: paid reels_voice call (elevenlabs) succeeded but the ledger write failed: {e}", file=sys.stderr)
        return dest
