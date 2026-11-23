from datetime import datetime, timezone

from fakes import FakeWhatsApp
from fastapi.testclient import TestClient
from test_trends_report import _idea

from keira.app import create_app
from keira.config import Settings
from keira.trends.models import TrendReport
from keira.trends.report import save_report

ADMIN = {"Authorization": "Bearer adm"}


def _client(tmp_path):
    s = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, admin_token="adm")
    return TestClient(create_app(s, wa=FakeWhatsApp(), run_regen=lambda d: None))


def test_admin_trends_requires_admin(tmp_path):
    assert _client(tmp_path).get("/admin/trends").status_code == 403


def test_admin_trends_lists_weeks_with_report_link(tmp_path):
    t = datetime(2026, 11, 15, 1, tzinfo=timezone.utc)
    save_report(tmp_path, TrendReport(
        week="2026-11-15", token="tok123", status="partial", started_at=t, finished_at=t, attempts=1,
        notes=["n"], ideas=[_idea(1, analysed=True), _idea(2)], spent_usd=0.75, failure=None,
    ))
    body = _client(tmp_path).get("/admin/trends", headers=ADMIN).json()
    week = body["weeks"][0]
    assert week["week"] == "2026-11-15" and week["status"] == "partial"
    assert week["ideas"] == 2 and week["analysed"] == 1 and week["spent_usd"] == 0.75
    assert week["url"] == "https://k.example/trends/2026-11-15?t=tok123"
    assert week["notes"] == ["n"]
