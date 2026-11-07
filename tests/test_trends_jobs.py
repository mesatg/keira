import hashlib
import hmac
import json
from datetime import date, datetime, time, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from daydata import make_day
from fakes import FakeApify, FakeClaude, FakeGateway, FakeInstagram, FakeWhatsApp
from fastapi.testclient import TestClient

from keira import jobs, store
from keira.app import create_app
from keira.config import Settings
from keira.trends.models import TrendIdea, TrendReport
from keira.trends.report import load_report, save_report, trend_week, trends_dir

WEEK = "2026-11-08"  # a Sunday
SUNDAY_10_TR = datetime(2026, 11, 8, 7, 0, tzinfo=timezone.utc)
OWNER = "905551112233"
SECRET = "app-secret"


def settings_for(tmp_path, **kw):
    return Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, **kw)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def _idea(i: int) -> TrendIdea:
    return TrendIdea(
        id=f"idea-{i}", title=f"Idea {i}", kind="hashtag", signals=[], countries=["US"], regions=["us"],
        platforms=["tiktok"], score=90 - i, score_parts={}, lifecycle="rising",
    )


def _report(status="done", **kw) -> TrendReport:
    fields = dict(
        week=WEEK, token="tok", status=status, started_at=utc(2026, 11, 8, 1), finished_at=utc(2026, 11, 8, 2),
        attempts=1, notes=[], ideas=[_idea(i) for i in range(4)], spent_usd=1.0,
    )
    fields.update(kw)
    return TrendReport(**fields)


def _texts(wa):
    return [args[0] for m, args in wa.sent if m == "send_text"]


def _deps(wa, scan_fn=None):
    return jobs.Deps(wa=wa, ig=FakeInstagram(), run_day=lambda d: None, run_regen=lambda d: None, scan=scan_fn)


def _sunday_day(tmp_path):
    d = date(2026, 11, 8)
    make_day(tmp_path, d, stories=(time(8),) * 2)
    (store.day_dir(tmp_path, d) / "summary_tr.md").write_text("OZET", encoding="utf-8")
    return d


# --- the trend scan stays silent on WhatsApp ------------------------------------------------


def test_trend_week_is_the_tr_sunday():
    assert trend_week(utc(2026, 11, 8, 1)) == WEEK  # Sunday 04:00 TR
    assert trend_week(utc(2026, 11, 7, 21, 30)) == WEEK  # Sunday 00:30 TR, Saturday in UTC
    assert trend_week(utc(2026, 11, 11, 12)) == WEEK  # Wednesday: this week's Sunday
    assert trend_week(utc(2026, 11, 7, 20)) == "2026-11-01"  # Saturday 23:00 TR


def test_sunday_morning_sends_no_trend_message(tmp_path):
    _sunday_day(tmp_path)
    save_report(tmp_path, _report())
    wa = FakeWhatsApp()
    jobs.run_job("morning", settings_for(tmp_path, apify_token="x"), _deps(wa), SUNDAY_10_TR)
    assert [m for m, _ in wa.sent] == ["send_template", "send_text", "send_buttons"]
    assert not any("rend" in t for t in _texts(wa))


def test_sunday_morning_without_report_sends_nothing_about_trends(tmp_path):
    wa = FakeWhatsApp()
    jobs.run_job("morning", settings_for(tmp_path, apify_token="x"), _deps(wa), SUNDAY_10_TR)
    assert not any("rend" in t for t in _texts(wa))
    assert load_report(tmp_path, WEEK) is None


def test_finished_scan_sends_nothing(tmp_path):
    wa = FakeWhatsApp()

    def fake_scan(week, now, force):
        report = _report()
        save_report(tmp_path, report)
        return report

    jobs.run_job("trend_scan", settings_for(tmp_path, apify_token="x"), _deps(wa, fake_scan), utc(2026, 11, 8, 8))
    assert wa.sent == []


def test_failed_scan_sends_nothing(tmp_path):
    wa = FakeWhatsApp()
    jobs.run_job(
        "trend_scan", settings_for(tmp_path, apify_token="x"), _deps(wa, lambda w, n, f: _report("failed")),
        utc(2026, 11, 8, 1),
    )
    assert wa.sent == []


def _signed_post(client, sender=OWNER, text="merhaba"):
    body = {"entry": [{"changes": [{"value": {"messages": [
        {"from": sender, "type": "text", "text": {"body": text}}]}}]}]}
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/webhook", content=raw, headers={"X-Hub-Signature-256": sig})


