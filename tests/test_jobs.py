import json
import os
import stat
from datetime import date, datetime, time, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from daydata import D, make_day
from fakes import FakeInstagram, FakeWhatsApp
from fastapi.testclient import TestClient

from keira import approval, jobs, store
from keira.app import create_app
from keira.config import Settings
from keira.instagram import InstagramError
from keira.whatsapp import WhatsAppError


def settings_for(tmp_path, **kw):
    return Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None, **kw)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def write_summary(tmp_path, text="OZET"):
    out = store.day_dir(tmp_path, D)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary_tr.md").write_text(text, encoding="utf-8")


def test_produce_target_across_dst_change(tmp_path):
    seen = []
    wa = FakeWhatsApp()
    # TR 07:00 = 04:00 UTC. 2026-11-01 is the LA DST change day.
    for now, expected in [
        (utc(2026, 10, 31, 4), date(2026, 10, 31)),
        (utc(2026, 11, 1, 4), date(2026, 11, 1)),
        (utc(2026, 11, 2, 4), date(2026, 11, 2)),
    ]:
        jobs.produce(settings_for(tmp_path), now, run_day=seen.append, wa=wa)
        assert seen[-1] == expected


def test_produce_issues_media_tokens(tmp_path):
    jobs.produce(
        settings_for(tmp_path), utc(2026, 11, 4, 4), run_day=lambda d: make_day(tmp_path, d), wa=FakeWhatsApp()
    )
    statuses = store.item_status(tmp_path, D)
    assert statuses and all(len(e["media_token"]) == 32 for e in statuses.values())


def test_produce_failure_alerts_and_does_not_raise(tmp_path):
    wa = FakeWhatsApp()

    def boom(d):
        raise RuntimeError("fal down")

    jobs.produce(settings_for(tmp_path), utc(2026, 11, 3, 4), run_day=boom, wa=wa)
    assert wa.sent[0][0] == "send_template" and "RuntimeError" in wa.sent[0][1][2][1]


def test_morning_order_template_summary_buttons(tmp_path):
    make_day(tmp_path, D, stories=(time(8),) * 5, posts=2)
    write_summary(tmp_path)
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert [m for m, _ in wa.sent] == ["send_template", "send_text", "send_buttons"]
    assert wa.sent[0][1] == ("keira_morning", "tr", ["5 story"])  # posts are handled in chat
    assert wa.sent[1][1] == ("OZET",)
    assert wa.sent[2][1] == (
        "Onay",
        [("approve_all:2026-11-04", "✅ Hepsini onayla"), ("review:2026-11-04", "👀 Tek tek bakayım")],
    )


def test_morning_story_only_count_line(tmp_path):
    make_day(tmp_path, D, posts=0)
    write_summary(tmp_path)
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert wa.sent[0][1][2] == ["2 story"]


def test_morning_template_failure_falls_back_and_continues(tmp_path):
    make_day(tmp_path, D)
    write_summary(tmp_path)
    wa = FakeWhatsApp(fail_on={"send_template": WhatsAppError("window")})
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert [m for m, _ in wa.sent] == ["send_template", "send_text", "send_text", "send_buttons"]
    assert wa.sent[1][1] == ("2 story",)


def test_morning_summary_failure_still_sends_buttons(tmp_path):
    make_day(tmp_path, D)
    write_summary(tmp_path)
    wa = FakeWhatsApp(fail_on={"send_text": WhatsAppError("x")})
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert wa.sent[-1][0] == "send_buttons"


def test_morning_without_ready_items_sends_failure_summary_only(tmp_path):
    make_day(tmp_path, D, ready=False)
    write_summary(tmp_path, "HATA OZET")
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert [m for m, _ in wa.sent] == ["send_template", "send_text"]  # alert, then the summary
    assert wa.sent[-1] == ("send_text", ("HATA OZET",))


def test_morning_target_is_istanbul_date_across_dst(tmp_path):
    # TR 10:00 is 00:00 PDT before the change and 23:00 PST the evening before after it.
    make_day(tmp_path, date(2026, 10, 30))
    make_day(tmp_path, date(2026, 11, 2))
    for d in (date(2026, 10, 30), date(2026, 11, 2)):
        out = store.day_dir(tmp_path, d)
        (out / "summary_tr.md").write_text(d.isoformat(), encoding="utf-8")
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 10, 30, 7))
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 2, 7))
    texts = [a[0] for m, a in wa.sent if m == "send_text"]
    assert texts == ["2026-10-30", "2026-11-02"]


