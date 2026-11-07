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
from keira.trends import announce, scan
from keira.trends.models import TrendIdea, TrendReport
from keira.trends.report import load_report, save_report, trends_dir
from keira.whatsapp import WhatsAppError

WEEK = "2026-11-08"  # a Sunday
SUNDAY_10_TR = datetime(2026, 11, 8, 7, 0, tzinfo=timezone.utc)
WAIT = "📊 Trend raporu hâlâ hazırlanıyor, bitince linki atacağım."
NO_TOKEN = "⚠️ APIFY_TOKEN yok, trend taraması yapılamadı."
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


# --- announcement ---------------------------------------------------------------------------


def test_trend_week_is_the_tr_sunday():
    assert announce.trend_week(utc(2026, 11, 8, 1)) == WEEK  # Sunday 04:00 TR
    assert announce.trend_week(utc(2026, 11, 7, 21, 30)) == WEEK  # Sunday 00:30 TR, Saturday in UTC
    assert announce.trend_week(utc(2026, 11, 11, 12)) == WEEK  # Wednesday: this week's Sunday
    assert announce.trend_week(utc(2026, 11, 7, 20)) == "2026-11-01"  # Saturday 23:00 TR


def test_sunday_morning_sends_summary_then_trend_link(tmp_path):
    _sunday_day(tmp_path)
    save_report(tmp_path, _report())
    wa = FakeWhatsApp()
    jobs.run_job("morning", settings_for(tmp_path), _deps(wa), SUNDAY_10_TR)
    assert [m for m, _ in wa.sent] == ["send_template", "send_text", "send_buttons", "send_text"]
    assert wa.sent[1][1] == ("OZET",)
    last = wa.sent[3][1][0]
    assert last.startswith("📊 Haftanın trend raporu hazır: 4 trend")
    assert "https://k.example/trends/2026-11-08?t=tok" in last
    assert load_report(tmp_path, WEEK).announced_at == SUNDAY_10_TR


def test_announce_even_when_summary_already_seen(tmp_path):
    d = _sunday_day(tmp_path)
    (store.day_dir(tmp_path, d) / "summary_seen").touch()
    save_report(tmp_path, _report())
    wa = FakeWhatsApp()
    jobs.run_job("morning", settings_for(tmp_path), _deps(wa), SUNDAY_10_TR)
    assert len(wa.sent) == 1 and _texts(wa)[0].startswith("📊 Haftanın trend raporu hazır")


def test_weekday_morning_sends_no_trend_message(tmp_path):
    save_report(tmp_path, _report())
    wa = FakeWhatsApp()
    jobs.run_job("morning", settings_for(tmp_path, apify_token="x"), _deps(wa), utc(2026, 11, 11, 7))
    assert not any("Trend" in t for t in _texts(wa))
    assert load_report(tmp_path, WEEK).announced_at is None


def test_not_ready_sends_wait_message_then_link_after_scan(tmp_path):
    s = settings_for(tmp_path, apify_token="x")
    wa = FakeWhatsApp()
    announce.announce_due(s, wa, SUNDAY_10_TR, scan_running=True)
    assert _texts(wa) == [WAIT]
    stub = load_report(tmp_path, WEEK)
    assert stub.status == "running" and stub.announce_pending and stub.attempts == 0
    assert stub.week_started_at is None and stub.token

    def fake_scan(week, now, force):
        report = _report(token=stub.token, announce_pending=load_report(tmp_path, week).announce_pending)
        save_report(tmp_path, report)
        return report

    jobs.run_job("trend_scan", s, _deps(wa, fake_scan), utc(2026, 11, 8, 8))
    assert _texts(wa)[-1].startswith("📊 Haftanın trend raporu hazır")
    final = load_report(tmp_path, WEEK)
    assert final.announced_at is not None and not final.announce_pending


