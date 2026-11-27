import json
from datetime import datetime, time, timedelta, timezone

from daydata import D, approve_posts, make_day
from fakes import FakeInstagram, FakeWhatsApp

from keira import approval, publisher, store
from keira.instagram import InstagramError
from keira.schedule import LA

BASE = "https://keira.example"


def at(hour, minute=0, d=D):
    """UTC instant for an LA wall-clock time."""
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=LA).astimezone(timezone.utc)


def tick(now, tmp_path, ig, wa, **kw):
    return publisher.publish_due(
        now, data_dir=tmp_path, ig=ig, wa=wa, base_url=BASE, sleep=lambda s: None, **kw
    )


def alerts(wa):
    return [a for m, a in wa.sent if m == "send_text"]


def test_approved_story_due_publishes_once(tmp_path):
    make_day(tmp_path)
    approval.apply_decision(tmp_path, D, None, "approved")
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(8, 5), tmp_path, ig, wa) == ["story_1"]
    names = [c[0] for c in ig.calls]
    assert names.count("create_story") == 1 and names.count("publish") == 1
    token = store.item_status(tmp_path, D)["story_1"]["media_token"]
    assert ig.calls[names.index("create_story")][1] == (f"{BASE}/media/{token}",)
    assert store.item_status(tmp_path, D)["story_1"]["published_id"].startswith("media")
    assert "published_id" not in store.item_status(tmp_path, D)["story_2"]


def test_nothing_due_before_item_time(tmp_path):
    make_day(tmp_path)
    approval.apply_decision(tmp_path, D, None, "approved")
    ig = FakeInstagram()
    assert tick(at(7, 59), tmp_path, ig, FakeWhatsApp()) == []
    assert ig.calls == []


def test_publish_tick_is_idempotent(tmp_path):
    make_day(tmp_path)
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(8, 5), tmp_path, ig, wa) == ["story_1"]
    assert tick(at(8, 5), tmp_path, ig, wa) == []
    assert tick(at(8, 6), tmp_path, ig, wa) == []
    assert [c[0] for c in ig.calls].count("publish") == 1


def test_rejected_never_publishes(tmp_path):
    make_day(tmp_path)
    approval.apply_decision(tmp_path, D, "story_1", "rejected")
    ig = FakeInstagram()
    assert tick(at(14, 0), tmp_path, ig, FakeWhatsApp()) == ["story_2"]
    assert "published_id" not in store.item_status(tmp_path, D)["story_1"]


def test_failed_item_never_publishes(tmp_path):
    make_day(tmp_path)
    store.mark_item(tmp_path, D, "story_1", "failed", "qa")
    ig = FakeInstagram()
    assert tick(at(8, 5), tmp_path, ig, FakeWhatsApp()) == []


def test_unapproved_day_publishes_stories_only(tmp_path):
    make_day(tmp_path, posts=3)
    ig, wa = FakeInstagram(), FakeWhatsApp()
    published = tick(at(12, 30), tmp_path, ig, wa, publish_posts=True)
    assert published == ["story_1", "story_2"]
    assert "create_carousel" not in [c[0] for c in ig.calls]


def test_posts_need_the_publish_posts_flag(tmp_path):
    make_day(tmp_path, posts=3)
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)
    ig = FakeInstagram()
    assert "post_1" not in tick(at(12, 30), tmp_path, ig, FakeWhatsApp(), publish_posts=False)
    assert "create_carousel" not in [c[0] for c in ig.calls]


