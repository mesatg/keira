"""Şükrü handles stories only: posts are approved in chat (a pin) and never shown or decided on WhatsApp."""
from datetime import date, datetime, time, timedelta, timezone

from daydata import D, make_day
from fakes import FakeInstagram, FakeWhatsApp

from keira import approval, jobs, publisher, store
from keira.config import Settings
from keira.whatsapp import WhatsAppError

SUNDAY = date(2026, 11, 8)
SUNDAY_NOON_TR = datetime(2026, 11, 8, 9, 0, tzinfo=timezone.utc)
SUNDAY_NOTE = "📌 Bugün post ve videolarla ilgilenmeniz gerekiyor efendim."
WED_NOON_TR = datetime(2026, 11, 4, 9, 0, tzinfo=timezone.utc)


def settings_for(tmp_path):
    return Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None)


def pinned_day(tmp_path, d=D, stories=(time(8), time(11, 30))):
    """A day whose post was pinned (approved in chat) next to its stories."""
    make_day(tmp_path, d, stories=stories, posts=2)
    for i in (1, 2):
        store.update_item(tmp_path, d, f"post_{i}", note="pinned", decision="approved")
    out = store.day_dir(tmp_path, d)
    (out / "summary_tr.md").write_text("OZET", encoding="utf-8")


def texts(wa):
    return [a[0] for m, a in wa.sent if m == "send_text"]


# --- approval on WhatsApp covers stories only ------------------------------------------------


def test_approve_all_touches_stories_only(tmp_path):
    make_day(tmp_path, posts=2)
    applied, _ = approval.apply_decision(tmp_path, D, None, "rejected")
    assert applied == ["story_1", "story_2"]
    st = store.item_status(tmp_path, D)
    assert "decision" not in st["post_1"] and "decision" not in st["post_2"]


def test_post_buttons_change_nothing(tmp_path):
    make_day(tmp_path, posts=2)
    wa = FakeWhatsApp()
    for value in ("approve:2026-11-04:post_1", "reject:2026-11-04:post_2", "regen:2026-11-04:post_1"):
        assert approval.handle_incoming(tmp_path, wa, "button", value, now=WED_NOON_TR) is None
    st = store.item_status(tmp_path, D)
    assert all("decision" not in st[f"post_{i}"] for i in (1, 2))
    assert approval.pending_note(tmp_path, D, now=WED_NOON_TR) is None
    assert texts(wa) == [approval.NOTHING_CHANGED] * 3


def test_review_sends_stories_only(tmp_path):
    make_day(tmp_path, posts=2)
    wa = FakeWhatsApp()
    assert approval.review(tmp_path, D, wa, "https://k.example") == 2
    assert [a[1].split(" - ")[0] for _, a in wa.sent] == ["story_1", "story_2"]


def test_posts_do_not_block_all_decided_and_are_not_listed(tmp_path):
    pinned_day(tmp_path)
    store.update_item(tmp_path, D, "post_2", decision=None)  # an undecided post never blocks
    assert approval.decision_status_text(tmp_path, D) is None  # stories still open
    approval.apply_decision(tmp_path, D, None, "approved")
    status = approval.decision_status_text(tmp_path, D)
    assert status is not None and "story_1" in status and "post" not in status


def test_pinned_post_decision_does_not_count_as_summary_seen(tmp_path):
    pinned_day(tmp_path)
    assert not approval.summary_seen(tmp_path, D)


def test_morning_with_pinned_post_counts_and_buttons_stories_only(tmp_path):
    pinned_day(tmp_path)
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, datetime(2026, 11, 4, 7, tzinfo=timezone.utc))
    assert [m for m, _ in wa.sent] == ["send_template", "send_text", "send_buttons"]
    assert wa.sent[0][1] == ("keira_morning", "tr", ["2 story"])


def test_morning_with_only_a_post_ready_sends_the_summary_only(tmp_path):
    pinned_day(tmp_path, stories=())
    wa = FakeWhatsApp()
    jobs.morning(settings_for(tmp_path), wa, datetime(2026, 11, 4, 7, tzinfo=timezone.utc))
    assert [m for m, _ in wa.sent] == ["send_template", "send_text"]  # no-story alert, then the summary
    assert wa.sent[-1] == ("send_text", ("OZET",))


def test_reminder_ignores_post_decisions(tmp_path):
    pinned_day(tmp_path)
    wa = FakeWhatsApp()
    jobs.reminder(settings_for(tmp_path), wa, datetime(2026, 11, 4, 13, tzinfo=timezone.utc))
    assert [m for m, _ in wa.sent] == ["send_text", "send_buttons"]


def test_reminder_skipped_when_only_a_post_is_ready(tmp_path):
    pinned_day(tmp_path, stories=())
    wa = FakeWhatsApp()
    jobs.reminder(settings_for(tmp_path), wa, datetime(2026, 11, 4, 13, tzinfo=timezone.utc))
    assert wa.sent == []


# --- publisher: pinned post publishes, no held alert -----------------------------------------


def _at(hour, minute=0, d=D):
    from keira.schedule import LA

    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=LA).astimezone(timezone.utc)