def test_running_report_with_scan_lock_gets_wait_message_once(tmp_path):
    save_report(tmp_path, _report("running", started_at=utc(2026, 11, 8, 6), finished_at=None))
    s = settings_for(tmp_path, apify_token="x")
    wa = FakeWhatsApp()
    announce.announce_due(s, wa, SUNDAY_10_TR, scan_running=True)
    announce.announce_due(s, wa, SUNDAY_10_TR, scan_running=True)  # already pending: no second wait text
    assert _texts(wa) == [WAIT]
    assert load_report(tmp_path, WEEK).announce_pending


def test_fresh_running_report_without_scan_lock_is_a_dead_scan(tmp_path):
    save_report(tmp_path, _report("running", started_at=utc(2026, 11, 8, 6, 30), finished_at=None))
    wa = FakeWhatsApp()
    announce.announce_due(settings_for(tmp_path, apify_token="x"), wa, SUNDAY_10_TR)  # 30 min old, lock free
    assert _texts(wa) == [scan.SCAN_FAILED_NOTE.format(reason="tarama tamamlanamadı")]
    assert load_report(tmp_path, WEEK).status == "failed"


def test_finished_report_is_announced_even_while_lock_is_held(tmp_path):
    save_report(tmp_path, _report("partial"))
    wa = FakeWhatsApp()
    announce.announce_due(settings_for(tmp_path), wa, SUNDAY_10_TR, scan_running=True)
    assert _texts(wa)[0].startswith("📊 Haftanın trend raporu hazır")
    assert load_report(tmp_path, WEEK).announced_at == SUNDAY_10_TR


def test_stale_running_report_sends_failure_note(tmp_path):
    save_report(tmp_path, _report("running", started_at=utc(2026, 11, 8, 4, 59), finished_at=None))
    wa = FakeWhatsApp()
    announce.announce_due(settings_for(tmp_path, apify_token="x"), wa, SUNDAY_10_TR)
    assert _texts(wa) == [scan.SCAN_FAILED_NOTE.format(reason="tarama tamamlanamadı")]
    stored = load_report(tmp_path, WEEK)
    assert stored.status == "failed" and stored.announced_at == SUNDAY_10_TR and not stored.announce_pending


def test_no_report_and_no_scan_running_sends_failure_note(tmp_path):
    wa = FakeWhatsApp()
    jobs.run_job("morning", settings_for(tmp_path, apify_token="x"), _deps(wa), SUNDAY_10_TR)
    assert _texts(wa)[-1] == scan.SCAN_FAILED_NOTE.format(reason="tarama tamamlanamadı")
    stored = load_report(tmp_path, WEEK)
    assert stored.status == "failed" and stored.announced_at is not None


def test_morning_with_scan_in_progress_sends_wait_text(tmp_path):
    wa = FakeWhatsApp()
    lock = jobs._LOCKS["trend_scan"]
    lock.acquire()
    try:
        jobs.run_job("morning", settings_for(tmp_path, apify_token="x"), _deps(wa), SUNDAY_10_TR)
    finally:
        lock.release()
    assert _texts(wa)[-1] == WAIT
    assert load_report(tmp_path, WEEK).announce_pending


def test_announcement_does_not_overwrite_a_newer_report(tmp_path):
    save_report(tmp_path, _report())

    class SavingWhatsApp(FakeWhatsApp):
        def send_text(self, text):
            super().send_text(text)
            newer = load_report(tmp_path, WEEK)
            newer.notes.append("saved meanwhile")
            save_report(tmp_path, newer)

    announce.announce_due(settings_for(tmp_path), SavingWhatsApp(), SUNDAY_10_TR)
    stored = load_report(tmp_path, WEEK)
    assert stored.notes == ["saved meanwhile"] and stored.announced_at == SUNDAY_10_TR


def test_failed_scan_sends_failure_note(tmp_path):
    save_report(tmp_path, _report("failed", failure="Apify verisi alınamadı"))
    wa = FakeWhatsApp()
    announce.announce_due(settings_for(tmp_path), wa, SUNDAY_10_TR)
    assert _texts(wa) == [scan.SCAN_FAILED_NOTE.format(reason="Apify verisi alınamadı")]


