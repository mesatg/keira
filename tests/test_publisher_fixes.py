from datetime import datetime, time, timedelta, timezone

from daydata import D, approve_posts, make_day
from fakes import FakeInstagram, FakeWhatsApp

from keira import approval, publisher, store
from keira.instagram import InstagramError
from keira.schedule import LA

BASE = "https://keira.example"


def at(hour, minute=0, d=D):
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=LA).astimezone(timezone.utc)


def tick(now, tmp_path, ig, wa, **kw):
    return publisher.publish_due(
        now, data_dir=tmp_path, ig=ig, wa=wa, base_url=BASE, sleep=lambda s: None, **kw
    )


def alerts(wa):
    return [a for m, a in wa.sent if m == "send_text"]


def test_carousel_excludes_rejected_post(tmp_path):
    make_day(tmp_path, posts=3, stories=(time(8),))
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)
    store.update_item(tmp_path, D, "post_2", decision="rejected")
    ig, wa = FakeInstagram(), FakeWhatsApp()
    tick(at(12, 5), tmp_path, ig, wa, publish_posts=True)
    (_, (children, _), _), = [c for c in ig.calls if c[0] == "create_carousel"]
    assert len(children) == 2
    st = store.item_status(tmp_path, D)
    assert "published_id" not in st["post_2"] and "published_id" in st["post_3"]


def test_carousel_with_too_few_after_rejection_errors(tmp_path):
    make_day(tmp_path, posts=2, stories=(time(8),))
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)
    store.update_item(tmp_path, D, "post_2", decision="rejected")
    ig, wa = FakeInstagram(), FakeWhatsApp()
    tick(at(12, 5), tmp_path, ig, wa, publish_posts=True)
    assert "create_carousel" not in [c[0] for c in ig.calls]
    assert "publish_error" in store.item_status(tmp_path, D)["post_1"]


def test_regen_pressed_item_is_not_published(tmp_path):
    make_day(tmp_path)
    approval.handle_incoming(tmp_path, FakeWhatsApp(), "button", "regen:2026-11-04:story_1")
    assert tick(at(8, 5), tmp_path, FakeInstagram(), FakeWhatsApp()) == []


def test_expired_pending_regen_flushes_on_tick(tmp_path):
    make_day(tmp_path)
    t0 = at(8, 0)
    approval.handle_incoming(tmp_path, FakeWhatsApp(), "button", "regen:2026-11-04:story_1", now=t0)
    regen = []
    tick(t0 + timedelta(minutes=29), tmp_path, FakeInstagram(), FakeWhatsApp(), run_regen=regen.append)
    assert regen == []
    tick(t0 + timedelta(minutes=31), tmp_path, FakeInstagram(), FakeWhatsApp(), run_regen=regen.append)
    assert regen == [D]
    assert "story_1" not in store.item_status(tmp_path, D)


def test_status_is_reread_before_publish(tmp_path):
    make_day(tmp_path)

    class Rejecting(FakeInstagram):
        def publishing_usage(self):
            approval.apply_decision(tmp_path, D, "story_1", "rejected")  # arrives during the quota call
            return super().publishing_usage()

    ig = Rejecting()
    tick(at(8, 5), tmp_path, ig, FakeWhatsApp())
    assert "create_story" not in [c[0] for c in ig.calls]


def test_publish_step_is_not_retried(tmp_path):
    make_day(tmp_path, stories=(time(8),))
    ig = FakeInstagram(fail_on={"publish": InstagramError("timeout")})
    wa = FakeWhatsApp()
    assert tick(at(8, 5), tmp_path, ig, wa) == []
    assert [c[0] for c in ig.calls].count("publish") == 1
    assert store.item_status(tmp_path, D)["story_1"]["publish_error"] == "uncertain publish, check Instagram"
    assert tick(at(8, 6), tmp_path, ig, wa) == []
    assert [c[0] for c in ig.calls].count("publish") == 1
    assert len(alerts(wa)) == 1


def test_stuck_publishing_state_is_never_republished(tmp_path):
    make_day(tmp_path, stories=(time(8),))
    publisher.ensure_media_tokens(tmp_path, D)
    store.update_item(tmp_path, D, "story_1", publish_state="publishing")  # crash after publish started
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(8, 5), tmp_path, ig, wa) == []
    assert "create_story" not in [c[0] for c in ig.calls]
    assert store.item_status(tmp_path, D)["story_1"]["publish_error"] == "uncertain publish, check Instagram"
    tick(at(8, 6), tmp_path, ig, wa)
    assert len(alerts(wa)) == 1


def test_overlapping_tick_returns_immediately(tmp_path):
    make_day(tmp_path)
    ig = FakeInstagram()
    assert publisher._PUBLISH_LOCK.acquire(blocking=False)
    try:
        assert tick(at(8, 5), tmp_path, ig, FakeWhatsApp()) == []
    finally:
        publisher._PUBLISH_LOCK.release()
    assert ig.calls == []


def test_corrupt_day_alerts_once_and_other_day_continues(tmp_path):
    make_day(tmp_path)
    bad = D - timedelta(days=1)
    store.day_dir(tmp_path, bad).mkdir(parents=True)
    (store.day_dir(tmp_path, bad) / "plan.json").write_text("{not json", encoding="utf-8")
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(8, 5), tmp_path, ig, wa) == ["story_1"]
    tick(at(8, 6), tmp_path, ig, wa)
    assert len(alerts(wa)) == 1


def test_unexpected_item_error_is_recorded_and_others_continue(tmp_path):
    make_day(tmp_path)

    class Boom(FakeInstagram):
        first = True

        def create_story(self, url):
            if self.first:
                self.first = False
                raise RuntimeError("weird")
            return super().create_story(url)

    wa = FakeWhatsApp()
    assert tick(at(12, 0), tmp_path, Boom(), wa) == ["story_2"]
    assert store.item_status(tmp_path, D)["story_1"]["publish_error"] == "weird"
    assert len(alerts(wa)) == 1


def test_story_more_than_six_hours_late_is_not_published(tmp_path):
    make_day(tmp_path, stories=(time(8),))
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(14, 1), tmp_path, ig, wa) == []
    assert store.item_status(tmp_path, D)["story_1"]["publish_error"] == "too late"
    assert ig.calls == []


def test_no_held_report_when_posts_flag_is_off(tmp_path):
    make_day(tmp_path, posts=2, stories=(time(8),))
    wa = FakeWhatsApp()
    tick(at(9, 0), tmp_path, FakeInstagram(), wa)
    tick(at(0, 10, D + timedelta(days=1)), tmp_path, FakeInstagram(), wa, publish_posts=False)
    assert alerts(wa) == []
