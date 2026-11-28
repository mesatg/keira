from datetime import datetime, time, timedelta, timezone

from daydata import D, approve_posts, make_day
from fakes import FakeInstagram, FakeWhatsApp
from test_app_webhook import make_client, payload, post
from test_publisher_fixes import alerts, at, tick

from keira import approval, publisher, store


def test_flush_isolates_a_failing_key(tmp_path, monkeypatch):
    make_day(tmp_path)
    t0 = datetime(2026, 11, 4, 8, 0, tzinfo=timezone.utc)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "regen:2026-11-04:story_1", now=t0)
    approval.handle_incoming(tmp_path, wa, "button", "regen:2026-11-04:story_2", now=t0)
    real = approval._regenerate

    def flaky(data_dir, d, item_id, note):
        if item_id == "story_1":
            raise OSError("locked file")
        real(data_dir, d, item_id, note)

    monkeypatch.setattr(approval, "_regenerate", flaky)
    assert approval.flush_expired(tmp_path, t0 + timedelta(minutes=31)) == [D]
    assert "story_2" not in store.item_status(tmp_path, D)
    assert "story_1" in store.item_status(tmp_path, D)
    monkeypatch.setattr(approval, "_regenerate", real)  # key was kept: next flush retries it
    assert approval.flush_expired(tmp_path, t0 + timedelta(minutes=32)) == [D]
    assert "story_1" not in store.item_status(tmp_path, D)


def test_webhook_message_handled_even_if_flush_raises(tmp_path, monkeypatch):
    make_day(tmp_path)
    client, wa, regen = make_client(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("flush")

    monkeypatch.setattr(approval, "flush_expired", boom)
    assert post(client, payload("approve_all:2026-11-04")).status_code == 200
    assert store.item_status(tmp_path, D)["story_1"]["decision"] == "approved"


def test_reject_during_wait_finished_prevents_story_publish(tmp_path):
    make_day(tmp_path, stories=(time(8),))

    class RejectsMidway(FakeInstagram):
        def wait_finished(self, container_id, **kw):
            approval.apply_decision(tmp_path, D, "story_1", "rejected")
            super().wait_finished(container_id, **kw)

    ig, wa = RejectsMidway(), FakeWhatsApp()
    assert tick(at(8, 5), tmp_path, ig, wa) == []
    assert "publish" not in [c[0] for c in ig.calls]
    entry = store.item_status(tmp_path, D)["story_1"]
    assert "publish_error" not in entry and "publish_state" not in entry and "published_id" not in entry
    assert alerts(wa) == []


def test_reject_during_wait_finished_prevents_carousel_publish(tmp_path):
    make_day(tmp_path, posts=3, stories=(time(8),))
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)

    class RejectsMidway(FakeInstagram):
        def wait_finished(self, container_id, **kw):
            if "create_image" in [c[0] for c in self.calls]:
                store.update_item(tmp_path, D, "post_3", decision="rejected")
            super().wait_finished(container_id, **kw)

    ig, wa = RejectsMidway(), FakeWhatsApp()
    assert tick(at(12, 5), tmp_path, ig, wa, publish_posts=True) == ["story_1"]
    assert "create_carousel" in [c[0] for c in ig.calls]  # the race really happened
    assert [c[0] for c in ig.calls].count("publish") == 1  # only the story
    st = store.item_status(tmp_path, D)
    assert all("published_id" not in st[f"post_{i}"] and "publish_state" not in st[f"post_{i}"] for i in (1, 2, 3))


def test_carousel_stuck_publishing_is_never_republished(tmp_path):
    make_day(tmp_path, posts=2, stories=(time(8),))
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)
    publisher.ensure_media_tokens(tmp_path, D)
    store.update_item(tmp_path, D, "post_1", publish_state="publishing")
    store.update_item(tmp_path, D, "post_2", publish_state="publishing")
    ig, wa = FakeInstagram(), FakeWhatsApp()
    tick(at(12, 5), tmp_path, ig, wa, publish_posts=True)
    assert "create_carousel" not in [c[0] for c in ig.calls]
    assert store.item_status(tmp_path, D)["post_1"]["publish_error"] == publisher.UNCERTAIN
    tick(at(12, 6), tmp_path, ig, wa, publish_posts=True)
    assert len([a for a in alerts(wa) if "post" in a[0]]) == 1


def test_replies_reflect_what_was_applied(tmp_path):
    make_day(tmp_path)
    approval.apply_decision(tmp_path, D, None, "rejected")
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve_all:2026-11-04")
    approval.handle_incoming(tmp_path, wa, "button", "approve:2026-11-04:story_9")
    assert wa.sent == [("send_text", ("Değişiklik yok efendim",))] * 2


def test_uncertain_publish_items_cannot_be_changed(tmp_path):
    make_day(tmp_path)
    store.update_item(tmp_path, D, "story_1", publish_state="publishing")
    store.update_item(tmp_path, D, "story_2", publish_error=publisher.UNCERTAIN)
    for item in ("story_1", "story_2"):
        applied, refused = approval.apply_decision(tmp_path, D, item, "regenerate")
        assert applied == [] and refused == [item]
        assert item in store.item_status(tmp_path, D)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "regen:2026-11-04:story_1")
    approval.handle_incoming(tmp_path, wa, "button", "reject:2026-11-04:story_2")
    assert wa.sent == [("send_text", ("Paylaşım durumu belirsiz, Instagram'dan kontrol eder misiniz efendim",))] * 2


def test_run_regen_is_called_outside_the_publish_lock(tmp_path):
    make_day(tmp_path)
    t0 = at(8, 0)
    approval.handle_incoming(tmp_path, FakeWhatsApp(), "button", "regen:2026-11-04:story_1", now=t0)
    seen = []

    def run_regen(d):
        free = publisher._PUBLISH_LOCK.acquire(blocking=False)
        seen.append(free)
        if free:
            publisher._PUBLISH_LOCK.release()

    tick(t0 + timedelta(minutes=31), tmp_path, FakeInstagram(), FakeWhatsApp(), run_regen=run_regen)
    assert seen == [True]