def _tick(now, tmp_path, ig, wa):
    return publisher.publish_due(
        now, data_dir=tmp_path, ig=ig, wa=wa, base_url="https://k.example", sleep=lambda s: None,
        publish_posts=True,
    )


def test_pinned_post_publishes_and_sukru_says_so(tmp_path):
    pinned_day(tmp_path, stories=(time(8),))
    ig, wa = FakeInstagram(), FakeWhatsApp()
    assert _tick(_at(12, 0), tmp_path, ig, wa) == ["story_1", "post_1"]
    assert wa.sent == [("send_template", ("keira_update", "tr", ["yeni bir post", "Hikâyede paylaşabilirsiniz efendim."]))]
    assert publisher.POST_SHARED == "📸 Post paylaşıldı, hikayeyi paylaşabilirsiniz efendim."  # the text fallback


def test_unapproved_post_is_never_reported_as_held(tmp_path):
    make_day(tmp_path, posts=2, stories=(time(8),))
    ig, wa = FakeInstagram(), FakeWhatsApp()
    _tick(_at(9, 0), tmp_path, ig, wa)
    _tick(_at(0, 10, D + timedelta(days=1)), tmp_path, ig, wa)
    assert texts(wa) == []
    assert "held_reported" not in store.item_status(tmp_path, D)["post_1"]
    assert "create_carousel" not in [c[0] for c in ig.calls]


# --- the Sunday note after the stories are decided -------------------------------------------


def test_sunday_note_after_the_reply_that_completed_the_decisions(tmp_path):
    pinned_day(tmp_path, SUNDAY)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve:2026-11-08:story_1", now=SUNDAY_NOON_TR)
    assert texts(wa) == ["✅ Onaylandı efendim"]  # story_2 still open
    approval.handle_incoming(tmp_path, wa, "button", "reject:2026-11-08:story_2", now=SUNDAY_NOON_TR)
    assert texts(wa) == ["✅ Onaylandı efendim", "❌ Reddedildi efendim", SUNDAY_NOTE]


def test_sunday_note_after_approve_all_is_sent_once(tmp_path):
    make_day(tmp_path, SUNDAY)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve_all:2026-11-08", now=SUNDAY_NOON_TR)
    assert texts(wa) == ["✅ Onaylandı efendim", SUNDAY_NOTE]
    approval.handle_incoming(tmp_path, wa, "button", "reject:2026-11-08:story_1", now=SUNDAY_NOON_TR)
    approval.handle_incoming(tmp_path, wa, "button", "approve_all:2026-11-08", now=SUNDAY_NOON_TR)
    assert texts(wa).count(SUNDAY_NOTE) == 1


def test_sunday_note_after_a_regen_completes_the_decisions(tmp_path):
    make_day(tmp_path, SUNDAY)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve:2026-11-08:story_1", now=SUNDAY_NOON_TR)
    approval.handle_incoming(tmp_path, wa, "button", "regen:2026-11-08:story_2", now=SUNDAY_NOON_TR)
    assert texts(wa)[-1] == SUNDAY_NOTE and texts(wa)[-2].startswith("🔄 Yeniden üretiliyor")


def test_sunday_note_marker_survives_a_new_wa(tmp_path):
    make_day(tmp_path, SUNDAY)
    approval.handle_incoming(tmp_path, FakeWhatsApp(), "button", "approve_all:2026-11-08", now=SUNDAY_NOON_TR)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve:2026-11-08:story_1", now=SUNDAY_NOON_TR)
    assert SUNDAY_NOTE not in texts(wa)


def test_sunday_note_retried_when_its_send_failed(tmp_path):
    make_day(tmp_path, SUNDAY)

    class FailsOnNote(FakeWhatsApp):
        def send_text(self, text):
            if text == SUNDAY_NOTE:
                raise WhatsAppError("down")
            super().send_text(text)

    approval.handle_incoming(tmp_path, FailsOnNote(), "button", "approve_all:2026-11-08", now=SUNDAY_NOON_TR)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve:2026-11-08:story_1", now=SUNDAY_NOON_TR)
    assert texts(wa) == ["✅ Onaylandı efendim", SUNDAY_NOTE]


def test_no_sunday_note_on_a_weekday(tmp_path):
    make_day(tmp_path)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve_all:2026-11-04", now=WED_NOON_TR)
    assert texts(wa) == ["✅ Onaylandı efendim"]


def test_no_sunday_note_for_a_sunday_decided_on_another_day(tmp_path):
    make_day(tmp_path, SUNDAY)
    wa = FakeWhatsApp()
    approval.handle_incoming(
        tmp_path, wa, "button", "approve_all:2026-11-08", now=SUNDAY_NOON_TR + timedelta(days=1)
    )
    assert texts(wa) == ["✅ Onaylandı efendim"]


def test_no_sunday_note_while_a_story_is_undecided(tmp_path):
    make_day(tmp_path, SUNDAY)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "approve:2026-11-08:story_1", now=SUNDAY_NOON_TR)
    assert SUNDAY_NOTE not in texts(wa)
