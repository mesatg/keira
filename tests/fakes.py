import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from keira.config import PRICES_USD
from keira.fal_gateway import GatewayError
from keira.instagram import InstagramError


class FakeGateway:
    """Test double for FalGateway; never touches fal_client or the network."""

    def __init__(self, results: list[dict] | None = None, fail_on_call: int | None = None):
        self.results = list(results or [])
        self.fail_on_call = fail_on_call
        self.calls: list[tuple[str, dict]] = []
        self.priced_calls: list[dict] = []
        self._spent = 0.0

    def upload(self, path: Path) -> str:
        return "https://fake/" + path.name

    def run(self, kind: str, arguments: dict) -> dict:
        index = len(self.calls)
        self.calls.append((kind, arguments))
        if self.fail_on_call is not None and index == self.fail_on_call:
            raise GatewayError("fake failure")
        self._spent += PRICES_USD[kind]
        return self.results.pop(0)

    def run_priced(
        self, kind: str, endpoint: str, arguments: dict, usd: float, *,
        extra: dict | None = None, on_submit=None,
    ) -> dict:
        self.calls.append((kind, arguments))
        self.priced_calls.append(
            {"op": "run", "kind": kind, "endpoint": endpoint, "arguments": arguments, "usd": usd, "extra": extra}
        )
        if on_submit is not None:
            on_submit(f"fake-req-{len(self.priced_calls)}")
        self._spent += usd
        return self.results.pop(0)

    def resume_priced(
        self, kind: str, endpoint: str, request_id: str, usd: float, *, extra: dict | None = None
    ) -> dict:
        self.calls.append((kind, {"request_id": request_id}))
        self.priced_calls.append(
            {"op": "resume", "kind": kind, "endpoint": endpoint, "request_id": request_id, "usd": usd, "extra": extra}
        )
        self._spent += usd
        return self.results.pop(0)

    def download(self, url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"img")
        return dest

    def spent_usd(self) -> float:
        return self._spent


class FakeClaude:
    """Test double for ClaudeGateway; returns queued results, raising any Exception instances."""

    def __init__(self, results: list[BaseModel | Exception] | None = None):
        self.results = list(results or [])
        self.calls: list[dict] = []

    def parse(self, kind: str, *, system: str, content: list[dict] | str, schema: type[BaseModel], effort: str,
              extra: dict | None = None) -> BaseModel:
        self.calls.append(
            {"kind": kind, "system": system, "content": content, "schema": schema, "effort": effort, "extra": extra}
        )
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FakeInstagram:
    """Test double for InstagramGateway; records calls, never touches the network.

    fail_on: method name -> exception raised by that method.
    status_sequence: statuses wait_finished walks through (last one repeats); ERROR/EXPIRED raise.
    """

    def __init__(
        self,
        *,
        fail_on: dict[str, Exception] | None = None,
        status_sequence: list[str] | None = None,
        usage: tuple[int, int] = (0, 100),
    ):
        self.fail_on = dict(fail_on or {})
        self.status_sequence = list(status_sequence or ["FINISHED"])
        self.usage = usage
        self.stories: list[tuple[str, datetime]] = []  # (id, timestamp) of live stories
        self.media: list[dict] = []  # feed posts and reels for recent_media
        self.calls: list[tuple[str, tuple, dict]] = []
        self._n = 0

    def _record(self, name: str, *args, **kwargs) -> None:
        self.calls.append((name, args, kwargs))
        if name in self.fail_on:
            raise self.fail_on[name]

    def _next_id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def create_story(self, image_url: str) -> str:
        self._record("create_story", image_url)
        return self._next_id("container")

    def create_image(self, image_url: str, *, carousel_item: bool) -> str:
        self._record("create_image", image_url, carousel_item=carousel_item)
        return self._next_id("container")

    def create_carousel(self, children: list[str], caption: str) -> str:
        self._record("create_carousel", children, caption)
        return self._next_id("container")

    def wait_finished(self, container_id: str, *, tries: int = 10, delay_s: float = 3.0) -> None:
        self._record("wait_finished", container_id)
        status = self.status_sequence.pop(0) if len(self.status_sequence) > 1 else self.status_sequence[0]
        # Non-terminal statuses (e.g. IN_PROGRESS) are treated as finished in the fake.
        if status in ("ERROR", "EXPIRED"):
            raise InstagramError(f"Container {container_id} ended with status {status}")

    def publish(self, container_id: str) -> str:
        self._record("publish", container_id)
        return self._next_id("media")

    def publishing_usage(self) -> tuple[int, int]:
        self._record("publishing_usage")
        return self.usage

    def live_stories(self) -> list[tuple[str, datetime]]:
        self._record("live_stories")
        return list(self.stories)

    def refresh_token(self) -> tuple[str, int]:
        self._record("refresh_token")
        return "fake-refreshed-token", 5184000

    def media_insights(self, media_id: str, metrics: tuple[str, ...]) -> dict[str, int]:
        self._record("media_insights", media_id, metrics)
        return {m: len(m) for m in metrics}

    def recent_media(self, since: datetime) -> list[dict]:
        self._record("recent_media", since)
        return [m for m in self.media if m["timestamp"] >= since]


