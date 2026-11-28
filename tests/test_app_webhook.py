import hashlib
import hmac
import json

from daydata import D, make_day
from fakes import FakeWhatsApp
from fastapi.testclient import TestClient

from keira import store
from keira.app import create_app
from keira.config import Settings

SECRET = "app-secret"
OWNER = "905551112233"


def make_client(tmp_path):
    settings = Settings(
        data_dir=tmp_path, wa_to=OWNER, wa_verify_token="vtok", meta_app_secret=SECRET, _env_file=None
    )
    wa = FakeWhatsApp()
    regen: list = []
    return TestClient(create_app(settings, wa=wa, run_regen=regen.append)), wa, regen


def payload(value, kind="button", sender=OWNER):
    if kind == "button":
        msg = {"from": sender, "type": "interactive",
               "interactive": {"type": "button_reply", "button_reply": {"id": value, "title": "x"}}}
    else:
        msg = {"from": sender, "type": "text", "text": {"body": value}}
    return {"entry": [{"changes": [{"value": {"messages": [msg]}}]}]}


def post(client, body, secret=SECRET):
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/webhook", content=raw, headers={"X-Hub-Signature-256": sig})


def test_health(tmp_path):
    client, _, _ = make_client(tmp_path)
    assert client.get("/health").json() == {"ok": True}


def test_verify_handshake(tmp_path):
    client, _, _ = make_client(tmp_path)
    ok = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "vtok", "hub.challenge": "1234"})
    assert ok.status_code == 200 and ok.text == "1234"
    bad = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1234"})
    assert bad.status_code == 403


def test_verify_rejected_when_token_unconfigured(tmp_path):
    settings = Settings(data_dir=tmp_path, _env_file=None)
    client = TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None))
    resp = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"})
    assert resp.status_code == 403


def test_webhook_rejects_bad_signature(tmp_path):
    make_day(tmp_path)
    client, wa, regen = make_client(tmp_path)
    resp = post(client, payload("approve_all:2026-11-04"), secret="wrong")
    assert resp.status_code == 403
    assert "decision" not in store.item_status(tmp_path, D)["story_1"]
    assert wa.sent == [] and regen == []
    assert client.post("/webhook", json=payload("x")).status_code == 403


def test_webhook_ignores_other_numbers(tmp_path):
    make_day(tmp_path)
    client, wa, regen = make_client(tmp_path)
    assert post(client, payload("approve_all:2026-11-04", sender="90500")).status_code == 200
    assert "decision" not in store.item_status(tmp_path, D)["story_1"]
    assert wa.sent == []


def test_approve_all_marks_every_ready_story(tmp_path):
    make_day(tmp_path, posts=1)
    client, wa, _ = make_client(tmp_path)
    assert post(client, payload("approve_all:2026-11-04")).status_code == 200
    st = store.item_status(tmp_path, D)
    assert st["story_1"]["decision"] == st["story_2"]["decision"] == "approved"
    assert "decision" not in st["post_1"]  # posts are approved in chat
    assert wa.sent == [("send_text", ("✅ Onaylandı efendim",))]


def test_reject_single_item(tmp_path):
    make_day(tmp_path)
    client, wa, _ = make_client(tmp_path)
    post(client, payload("reject:2026-11-04:story_2"))
    st = store.item_status(tmp_path, D)
    assert st["story_2"]["decision"] == "rejected" and "decision" not in st["story_1"]
    assert wa.sent == [("send_text", ("❌ Reddedildi efendim",))]


def test_malformed_button_is_ignored(tmp_path):
    make_day(tmp_path)
    client, wa, regen = make_client(tmp_path)
    assert post(client, payload("approve:not-a-date:story_1")).status_code == 200
    assert wa.sent == [] and regen == []


def test_regen_then_note_text_triggers_run_regen(tmp_path):
    make_day(tmp_path)
    client, wa, regen = make_client(tmp_path)
    post(client, payload("regen:2026-11-04:story_1"))
    assert regen == [] and "story_1" in store.item_status(tmp_path, D)
    post(client, payload("daha güneşli olsun", kind="text"))
    assert regen == [D]
    assert "story_1" not in store.item_status(tmp_path, D)
    assert store.load_plan(tmp_path, D).items[0].scene.setting.endswith("creator note: daha güneşli olsun")
    assert wa.sent[-1] == ("send_text", ("🔄 Yeniden üretiliyor efendim…",))
    post(client, payload("başka bir şey", kind="text"))  # nothing pending any more
    assert regen == [D]


def test_regen_with_no_note_word(tmp_path):
    make_day(tmp_path)
    client, _, regen = make_client(tmp_path)
    post(client, payload("regen:2026-11-04:story_1"))
    post(client, payload("yok", kind="text"))
    assert regen == [D]
    assert store.load_plan(tmp_path, D).items[0].scene.setting == "street"


def test_text_without_pending_does_nothing(tmp_path):
    client, wa, regen = make_client(tmp_path)
    assert post(client, payload("merhaba", kind="text")).status_code == 200
    assert regen == []
    assert [s[0] for s in wa.sent] == ["send_text"]  # no ready items: only the (empty) summary is resent