def test_announced_only_once(tmp_path):
    save_report(tmp_path, _report())
    s = settings_for(tmp_path)
    wa = FakeWhatsApp()
    announce.announce_due(s, wa, SUNDAY_10_TR)
    announce.announce_due(s, wa, SUNDAY_10_TR)
    announce.flush_pending(s, wa)
    announce.after_scan(s, wa, load_report(tmp_path, WEEK))
    assert len(wa.sent) == 1


def _signed_post(client, sender=OWNER, text="merhaba"):
    body = {"entry": [{"changes": [{"value": {"messages": [
        {"from": sender, "type": "text", "text": {"body": text}}]}}]}]}
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/webhook", content=raw, headers={"X-Hub-Signature-256": sig})


def test_whatsapp_failure_keeps_pending_and_webhook_flushes(tmp_path):
    save_report(tmp_path, _report())
    s = settings_for(tmp_path, wa_to=OWNER, meta_app_secret=SECRET)
    announce.announce_due(s, FakeWhatsApp(fail_on={"send_text": WhatsAppError("down")}), SUNDAY_10_TR)
    stored = load_report(tmp_path, WEEK)
    assert stored.announce_pending and stored.announced_at is None

    wa = FakeWhatsApp()
    client = TestClient(create_app(s, wa=wa, run_regen=lambda d: None))
    assert _signed_post(client, sender="000").status_code == 200  # a stranger does not trigger it
    assert not any(t.startswith("📊") for t in _texts(wa))
    assert _signed_post(client).status_code == 200
    assert _texts(wa)[-1].startswith("📊 Haftanın trend raporu hazır")
    stored = load_report(tmp_path, WEEK)
    assert not stored.announce_pending and stored.announced_at is not None


def test_webhook_flush_failure_never_breaks_webhook(tmp_path, monkeypatch):
    s = settings_for(tmp_path, wa_to=OWNER, meta_app_secret=SECRET)

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(announce, "flush_pending", boom)
    client = TestClient(create_app(s, wa=FakeWhatsApp(), run_regen=lambda d: None))
    assert _signed_post(client).json() == {"ok": True}


def test_pending_failed_report_flushes_failure_note(tmp_path):
    save_report(tmp_path, _report("failed", failure="x", announce_pending=True))
    wa = FakeWhatsApp()
    announce.flush_pending(settings_for(tmp_path), wa)
    assert _texts(wa) == [scan.SCAN_FAILED_NOTE.format(reason="x")]
    assert not load_report(tmp_path, WEEK).announce_pending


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


def test_missing_apify_token_alerts_once(tmp_path):
    s = settings_for(tmp_path)
    wa = FakeWhatsApp()
    jobs.run_job("trend_scan", s, _deps(wa), utc(2026, 11, 8, 1))
    jobs.run_job("trend_scan", s, _deps(wa), utc(2026, 11, 8, 4))
    assert _texts(wa) == [NO_TOKEN]
    announce.announce_due(s, wa, SUNDAY_10_TR)  # no token, no report: nothing to wait for
    assert _texts(wa) == [NO_TOKEN]
    jobs.run_job("trend_scan", s, _deps(wa), utc(2026, 11, 15, 1))  # next week alerts again
    assert _texts(wa) == [NO_TOKEN, NO_TOKEN]


def test_missing_apify_token_alert_retried_when_send_fails(tmp_path):
    s = settings_for(tmp_path)
    wa = FakeWhatsApp(fail_on={"send_text": WhatsAppError("down")})
    jobs.run_job("trend_scan", s, _deps(wa), utc(2026, 11, 8, 1))
    assert not (trends_dir(tmp_path, WEEK) / "no_apify_token_alerted").exists()
    wa.fail_on.clear()
    jobs.run_job("trend_scan", s, _deps(wa), utc(2026, 11, 8, 4))
    assert _texts(wa) == [NO_TOKEN, NO_TOKEN]  # the failed send, then the retry
    assert (trends_dir(tmp_path, WEEK) / "no_apify_token_alerted").exists()