def test_reminder_skipped_when_decision_exists(tmp_path):
    make_day(tmp_path, D)
    store.update_item(tmp_path, D, "story_1", decision="approved")
    wa = FakeWhatsApp()
    jobs.reminder(settings_for(tmp_path), wa, utc(2026, 11, 4, 13))
    assert wa.sent == []


def test_reminder_sent_when_no_decision(tmp_path):
    make_day(tmp_path, D)
    wa = FakeWhatsApp()
    jobs.reminder(settings_for(tmp_path), wa, utc(2026, 11, 4, 13))
    assert [m for m, _ in wa.sent] == ["send_text", "send_buttons"]


def test_publish_tick_passes_settings_and_regen(tmp_path, monkeypatch):
    captured = {}

    def fake_publish_due(now, **kw):
        captured.update(kw)
        return []

    monkeypatch.setattr(jobs, "publish_due", fake_publish_due)
    regen = lambda d: None  # noqa: E731
    s = settings_for(tmp_path, publish_posts=True)
    jobs.publish_tick(s, FakeInstagram(), FakeWhatsApp(), utc(2026, 11, 4, 16), run_regen=regen)
    assert captured["publish_posts"] is True
    assert captured["run_regen"] is regen
    assert captured["base_url"] == "https://k.example"
    assert captured["data_dir"] == tmp_path


def test_publish_tick_swallows_errors(tmp_path, monkeypatch):
    def boom(now, **kw):
        raise RuntimeError("x")

    monkeypatch.setattr(jobs, "publish_due", boom)
    jobs.publish_tick(settings_for(tmp_path), FakeInstagram(), FakeWhatsApp(), utc(2026, 11, 4, 16))


def test_regen_in_thread_runs_run_day_and_tokens(tmp_path):
    done = []

    def run(d):
        make_day(tmp_path, d)
        done.append(d)

    thread = jobs.regen_in_thread(settings_for(tmp_path), run, FakeWhatsApp())(D)
    thread.join(5)
    assert done == [D]
    assert all(e.get("media_token") for e in store.item_status(tmp_path, D).values())


def test_refresh_writes_token_file(tmp_path):
    jobs.refresh_ig_token(settings_for(tmp_path), FakeInstagram(), FakeWhatsApp(), utc(2026, 11, 3))
    path = tmp_path / "secrets" / "ig_token.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    assert body["access_token"] == "fake-refreshed-token"
    assert body["expires_at"].startswith("2027-01-02")
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def _token_file(tmp_path, expires_at):
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "ig_token.json").write_text(
        json.dumps({"access_token": "t", "expires_at": expires_at}), encoding="utf-8"
    )


def test_refresh_failure_alerts_when_near_expiry(tmp_path):
    _token_file(tmp_path, "2026-11-08T00:00:00+00:00")
    wa = FakeWhatsApp()
    ig = FakeInstagram(fail_on={"refresh_token": InstagramError("nope")})
    jobs.refresh_ig_token(settings_for(tmp_path), ig, wa, utc(2026, 11, 3))
    assert wa.sent and wa.sent[0][0] == "send_template" and wa.sent[0][1][0] == "keira_alert"


def test_refresh_failure_silent_when_far_from_expiry(tmp_path):
    _token_file(tmp_path, "2026-12-20T00:00:00+00:00")
    wa = FakeWhatsApp()
    ig = FakeInstagram(fail_on={"refresh_token": InstagramError("nope")})
    jobs.refresh_ig_token(settings_for(tmp_path), ig, wa, utc(2026, 11, 3))
    assert wa.sent == []


def test_story_insights_saved_for_published_stories(tmp_path):
    s = settings_for(tmp_path)
    make_day(tmp_path, D, stories=(time(8), time(11, 30)), posts=1)
    store.update_item(tmp_path, D, "story_1", published_id="m1")
    store.update_item(tmp_path, D, "post_1", published_id="m9")
    ig = FakeInstagram()
    jobs.collect_story_insights(s, ig, utc(D.year, D.month, D.day, 22))  # LA afternoon of D
    status = store.item_status(tmp_path, D)
    assert status["story_1"]["insights"]["reach"] == len("reach")
    assert status["story_1"]["insights_at"].startswith(f"{D.isoformat()}T22")
    assert "insights" not in status["story_2"]  # not published
    assert "insights" not in status["post_1"]  # posts are measured later, not here
    assert [c[1][0] for c in ig.calls] == ["m1"]