def test_carousel_from_three_posts_with_caption_of_post_1(tmp_path):
    make_day(tmp_path, posts=3, stories=(time(8),))
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(11, 59), tmp_path, ig, wa, publish_posts=True) == ["story_1"]
    assert tick(at(12, 0), tmp_path, ig, wa, publish_posts=True) == ["post_1"]
    calls = {n: [c for c in ig.calls if c[0] == n] for n in ("create_image", "create_carousel", "publish")}
    assert len(calls["create_image"]) == 3
    assert all(c[2] == {"carousel_item": True} for c in calls["create_image"])
    (_, (children, caption), _), = calls["create_carousel"]
    assert len(children) == 3 and caption == "hello #virtualcreator"
    st = store.item_status(tmp_path, D)
    assert len({st[f"post_{i}"]["published_id"] for i in (1, 2, 3)}) == 1
    assert tick(at(12, 1), tmp_path, ig, wa, publish_posts=True) == []
    assert len(calls["publish"]) == 2  # story + carousel, no repeats


def test_single_post_item_cannot_make_a_carousel(tmp_path):
    make_day(tmp_path, posts=1, stories=(time(8),))
    approve_posts(tmp_path)
    ig, wa = FakeInstagram(), FakeWhatsApp()
    tick(at(12, 5), tmp_path, ig, wa, publish_posts=True)
    assert "create_carousel" not in [c[0] for c in ig.calls]
    assert "carousel" in store.item_status(tmp_path, D)["post_1"]["publish_error"].lower()
    assert len(alerts(wa)) == 1


class _FailsStory1(FakeInstagram):
    def create_story(self, image_url):
        self.calls.append(("create_story", (image_url,), {}))
        if self.target in image_url:
            raise InstagramError("boom")
        return self._next_id("container")


def test_publish_failure_alerts_and_continues(tmp_path):
    make_day(tmp_path)
    publisher.ensure_media_tokens(tmp_path, D)
    ig, wa = _FailsStory1(), FakeWhatsApp()
    ig.target = store.item_status(tmp_path, D)["story_1"]["media_token"]
    sleeps = []
    published = publisher.publish_due(
        at(12, 0), data_dir=tmp_path, ig=ig, wa=wa, base_url=BASE, sleep=sleeps.append
    )
    assert published == ["story_2"]
    assert [c[0] for c in ig.calls].count("create_story") == 4  # 3 tries for story_1, 1 for story_2
    assert sleeps == [10, 10]
    st = store.item_status(tmp_path, D)
    assert "boom" in st["story_1"]["publish_error"] and "published_id" not in st["story_1"]
    assert len(alerts(wa)) == 1 and "story_1" in alerts(wa)[0][0]
    # a later tick does not retry the failed item or alert again
    assert tick(at(12, 1), tmp_path, ig, wa) == []
    assert len(alerts(wa)) == 1


def test_quota_stops_and_alerts_once_per_day(tmp_path):
    make_day(tmp_path)
    ig, wa = FakeInstagram(usage=(90, 100)), FakeWhatsApp()
    assert tick(at(12, 0), tmp_path, ig, wa) == []
    assert tick(at(12, 1), tmp_path, ig, wa) == []
    assert [c[0] for c in ig.calls if c[0] != "publishing_usage"] == []
    assert len(alerts(wa)) == 1
    assert json.loads((tmp_path / "alerts.json").read_text(encoding="utf-8"))["quota"] == "2026-11-04"


def test_quota_below_threshold_publishes(tmp_path):
    make_day(tmp_path)
    ig = FakeInstagram(usage=(89, 100))
    assert tick(at(12, 0), tmp_path, ig, FakeWhatsApp()) == ["story_1", "story_2"]


def test_late_story_of_previous_la_day_still_publishes(tmp_path):
    make_day(tmp_path, stories=(time(8), time(20, 55)))
    approval.apply_decision(tmp_path, D, None, "approved")
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(13, 0), tmp_path, ig, wa) == ["story_1"]
    nxt = at(0, 10, D + timedelta(days=1))
    assert tick(nxt, tmp_path, ig, wa) == ["story_2"]