class FakeWhatsApp:
    """Test double for WhatsAppGateway; records sent messages as (method, args) tuples."""

    def __init__(self, fail_on: dict[str, Exception] | None = None):
        self.fail_on = dict(fail_on or {})
        self.sent: list[tuple[str, tuple]] = []

    def _record(self, name: str, *args) -> None:
        self.sent.append((name, args))
        if name in self.fail_on:
            raise self.fail_on[name]

    def send_template(self, name: str, lang: str, body_params: list[str]) -> None:
        self._record("send_template", name, lang, body_params)

    def send_text(self, text: str) -> None:
        self._record("send_text", text)

    def send_image_with_buttons(self, image_url: str, caption: str, buttons: list[tuple[str, str]]) -> None:
        self._record("send_image_with_buttons", image_url, caption, buttons)

    def send_buttons(self, text: str, buttons: list[tuple[str, str]]) -> None:
        self._record("send_buttons", text, buttons)


class FakeApify:
    """Test double for ApifyGateway; responses keyed by label (an Exception value is raised).

    Records every call; with ledger_path set, each successful call appends a `trends` ledger row.
    """

    def __init__(
        self,
        responses: dict[str, list[dict] | Exception],
        usd: float = 0.1,
        ledger_path: Path | None = None,
    ):
        self.responses = dict(responses)
        self.usd = usd
        self.ledger_path = ledger_path
        self.calls: list[dict] = []

    def run_actor(
        self, actor: str, run_input: dict, *, max_usd: float, label: str, unit_usd: float = 0.0
    ) -> list[dict]:
        self.calls.append({"actor": actor, "run_input": run_input, "max_usd": max_usd, "label": label})
        result = self.responses[label]  # KeyError: the test forgot a label
        if isinstance(result, Exception):
            raise result
        if self.ledger_path is not None:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            row = {
                "ts": datetime.now(UTC).isoformat(),
                "service": "apify",
                "kind": "trends",
                "usd": self.usd,
                "label": label,
            }
            with self.ledger_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        return list(result)


class FakeVoice:
    """Test double for VoiceGateway; writes placeholder bytes, records calls, never touches the network.

    With ledger_path set, each successful call appends a `reels_voice` ledger row.
    """

    def __init__(self, usd: float = 0.05, ledger_path: Path | None = None, fail: Exception | None = None):
        self.usd = usd
        self.ledger_path = ledger_path
        self.fail = fail
        self.calls: list[dict] = []

    def speak(self, text: str, dest: Path, *, usd: float, extra: dict) -> Path:
        self.calls.append({"text": text, "dest": dest, "usd": usd, "extra": extra})
        if self.fail is not None:
            raise self.fail
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fake-mp3")
        if self.ledger_path is not None:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            row = {
                **extra,
                "ts": datetime.now(UTC).isoformat(),
                "kind": "reels_voice",
                "service": "elevenlabs",
                "usd": usd,
            }
            with self.ledger_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        return dest