def test_story_insights_keep_last_values_when_story_expired(tmp_path):
    s = settings_for(tmp_path)
    make_day(tmp_path, D, stories=(time(8),))
    store.update_item(tmp_path, D, "story_1", published_id="m1", insights={"reach": 5}, insights_at="x")
    ig = FakeInstagram(fail_on={"media_insights": InstagramError("expired")})
    jobs.collect_story_insights(s, ig, utc(D.year, D.month, D.day, 22))
    assert store.item_status(tmp_path, D)["story_1"]["insights"] == {"reach": 5}


def test_schedule_all_registers_every_job():
    scheduler = BackgroundScheduler()
    deps = jobs.Deps(wa=FakeWhatsApp(), ig=FakeInstagram(), run_day=lambda d: None, run_regen=lambda d: None)
    jobs.schedule_all(scheduler, Settings(_env_file=None), deps)
    registered = {j.id: j for j in scheduler.get_jobs()}
    assert set(registered) == {
        "produce", "morning", "reminder", "publish", "refresh_ig_token", "story_insights", "trend_scan",
        "trend_scan_retry", "weekly_report", "media_watch",
    }
    for j in registered.values():
        assert j.coalesce is True and j.max_instances == 1
    for name, hour in (("produce", "7"), ("morning", "10"), ("reminder", "16")):
        trig = registered[name].trigger
        assert isinstance(trig, CronTrigger)
        assert str(trig.timezone) == "Europe/Istanbul"
        assert str(trig.fields[trig.FIELD_NAMES.index("hour")]) == hour
    assert isinstance(registered["publish"].trigger, IntervalTrigger)
    assert registered["publish"].trigger.interval.total_seconds() == 60
    weekly = registered["refresh_ig_token"].trigger
    assert isinstance(weekly, CronTrigger)
    assert str(weekly.fields[weekly.FIELD_NAMES.index("day_of_week")]) == "mon"
    hourly = registered["story_insights"].trigger
    assert isinstance(hourly, CronTrigger)
    assert str(hourly.fields[hourly.FIELD_NAMES.index("minute")]) == "30"


def admin_client(tmp_path, admin_token="adm"):
    s = settings_for(tmp_path, admin_token=admin_token)
    calls = []
    deps = jobs.Deps(wa=FakeWhatsApp(), ig=FakeInstagram(), run_day=calls.append, run_regen=lambda d: None)
    app = create_app(s, wa=deps.wa, run_regen=deps.run_regen, ig=deps.ig, run_day=deps.run_day)
    return TestClient(app), calls


def test_admin_run_rejects_wrong_and_missing_token(tmp_path):
    client, calls = admin_client(tmp_path)
    assert client.post("/admin/run/produce").status_code == 403
    assert client.post("/admin/run/produce", headers={"Authorization": "Bearer nope"}).status_code == 403
    assert calls == []


def test_admin_disabled_when_token_empty(tmp_path):
    client, _ = admin_client(tmp_path, admin_token="")
    assert client.post("/admin/run/produce", headers={"Authorization": "Bearer "}).status_code == 403


def test_admin_run_executes_job_and_rejects_unknown(tmp_path):
    client, calls = admin_client(tmp_path)
    ok = client.post("/admin/run/produce", headers={"Authorization": "Bearer adm"})
    assert ok.status_code == 200 and len(calls) == 1
    assert client.post("/admin/run/nope", headers={"Authorization": "Bearer adm"}).status_code == 404


def test_cron_jobs_have_misfire_grace():
    scheduler = BackgroundScheduler()
    deps = jobs.Deps(wa=FakeWhatsApp(), ig=FakeInstagram(), run_day=lambda d: None, run_regen=lambda d: None)
    jobs.schedule_all(scheduler, Settings(_env_file=None), deps)
    for j in scheduler.get_jobs():
        if j.id != "publish":
            assert j.misfire_grace_time == 3600, j.id