def test_unapproved_posts_are_held_silently(tmp_path):
    make_day(tmp_path, posts=2, stories=(time(8),))
    ig, wa = FakeInstagram(), FakeWhatsApp()
    tick(at(9, 0), tmp_path, ig, wa, publish_posts=True)
    nxt = at(0, 10, D + timedelta(days=1))
    tick(nxt, tmp_path, ig, wa, publish_posts=True)
    tick(nxt + timedelta(minutes=1), tmp_path, ig, wa, publish_posts=True)
    assert alerts(wa) == []  # posts are handled in chat: no "post onay bekliyor" alert
    assert "create_carousel" not in [c[0] for c in ig.calls]


def test_alert_failure_does_not_break_tick(tmp_path):
    from keira.whatsapp import WhatsAppError

    make_day(tmp_path)
    ig = FakeInstagram(usage=(95, 100))
    wa = FakeWhatsApp(fail_on={"send_text": WhatsAppError("down")})
    assert tick(at(12, 0), tmp_path, ig, wa) == []


def test_ensure_media_tokens_only_for_ready_items_and_stable(tmp_path):
    make_day(tmp_path)
    store.mark_item(tmp_path, D, "story_2", "failed", "x")
    publisher.ensure_media_tokens(tmp_path, D)
    st = store.item_status(tmp_path, D)
    token = st["story_1"]["media_token"]
    assert len(token) == 32 and int(token, 16) >= 0
    assert "media_token" not in st["story_2"]
    publisher.ensure_media_tokens(tmp_path, D)
    assert store.item_status(tmp_path, D)["story_1"]["media_token"] == token


def test_post_publishes_at_its_own_time(tmp_path):
    make_day(tmp_path, posts=2, stories=(time(8),))
    plan = store.load_plan(tmp_path, D)
    plan.items = [i.model_copy(update={"la_time": time(10)}) if i.kind == "feed" else i for i in plan.items]
    store.save_plan(tmp_path, plan)
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert tick(at(9, 59), tmp_path, ig, wa, publish_posts=True) == ["story_1"]
    assert tick(at(10, 0), tmp_path, ig, wa, publish_posts=True) == ["post_1"]



SHARED = "Post paylaşıldı, hikayeyi paylaşabilirsiniz efendim"
NUDGE = "hâlâ hikayede yok"


def _posted_day(tmp_path):
    make_day(tmp_path, posts=2, stories=(time(8),))
    approval.apply_decision(tmp_path, D, None, "approved")
    approve_posts(tmp_path)
    ig, wa = FakeInstagram(), FakeWhatsApp()
    tick(at(9, 0), tmp_path, ig, wa, publish_posts=True)
    return ig, wa


def test_sukru_says_the_post_is_up_once(tmp_path):
    ig, wa = _posted_day(tmp_path)
    def shared(wa):
        return sum(m == "send_template" and args[0] == "keira_update" and args[2][0] == "yeni bir post"
                   for m, args in wa.sent)

    assert shared(wa) == 0
    assert tick(at(12, 3), tmp_path, ig, wa, publish_posts=True) == ["post_1"]
    assert shared(wa) == 1
    tick(at(12, 10), tmp_path, ig, wa, publish_posts=True)
    assert shared(wa) == 1


def test_sukru_nudges_once_when_no_story_after_30_minutes(tmp_path):
    ig, wa = _posted_day(tmp_path)
    tick(at(12, 3), tmp_path, ig, wa, publish_posts=True)
    tick(at(12, 32), tmp_path, ig, wa, publish_posts=True)
    assert not any(NUDGE in a[0] for a in alerts(wa))
    tick(at(12, 33), tmp_path, ig, wa, publish_posts=True)
    tick(at(12, 50), tmp_path, ig, wa, publish_posts=True)
    assert sum(NUDGE in a[0] for a in alerts(wa)) == 1


def test_no_nudge_when_she_shared_it_to_story(tmp_path):
    ig, wa = _posted_day(tmp_path)
    tick(at(12, 3), tmp_path, ig, wa, publish_posts=True)
    ig.stories = [("own", at(8, 0)), ("reshare", at(12, 10))]
    tick(at(12, 40), tmp_path, ig, wa, publish_posts=True)
    assert not any(NUDGE in a[0] for a in alerts(wa))
