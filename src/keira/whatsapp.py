import hashlib
import hmac
from dataclasses import dataclass
from typing import Literal

import httpx

from keira.config import WA_API_VERSION, WA_BASE, Settings

MAX_TEXT = 4096
MAX_BODY = 1024  # WhatsApp limit for interactive message bodies
MAX_BUTTONS = 3
MAX_BUTTON_TITLE = 20


class WhatsAppError(Exception):
    pass


@dataclass(frozen=True)
class Incoming:
    from_number: str
    kind: Literal["button", "text"]
    value: str


def verify_signature(app_secret: str, raw_body: bytes, header: str | None) -> bool:
    """Check Meta's X-Hub-Signature-256 header (`sha256=<hex>`) in constant time."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header[len("sha256="):].encode("utf-8"))


def _dicts(items: object) -> list[dict]:
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def parse_webhook(payload: dict) -> list[Incoming]:
    """Extract button replies and text messages; status callbacks and other kinds are ignored."""
    out: list[Incoming] = []
    if not isinstance(payload, dict):
        return out
    for entry in _dicts(payload.get("entry")):
        for change in _dicts(entry.get("changes")):
            value = change.get("value")
            for msg in _dicts(value.get("messages") if isinstance(value, dict) else None):
                sender = msg.get("from")
                if not sender:
                    continue
                kind = msg.get("type")
                if kind == "interactive":
                    reply = msg.get("interactive")
                    reply = reply.get("button_reply") if isinstance(reply, dict) else None
                    if isinstance(reply, dict) and reply.get("id"):
                        out.append(Incoming(sender, "button", reply["id"]))
                elif kind == "button":
                    button = msg.get("button")
                    val = (button.get("payload") or button.get("text")) if isinstance(button, dict) else None
                    if val:
                        out.append(Incoming(sender, "button", val))
                elif kind == "text":
                    text = msg.get("text")
                    body = text.get("body") if isinstance(text, dict) else None
                    if body is not None:
                        out.append(Incoming(sender, "text", body))
    return out


def _chunks(text: str, size: int = MAX_TEXT) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def _buttons_action(buttons: list[tuple[str, str]]) -> dict:
    if not 1 <= len(buttons) <= MAX_BUTTONS:
        raise WhatsAppError(f"Between 1 and {MAX_BUTTONS} buttons are allowed, got {len(buttons)}")
    for _, title in buttons:
        if len(title) > MAX_BUTTON_TITLE:
            raise WhatsAppError(f"Button title over {MAX_BUTTON_TITLE} characters: {title!r}")
    return {
        "buttons": [{"type": "reply", "reply": {"id": bid, "title": title}} for bid, title in buttons]
    }


class WhatsAppGateway:
    """The only place that talks to the WhatsApp Cloud API. Never echoes the token."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        if not settings.wa_token:
            raise WhatsAppError("WA_TOKEN is not set (put it in .env)")
        if not settings.wa_phone_number_id:
            raise WhatsAppError("WA_PHONE_NUMBER_ID is not set (put it in .env)")
        if not settings.wa_to:
            raise WhatsAppError("WA_TO is not set (put it in .env)")
        self._token = settings.wa_token
        self._to = settings.wa_to
        self._url = f"{WA_BASE}/{WA_API_VERSION}/{settings.wa_phone_number_id}/messages"
        self._client = client or httpx.Client(timeout=30)

    def _send(self, message: dict) -> None:
        payload = {"messaging_product": "whatsapp", "to": self._to, **message}
        try:
            resp = self._client.post(
                self._url, json=payload, headers={"Authorization": f"Bearer {self._token}"}, timeout=30
            )
        except httpx.HTTPError as e:
            raise WhatsAppError(f"WhatsApp request failed: {type(e).__name__}") from None
        if not resp.is_success:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            error = body.get("error") if isinstance(body, dict) else None
            message_text = error.get("message") if isinstance(error, dict) else None
            raise WhatsAppError(f"WhatsApp API {resp.status_code}: {message_text or 'request failed'}")

    def send_template(self, name: str, lang: str, body_params: list[str]) -> None:
        template: dict = {"name": name, "language": {"code": lang}}
        if body_params:
            template["components"] = [
                {"type": "body", "parameters": [{"type": "text", "text": p} for p in body_params]}
            ]
        self._send({"type": "template", "template": template})

    def send_text(self, text: str) -> None:
        for part in _chunks(text):
            self._send({"type": "text", "text": {"body": part}})

    def send_image_with_buttons(self, image_url: str, caption: str, buttons: list[tuple[str, str]]) -> None:
        self._send(
            {
                "type": "interactive",
                "interactive": {
                    "type": "button",
                    "header": {"type": "image", "image": {"link": image_url}},
                    "body": {"text": caption[:MAX_BODY]},
                    "action": _buttons_action(buttons),
                },
            }
        )

    def send_buttons(self, text: str, buttons: list[tuple[str, str]]) -> None:
        self._send(
            {
                "type": "interactive",
                "interactive": {
                    "type": "button",
                    "body": {"text": text[:MAX_BODY]},
                    "action": _buttons_action(buttons),
                },
            }
        )
