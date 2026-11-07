from datetime import datetime, time, timedelta, timezone

from daydata import D, make_day
from fakes import FakeWhatsApp

from keira import approval, store


def test_apply_decision_single_and_all(tmp_path):
    make_day(tmp_path, posts=1)
    approval.apply_decision(tmp_path, D, "story_1", "approved")
    st = store.item_status(tmp_path, D)
    assert st["story_1"]["decision"] == "approved"
    assert "decision" not in st["story_2"]
    approval.apply_decision(tmp_path, D, None, "rejected")
    st = store.item_status(tmp_path, D)
    assert st["story_1"]["decision"] == st["story_2"]["decision"] == "rejected"
    assert "decision" not in st["post_1"]  # posts are never decided on WhatsApp
    assert all(e["status"] == "ready" for e in st.values())


def test_approve_all_skips_failed_items(tmp_path):
    make_day(tmp_path)
    store.mark_item(tmp_path, D, "story_2", "failed", "qa")
    approval.apply_decision(tmp_path, D, None, "approved")
    st = store.item_status(tmp_path, D)
    assert st["story_1"]["decision"] == "approved"
    assert "decision" not in st["story_2"]


def test_regenerate_moves_files_drops_status_and_appends_note(tmp_path):
    make_day(tmp_path)
    approval.apply_decision(tmp_path, D, "story_1", "regenerate", note="daha güneşli")
    assert "story_1" not in store.item_status(tmp_path, D)
    assert not store.item_path(tmp_path, D, "story_1", "raw").exists()
    assert not store.item_path(tmp_path, D, "story_1", "final").exists()
    old = list((store.day_dir(tmp_path, D) / "items" / "old").iterdir())
    assert len(old) == 2
    plan = store.load_plan(tmp_path, D)
    assert plan.items[0].scene.setting == "street; creator note: daha güneşli"
    assert plan.items[1].scene.setting == "street"


def test_regenerate_without_note_leaves_plan(tmp_path):
    make_day(tmp_path)
    approval.apply_decision(tmp_path, D, "story_1", "regenerate")
    assert store.load_plan(tmp_path, D).items[0].scene.setting == "street"


def test_pending_note_window(tmp_path):
    t0 = datetime(2026, 11, 4, 8, 0, tzinfo=timezone.utc)
    assert approval.pending_note(tmp_path, D, now=t0) is None
    approval.set_pending(tmp_path, D, "story_1", now=t0)
    assert approval.pending_note(tmp_path, D, now=t0 + timedelta(minutes=29)) == "story_1"
    assert approval.pending_note(tmp_path, D, now=t0 + timedelta(minutes=31)) is None


def test_review_sends_one_message_per_ready_story(tmp_path):
    make_day(tmp_path, stories=(time(8), time(11, 30), time(15)), posts=1)
    store.mark_item(tmp_path, D, "story_2", "failed", "qa")
    wa = FakeWhatsApp()
    assert approval.review(tmp_path, D, wa, "https://keira.example/") == 2
    assert [m for m, _ in wa.sent] == ["send_image_with_buttons"] * 2
    url, caption, buttons = wa.sent[0][1]
    token = store.item_status(tmp_path, D)["story_1"]["media_token"]
    assert url == f"https://keira.example/media/{token}"
    assert [title for _, title in buttons] == ["✅ Onayla", "❌ Reddet", "🔄 Yeniden"]
    assert buttons[0][0] == "approve:2026-11-04:story_1"
    assert "story_1" in caption


def test_review_sends_items_in_publish_time_order(tmp_path):
    make_day(tmp_path, stories=(time(15), time(9)), posts=1)
    wa = FakeWhatsApp()
    approval.review(tmp_path, D, wa, "https://keira.example/")
    assert [args[1].split(" - ")[0] for _, args in wa.sent] == ["story_2", "story_1"]
