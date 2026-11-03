import hashlib
import hmac
import json

import httpx
import pytest

from keira.config import Settings
from keira.whatsapp import Incoming, WhatsAppError, WhatsAppGateway, parse_webhook, verify_signature

TOKEN = "WA-SECRET-TOKEN"


def make(sent: list[httpx.Request], status: int = 200, body: dict | None = None):
    def handler(request):
        sent.append(request)
        return httpx.Response(status, json=body if body is not None else {"messages": [{"id": "wamid"}]})

    settings = Settings(wa_token=TOKEN, wa_phone_number_id="555", wa_to="905551112233")
    return WhatsAppGateway(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))


def payload(request: httpx.Request) -> dict:
    return json.loads(request.content)


def test_requires_configuration():
    with pytest.raises(WhatsAppError):
        WhatsAppGateway(Settings(wa_token="", wa_phone_number_id="1", wa_to="2"))


def test_send_template_shape():
    sent = []
    make(sent).send_template("keira_morning", "tr", ["5 story, 1 post"])
    req = sent[0]
    assert req.url == "https://graph.facebook.com/v24.0/555/messages"
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"
    assert payload(req) == {
        "messaging_product": "whatsapp",
        "to": "905551112233",
        "type": "template",
        "template": {
            "name": "keira_morning",
            "language": {"code": "tr"},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": "5 story, 1 post"}]}],
        },
    }


def test_send_text_shape_and_splitting():
    sent = []
    make(sent).send_text("hello")
    assert payload(sent[0])["text"] == {"body": "hello"}
    assert payload(sent[0])["type"] == "text"

    sent.clear()
    make(sent).send_text("a" * 4096 + "b" * 10)
    bodies = [payload(r)["text"]["body"] for r in sent]
    assert bodies == ["a" * 4096, "b" * 10]


def test_send_image_with_buttons_shape():
    sent = []
    make(sent).send_image_with_buttons(
        "https://x/media/abc", "caption", [("ok:2026-11-03:1", "Onayla"), ("no:2026-11-03:1", "Reddet")]
    )
    msg = payload(sent[0])
    assert msg["type"] == "interactive"
    assert msg["interactive"] == {
        "type": "button",
        "header": {"type": "image", "image": {"link": "https://x/media/abc"}},
        "body": {"text": "caption"},
        "action": {
            "buttons": [
                {"type": "reply", "reply": {"id": "ok:2026-11-03:1", "title": "Onayla"}},
                {"type": "reply", "reply": {"id": "no:2026-11-03:1", "title": "Reddet"}},
            ]
        },
    }


def test_send_buttons_shape():
    sent = []
    make(sent).send_buttons("Hepsini onayla?", [("approve_all:2026-11-03", "Hepsini onayla")])
    interactive = payload(sent[0])["interactive"]
    assert "header" not in interactive
    assert interactive["body"] == {"text": "Hepsini onayla?"}
    assert interactive["action"]["buttons"][0]["reply"]["id"] == "approve_all:2026-11-03"


def test_button_limits():
    gw = make([])
    four = [(f"id{i}", "x") for i in range(4)]
    with pytest.raises(WhatsAppError):
        gw.send_buttons("t", four)
    with pytest.raises(WhatsAppError):
        gw.send_buttons("t", [("id", "x" * 21)])
    gw.send_buttons("t", [("id", "x" * 20)])


def test_api_error_surfaces_message_without_token():
    gw = make([], status=401, body={"error": {"message": "Invalid OAuth access token", "code": 190}})
    with pytest.raises(WhatsAppError) as exc:
        gw.send_text("hi")
    assert "Invalid OAuth access token" in str(exc.value)
    assert TOKEN not in str(exc.value)


def test_transport_error_does_not_leak_token():
    def handler(request):
        raise httpx.ConnectError(f"boom {request.headers}")

    settings = Settings(wa_token=TOKEN, wa_phone_number_id="555", wa_to="1")
    gw = WhatsAppGateway(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(WhatsAppError) as exc:
        gw.send_text("hi")
    assert TOKEN not in str(exc.value)


def test_verify_signature():
    body = b'{"a":1}'
    good = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_signature("secret", body, good) is True
    assert verify_signature("other", body, good) is False
    assert verify_signature("secret", b"tampered", good) is False
    assert verify_signature("secret", body, None) is False
    assert verify_signature("secret", body, "") is False
    assert verify_signature("secret", body, good.removeprefix("sha256=")) is False
    assert verify_signature("", body, good) is False


def wrap(messages=None, statuses=None) -> dict:
    value: dict = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "555"}}
    if messages is not None:
        value["messages"] = messages
    if statuses is not None:
        value["statuses"] = statuses
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": value}]}]}


def test_parse_button_reply():
    msg = {
        "from": "905551112233",
        "id": "wamid.1",
        "type": "interactive",
        "interactive": {"type": "button_reply", "button_reply": {"id": "ok:2026-11-03:2", "title": "Onayla"}},
    }
    assert parse_webhook(wrap(messages=[msg])) == [Incoming("905551112233", "button", "ok:2026-11-03:2")]


def test_parse_text():
    msg = {"from": "905551112233", "id": "wamid.2", "type": "text", "text": {"body": "daha sıcak yap"}}
    assert parse_webhook(wrap(messages=[msg])) == [Incoming("905551112233", "text", "daha sıcak yap")]


def test_parse_status_only_is_ignored():
    statuses = [{"id": "wamid.3", "status": "delivered", "recipient_id": "905551112233"}]
    assert parse_webhook(wrap(statuses=statuses)) == []


def test_parse_ignores_unsupported_kinds_and_garbage():
    assert parse_webhook(wrap(messages=[{"from": "1", "type": "image", "image": {}}])) == []
    assert parse_webhook({}) == []
    assert parse_webhook({"entry": [{"changes": []}]}) == []


def test_fake_whatsapp_records_messages():
    from fakes import FakeWhatsApp

    fake = FakeWhatsApp()
    fake.send_text("hi")
    fake.send_buttons("t", [("a", "A")])
    assert fake.sent == [("send_text", ("hi",)), ("send_buttons", ("t", [("a", "A")]))]


def test_verify_signature_non_ascii_header_is_false():
    assert verify_signature("secret", b"{}", "sha256=\u00e9\u00e9") is False


def test_parse_template_quick_reply_button():
    msg = {"from": "1", "type": "button", "button": {"payload": "review:2026-11-03", "text": "Incele"}}
    assert parse_webhook(wrap(messages=[msg])) == [Incoming("1", "button", "review:2026-11-03")]
    msg = {"from": "1", "type": "button", "button": {"text": "Incele"}}
    assert parse_webhook(wrap(messages=[msg])) == [Incoming("1", "button", "Incele")]


def test_parse_skips_non_dict_items():
    bad = {"entry": ["x", {"changes": ["y", {"value": "z"}, {"value": {"messages": ["q", 3, None]}}]}]}
    assert parse_webhook(bad) == []
    assert parse_webhook({"entry": "nope"}) == []