def test_publish_tick_defaults_to_no_posts(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(jobs, "publish_due", lambda now, **kw: captured.update(kw) or [])
    jobs.publish_tick(settings_for(tmp_path), FakeInstagram(), FakeWhatsApp(), utc(2026, 11, 4, 16))
    assert captured["publish_posts"] is False


def test_admin_bearer_with_non_ascii_is_403(tmp_path):
    client, calls = admin_client(tmp_path)
    resp = client.post("/admin/run/produce", headers={"Authorization": "Bearer ü".encode("utf-8")})
    assert resp.status_code == 403 and calls == []


def test_admin_run_conflicts_when_job_running(tmp_path):
    client, calls = admin_client(tmp_path)
    lock = jobs._LOCKS["produce"]
    lock.acquire()
    try:
        assert client.post("/admin/run/produce", headers={"Authorization": "Bearer adm"}).status_code == 409
    finally:
        lock.release()
    assert calls == []


def test_run_job_skips_when_lock_held(tmp_path):
    seen = []
    deps = jobs.Deps(wa=FakeWhatsApp(), ig=FakeInstagram(), run_day=seen.append, run_regen=lambda d: None)
    lock = jobs._LOCKS["produce"]
    lock.acquire()
    try:
        assert jobs.run_job("produce", settings_for(tmp_path), deps, utc(2026, 11, 4, 4)) is False
    finally:
        lock.release()
    assert seen == []
    assert jobs.run_job("produce", settings_for(tmp_path), deps, utc(2026, 11, 4, 4)) is True


def test_admin_status_needs_token_and_hides_media_tokens(tmp_path):
    from keira import store as st
    client, _ = admin_client(tmp_path)
    assert client.get("/admin/status/2026-11-04").status_code == 403
    st.mark_item(tmp_path, date(2026, 11, 4), "story_1", "ready")
    st.update_item(tmp_path, date(2026, 11, 4), "story_1", media_token="a" * 32)
    r = client.get("/admin/status/2026-11-04", headers={"Authorization": "Bearer adm"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"]["story_1"] == {"status": "ready"} and body["scheduler"] is None
    assert client.get("/admin/status/nope", headers={"Authorization": "Bearer adm"}).status_code == 400


def test_morning_skipped_after_early_summary_or_decision(tmp_path):
    make_day(tmp_path, D, posts=0)
    write_summary(tmp_path)
    approval.resend_summary(tmp_path, FakeWhatsApp(), D)
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert wa.sent == []
    (store.day_dir(tmp_path, D) / approval.SUMMARY_SEEN).unlink()
    approval.apply_decision(tmp_path, D, "story_1", "approved")
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert wa.sent == []


# --- alerts reach the user outside the 24h window (template first) ---------------------------


def test_alert_goes_through_template_first(tmp_path):
    wa = FakeWhatsApp()
    jobs._alert(wa, "2026-11-25 story üretimi", "API kredisi bitti")
    assert wa.sent == [("send_template", ("keira_alert", "tr", ["2026-11-25 story üretimi", "API kredisi bitti efendim"]))]


def test_alert_falls_back_to_text_when_template_fails(tmp_path):
    wa = FakeWhatsApp(fail_on={"send_template": WhatsAppError("no template")})
    jobs._alert(wa, "2026-11-25 story üretimi", "API kredisi bitti")
    assert [m for m, _ in wa.sent] == ["send_template", "send_text"]
    assert wa.sent[1][1][0] == "⚠️ 2026-11-25 story üretimi tamamlanamadı: API kredisi bitti efendim"


def test_alert_template_params_are_single_line_and_bounded(tmp_path):
    wa = FakeWhatsApp()
    jobs._alert(wa, "iş", "satır1\nsatır2\t   x" + "y" * 2000)
    param = wa.sent[0][1][2][1]
    assert "\n" not in param and "\t" not in param and "    " not in param and len(param) <= 400


def test_produce_failure_names_exhausted_claude_credit(tmp_path):
    from keira.claude_gateway import ClaudeUnavailable

    wa = FakeWhatsApp()

    def broke(d):
        raise ClaudeUnavailable("Error code: 400 - Your credit balance is too low to access the Anthropic API.")

    jobs.produce(settings_for(tmp_path), utc(2026, 11, 3, 4), run_day=broke, wa=wa)
    what, why = wa.sent[0][1][2]
    assert "story üretimi" in what and "Anthropic" in why and "kredi" in why


def test_morning_without_ready_items_alerts_via_template_then_summary(tmp_path):
    make_day(tmp_path, D, ready=False)
    write_summary(tmp_path, "HATA OZET")
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, utc(2026, 11, 4, 7))
    assert wa.sent[0][0] == "send_template" and wa.sent[0][1][0] == "keira_alert"
    assert wa.sent[-1] == ("send_text", ("HATA OZET",))


def test_admin_run_starts_the_weekly_report(tmp_path):
    client, _ = admin_client(tmp_path)
    ok = client.post("/admin/run/weekly_report", headers={"Authorization": "Bearer adm"})
    assert ok.status_code == 200 and ok.json()["job"] == "weekly_report"
    assert client.post("/admin/run/media_watch", headers={"Authorization": "Bearer adm"}).status_code == 200