def test_owner_message_sends_no_trend_link(tmp_path):
    save_report(tmp_path, _report())
    s = settings_for(tmp_path, wa_to=OWNER, meta_app_secret=SECRET)
    wa = FakeWhatsApp()
    client = TestClient(create_app(s, wa=wa, run_regen=lambda d: None))
    assert _signed_post(client).json() == {"ok": True}
    assert not any(t.startswith("📊") for t in _texts(wa))


def test_announce_module_is_gone():
    import importlib.util

    assert importlib.util.find_spec("keira.trends.announce") is None


# --- scheduling -----------------------------------------------------------------------------


def test_trend_scan_triggers_sunday_04_and_07_tr():
    scheduler = BackgroundScheduler()
    jobs.schedule_all(scheduler, Settings(_env_file=None), _deps(FakeWhatsApp()))
    registered = {j.id: j for j in scheduler.get_jobs()}
    for job_id, hour in (("trend_scan", "4"), ("trend_scan_retry", "7")):
        trigger = registered[job_id].trigger
        assert isinstance(trigger, CronTrigger) and str(trigger.timezone) == "Europe/Istanbul"
        field = {n: str(trigger.fields[trigger.FIELD_NAMES.index(n)]) for n in ("day_of_week", "hour", "minute")}
        assert field == {"day_of_week": "sun", "hour": hour, "minute": "0"}
        assert registered[job_id].misfire_grace_time == 3600
    assert "trend_scan" in jobs.JOB_NAMES


def test_trend_scan_job_calls_scan_for_the_week(tmp_path):
    calls = []

    def fake_scan(week, now, force):
        calls.append((week, now, force))
        return _report()

    jobs.run_job("trend_scan", settings_for(tmp_path), _deps(FakeWhatsApp(), fake_scan), utc(2026, 11, 8, 1))
    assert calls == [(WEEK, utc(2026, 11, 8, 1), False)]


def test_missing_apify_token_sends_nothing(tmp_path):
    wa = FakeWhatsApp()
    jobs.run_job("trend_scan", settings_for(tmp_path), _deps(wa), utc(2026, 11, 8, 1))
    assert wa.sent == []
    assert not (tmp_path / "trends").exists()


class _NoGuard:
    def can_spend(self, *a):
        return False


# --- web routes -----------------------------------------------------------------------------


def _client(tmp_path, *, scan_fn=None, analyze=None, admin_token="adm"):
    s = settings_for(tmp_path, admin_token=admin_token)
    return TestClient(create_app(s, wa=FakeWhatsApp(), run_regen=lambda d: None, scan=scan_fn, analyze=analyze))


def test_report_page_requires_token(tmp_path):
    save_report(tmp_path, _report())
    client = _client(tmp_path)
    assert client.get(f"/trends/{WEEK}").status_code == 404
    assert client.get(f"/trends/{WEEK}?t=nope").status_code == 404
    assert client.get("/trends/2026-11-01?t=tok").status_code == 404
    ok = client.get(f"/trends/{WEEK}?t=tok")
    assert ok.status_code == 200 and "Trend raporu 2026-11-08" in ok.text


def test_index_with_any_valid_token_lists_every_week(tmp_path):
    save_report(tmp_path, _report())
    save_report(tmp_path, _report(week="2026-11-01", token="other"))
    client = _client(tmp_path)
    assert client.get("/trends").status_code == 404
    assert client.get("/trends?t=nope").status_code == 404
    for t in ("tok", "other"):
        page = client.get(f"/trends?t={t}")
        assert page.status_code == 200
        assert f"/trends/{WEEK}?t=tok" in page.text
        assert "/trends/2026-11-01?t=other" in page.text


def test_frame_route_rejects_traversal(tmp_path):
    save_report(tmp_path, _report())
    frames = trends_dir(tmp_path, WEEK) / "frames" / "idea-1"
    frames.mkdir(parents=True)
    (frames / "frame_0.jpg").write_bytes(b"\xff\xd8jpg")
    client = _client(tmp_path)
    ok = client.get(f"/trends/{WEEK}/frames/idea-1/frame_0.jpg?t=tok")
    assert ok.status_code == 200 and ok.content == b"\xff\xd8jpg" and ok.headers["content-type"] == "image/jpeg"
    assert client.get(f"/trends/{WEEK}/frames/idea-1/frame_0.jpg?t=nope").status_code == 404
    assert client.get(f"/trends/{WEEK}/frames/idea-1/frame_9.jpg?t=tok").status_code == 404
    assert client.get(f"/trends/{WEEK}/frames/idea-1/..%2F..%2Freport.json?t=tok").status_code == 404
    assert client.get(f"/trends/{WEEK}/frames/idea-1/../../report.json?t=tok").status_code == 404
    assert client.get(f"/trends/{WEEK}/frames/..%2Fidea-1/report.json?t=tok").status_code == 404