# --- scan_week and the announcement stub ----------------------------------------------------


class _NoGuard:
    def can_spend(self, *a):
        return False


def test_scan_week_treats_announcement_stub_as_fresh_and_keeps_pending(tmp_path):
    s = settings_for(tmp_path, apify_token="x")
    announce.announce_due(s, FakeWhatsApp(), SUNDAY_10_TR, scan_running=True)
    stub = load_report(tmp_path, WEEK)
    # minutes after the stub: a real scan still starts (here it is refused by the budget guard)
    report = scan.scan_week(WEEK, utc(2026, 11, 8, 7, 5), data_dir=tmp_path, apify=None, claude=None, fal=None,
                            guard=_NoGuard())
    assert report.status == "failed" and report.attempts == 1
    assert report.token == stub.token and report.announce_pending
    assert report.week_started_at == utc(2026, 11, 8, 7, 5)


def test_scan_save_keeps_pending_flag_set_meanwhile(tmp_path):
    report = _report("running", finished_at=None)
    save_report(tmp_path, report)
    on_disk = load_report(tmp_path, WEEK)
    on_disk.announce_pending = True  # announce_due ran while the scan held its own copy
    save_report(tmp_path, on_disk)
    scan._save(tmp_path, report)
    assert load_report(tmp_path, WEEK).announce_pending and report.announce_pending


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


def test_admin_analysis_keeps_announcement_fields_set_meanwhile(tmp_path):
    save_report(tmp_path, _report())

    def analyze_while_announcing(report, idea):
        announce.announce_due(settings_for(tmp_path), FakeWhatsApp(), SUNDAY_10_TR)  # runs during the analysis
        idea.analysis_note = "inceleme yapılamadı"
        return True

    client = _client(tmp_path, analyze=analyze_while_announcing)
    assert client.post(f"/admin/trends/{WEEK}/analyze/idea-1", headers={"Authorization": "Bearer adm"}).status_code == 200
    stored = load_report(tmp_path, WEEK)
    assert stored.ideas[1].analysis_note == "inceleme yapılamadı"
    assert stored.announced_at == SUNDAY_10_TR and not stored.announce_pending


def _analyze_with(tmp_path, guard):
    report = _report()
    wa, apify, claude = FakeWhatsApp(), FakeApify({}), FakeClaude([])
    done = jobs.analyze_trend_idea(
        settings_for(tmp_path), wa, report, report.ideas[1], SUNDAY_10_TR,
        apify=apify, claude=claude, fal=FakeGateway([]), guard=guard,
    )
    return done, wa, apify, claude, report


def test_admin_analysis_refused_by_budget_guard_makes_no_paid_call(tmp_path):
    done, wa, apify, claude, report = _analyze_with(tmp_path, _NoGuard())
    assert done is False and apify.calls == [] and claude.calls == []
    assert _texts(wa) == ["⚠️ Trend incelemesi yapılmadı: bütçe limiti."]
    assert report.ideas[1].analysis_note is None and load_report(tmp_path, WEEK) is None


class _YesGuard:
    def can_spend(self, *a):
        return True


def test_admin_analysis_refused_by_weekly_trend_limit(tmp_path):
    row = {"ts": utc(2026, 11, 8, 2).isoformat(), "service": "apify", "kind": "trends", "usd": 4.99, "label": "x"}
    (tmp_path / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    done, wa, apify, claude, _ = _analyze_with(tmp_path, _YesGuard())
    assert done is False and apify.calls == [] and claude.calls == []
    assert _texts(wa) == ["⚠️ Trend incelemesi yapılmadı: bütçe limiti."]
