import json

from fakes import FakeWhatsApp
from fastapi.testclient import TestClient

from keira.app import create_app
from keira.config import Settings

ADMIN = {"Authorization": "Bearer adm"}


def _client(tmp_path):
    s = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    return TestClient(create_app(s, wa=FakeWhatsApp(), run_regen=lambda d: None))


def test_spend_route_requires_admin_and_validates_month(tmp_path):
    client = _client(tmp_path)
    assert client.get("/admin/spend/2026-11").status_code == 403
    assert client.get("/admin/spend/nope", headers=ADMIN).status_code == 400
    assert client.get("/admin/spend/2026-13", headers=ADMIN).status_code == 400
    body = client.get("/admin/spend/2026-11", headers=ADMIN).json()
    assert body["month"] == "2026-11" and body["total_usd"] == 0 and body["by_kind"] == {}


def test_spend_route_reads_ledger(tmp_path):
    row = {"ts": "2026-11-05T19:00:00+00:00", "usd": 1.234, "kind": "reels_video"}
    (tmp_path / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    body = _client(tmp_path).get("/admin/spend/2026-11", headers=ADMIN).json()
    assert body["by_kind"] == {"reels_video": 1.23} and body["remaining_usd"] == 98.77