def test_admin_scan_requires_admin(tmp_path):
    calls = []

    def fake_scan(week, now, force):
        calls.append(force)
        return _report()

    client = _client(tmp_path, scan_fn=fake_scan)
    assert client.post("/admin/trends/scan").status_code == 403
    assert client.post("/admin/trends/scan", headers={"Authorization": "Bearer nope"}).status_code == 403
    assert calls == []
    ok = client.post("/admin/trends/scan?force=true", headers={"Authorization": "Bearer adm"})
    assert ok.status_code == 200 and calls == [True]


def test_admin_scan_not_configured_or_running(tmp_path):
    assert _client(tmp_path).post("/admin/trends/scan", headers={"Authorization": "Bearer adm"}).status_code == 503
    client = _client(tmp_path, scan_fn=lambda w, n, f: _report())
    lock = jobs._LOCKS["trend_scan"]
    lock.acquire()
    try:
        busy = client.post("/admin/trends/scan", headers={"Authorization": "Bearer adm"})
    finally:
        lock.release()
    assert busy.status_code == 409


def test_admin_analyze_one_idea_saves_report(tmp_path):
    save_report(tmp_path, _report())
    seen = []

    def fake_analyze(report, idea):
        seen.append(idea.id)
        idea.analysis_note = "inceleme yapılamadı"
        return idea.id == "idea-1"  # idea-2: refused by the budget, nothing saved

    client = _client(tmp_path, analyze=fake_analyze)
    h = {"Authorization": "Bearer adm"}
    assert client.post(f"/admin/trends/{WEEK}/analyze/idea-1").status_code == 403
    assert client.post(f"/admin/trends/{WEEK}/analyze/nope", headers=h).status_code == 404
    assert client.post("/admin/trends/2026-11-01/analyze/idea-1", headers=h).status_code == 404
    lock = jobs._LOCKS["trend_scan"]
    lock.acquire()
    try:
        assert client.post(f"/admin/trends/{WEEK}/analyze/idea-1", headers=h).status_code == 409
    finally:
        lock.release()
    ok = client.post(f"/admin/trends/{WEEK}/analyze/idea-1", headers=h)
    assert ok.status_code == 200 and seen == ["idea-1"]
    assert load_report(tmp_path, WEEK).ideas[1].analysis_note == "inceleme yapılamadı"
    assert client.post(f"/admin/trends/{WEEK}/analyze/idea-2", headers=h).status_code == 200
    assert seen == ["idea-1", "idea-2"] and load_report(tmp_path, WEEK).ideas[2].analysis_note is None


def test_admin_analyze_refused_by_budget_answers_in_the_response(tmp_path):
    save_report(tmp_path, _report())
    row = {"ts": utc(2026, 11, 8, 2).isoformat(), "service": "apify", "kind": "trends", "usd": 19.99, "label": "x"}
    (tmp_path / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    seen = []
    s = settings_for(tmp_path, admin_token="adm")
    wa = FakeWhatsApp()
    client = TestClient(create_app(s, wa=wa, run_regen=lambda d: None, analyze=lambda r, i: seen.append(i.id)))
    res = client.post(f"/admin/trends/{WEEK}/analyze/idea-1", headers={"Authorization": "Bearer adm"})
    assert res.status_code == 200 and res.json() == {"ok": False, "reason": "budget"}
    assert seen == [] and wa.sent == []


def _analyze_with(tmp_path, guard):
    report = _report()
    apify, claude = FakeApify({}), FakeClaude([])
    done = jobs.analyze_trend_idea(
        settings_for(tmp_path), report, report.ideas[1], SUNDAY_10_TR,
        apify=apify, claude=claude, fal=FakeGateway([]), guard=guard,
    )
    return done, apify, claude, report


def test_admin_analysis_refused_by_budget_guard_makes_no_paid_call(tmp_path):
    done, apify, claude, report = _analyze_with(tmp_path, _NoGuard())
    assert done is False and apify.calls == [] and claude.calls == []
    assert report.ideas[1].analysis_note is None and load_report(tmp_path, WEEK) is None
    assert not jobs.trend_analysis_allowed(settings_for(tmp_path), report, report.ideas[1], SUNDAY_10_TR, _NoGuard())


class _YesGuard:
    def can_spend(self, *a):
        return True


def test_admin_analysis_refused_by_weekly_trend_limit(tmp_path):
    row = {"ts": utc(2026, 11, 8, 2).isoformat(), "service": "apify", "kind": "trends", "usd": 4.99, "label": "x"}
    (tmp_path / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    done, apify, claude, _ = _analyze_with(tmp_path, _YesGuard())
    assert done is False and apify.calls == [] and claude.calls == []
