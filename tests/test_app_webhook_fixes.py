from datetime import datetime, timedelta, timezone

from daydata import D, make_day
from fakes import FakeWhatsApp
from fastapi.testclient import TestClient
from test_app_webhook import OWNER, SECRET, make_client, payload, post

from keira import approval, store
from keira.app import create_app
from keira.config import Settings
from keira.whatsapp import WhatsAppError


def test_reply_failure_still_queues_regeneration(tmp_path):
    make_day(tmp_path)
    settings = Settings(data_dir=tmp_path, wa_to=OWNER, meta_app_secret=SECRET, _env_file=None)
    wa = FakeWhatsApp(fail_on={"send_text": WhatsAppError("down")})
    regen: list = []
    client = TestClient(create_app(settings, wa=wa, run_regen=regen.append))
    assert post(client, payload("regen:2026-11-04:story_1")).status_code == 200
    assert post(client, payload("güneşli", kind="text")).status_code == 200
    assert regen == [D]


def test_handler_exception_still_returns_200(tmp_path, monkeypatch):
    make_day(tmp_path)
    client, wa, regen = make_client(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(approval, "handle_incoming", boom)
    assert post(client, payload("approve_all:2026-11-04")).status_code == 200


def test_expired_pending_is_flushed_on_next_webhook(tmp_path):
    make_day(tmp_path)
    client, wa, regen = make_client(tmp_path)
    store.update_item(tmp_path, D, "story_1", decision="regenerate")
    approval.set_pending(tmp_path, D, "story_1", now=datetime.now(timezone.utc) - timedelta(minutes=40))
    post(client, payload("merhaba", kind="text"))
    assert regen == [D] and "story_1" not in store.item_status(tmp_path, D)
