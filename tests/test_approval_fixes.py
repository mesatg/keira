from datetime import datetime, timedelta, timezone

from daydata import D, make_day
from fakes import FakeWhatsApp

from keira import approval, store


def test_approve_all_keeps_a_reject(tmp_path):
    make_day(tmp_path)
    approval.apply_decision(tmp_path, D, "story_1", "rejected")
    approval.apply_decision(tmp_path, D, None, "approved")
    st = store.item_status(tmp_path, D)
    assert st["story_1"]["decision"] == "rejected" and st["story_2"]["decision"] == "approved"


def test_decisions_never_override_regenerate(tmp_path):
    make_day(tmp_path)
    approval.handle_incoming(tmp_path, FakeWhatsApp(), "button", "regen:2026-11-04:story_1")
    approval.apply_decision(tmp_path, D, None, "approved")
    approval.apply_decision(tmp_path, D, "story_1", "rejected")
    assert store.item_status(tmp_path, D)["story_1"]["decision"] == "regenerate"


def test_published_item_is_refused(tmp_path):
    make_day(tmp_path)
    store.update_item(tmp_path, D, "story_1", published_id="media1")
    for dec in ("rejected", "regenerate"):
        applied, refused = approval.apply_decision(tmp_path, D, "story_1", dec)
        assert applied == [] and refused == ["story_1"]
    assert "decision" not in store.item_status(tmp_path, D)["story_1"]
    assert store.item_path(tmp_path, D, "story_1", "final").exists()
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "reject:2026-11-04:story_1")
    approval.handle_incoming(tmp_path, wa, "button", "regen:2026-11-04:story_1")
    assert wa.sent == [("send_text", ("Zaten paylaşıldı efendim",))] * 2


def test_regen_button_marks_decision_and_pending_is_per_item(tmp_path):
    make_day(tmp_path)
    t0 = datetime(2026, 11, 4, 8, 0, tzinfo=timezone.utc)
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "button", "regen:2026-11-04:story_1", now=t0)
    approval.handle_incoming(tmp_path, wa, "button", "regen:2026-11-04:story_2", now=t0 + timedelta(minutes=5))
    assert store.item_status(tmp_path, D)["story_1"]["decision"] == "regenerate"
    assert approval.pending_note(tmp_path, D, now=t0 + timedelta(minutes=6)) == "story_2"
    assert approval.flush_expired(tmp_path, t0 + timedelta(minutes=31)) == [D]
    assert "story_1" not in store.item_status(tmp_path, D)
    assert store.item_status(tmp_path, D)["story_2"]["decision"] == "regenerate"
    assert approval.flush_expired(tmp_path, t0 + timedelta(minutes=32)) == []


def test_text_after_all_decided_sends_status_not_buttons(tmp_path):
    from datetime import datetime, time, timezone

    from daydata import D, make_day
    from fakes import FakeWhatsApp

    from keira import approval, store

    make_day(tmp_path, D, stories=(time(8), time(11, 30), time(19)))
    (store.day_dir(tmp_path, D) / "summary_tr.md").write_text("OZET", encoding="utf-8")
    store.update_item(tmp_path, D, "story_1", decision="approved", published_id="m1")
    store.update_item(tmp_path, D, "story_2", decision="rejected")
    store.update_item(tmp_path, D, "story_3", decision="approved")
    wa = FakeWhatsApp()
    now = datetime(2026, 11, 4, 8, tzinfo=timezone.utc)
    approval.handle_incoming(tmp_path, wa, "text", "tamam bunları paylaş", now=now)
    assert [m for m, _ in wa.sent] == ["send_text"]
    text = wa.sent[0][1][0]
    assert "OZET" not in text
    assert "story_1" in text and "paylaşıldı" in text
    assert "story_2" in text and "reddedildi" in text
    assert "story_3" in text and "onaylı" in text


def test_text_with_undecided_items_still_asks(tmp_path):
    from datetime import datetime, time, timezone

    from daydata import D, make_day
    from fakes import FakeWhatsApp

    from keira import approval, store

    make_day(tmp_path, D, stories=(time(8), time(11, 30)))
    store.update_item(tmp_path, D, "story_1", decision="rejected")
    wa = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa, "text", "selam", now=datetime(2026, 11, 4, 8, tzinfo=timezone.utc))
    assert [m for m, _ in wa.sent] == ["send_text", "send_buttons"]
