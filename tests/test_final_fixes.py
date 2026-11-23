import threading
import time as _time
from datetime import datetime, time, timezone

from daydata import D, make_day
from fakes import FakeInstagram, FakeWhatsApp
from fastapi.testclient import TestClient
from PIL import Image

from keira import approval, compose, jobs, publisher, store
from keira.app import create_app
from keira.config import Settings
from keira.instagram import InstagramError
from test_app_webhook import OWNER, SECRET, payload, post
from test_publisher import at, tick


def make_client(tmp_path, **kw):
    settings = Settings(
        data_dir=tmp_path, wa_to=OWNER, wa_verify_token="vtok", meta_app_secret=SECRET,
        public_base_url="https://k.example", _env_file=None,
    )
    wa = FakeWhatsApp()
    regen: list = []
    return TestClient(create_app(settings, wa=wa, run_regen=regen.append, **kw)), wa, regen


# --- C1 -------------------------------------------------------------------------------------


def test_review_button_sends_one_image_per_ready_unpublished_item(tmp_path):
    make_day(tmp_path)
    store.update_item(tmp_path, D, "story_2", published_id="x")
    client, wa, _ = make_client(tmp_path)
    assert post(client, payload(f"review:{D.isoformat()}")).status_code == 200
    images = [s for s in wa.sent if s[0] == "send_image_with_buttons"]
    assert len(images) == 1
    assert images[0][1][0].startswith("https://k.example/media/")
    assert "story_1" in images[0][1][1]


# --- C2 -------------------------------------------------------------------------------------


def test_compose_writes_rgb_jpeg_next_to_png(tmp_path):
    raw = tmp_path / "raw.png"
    Image.new("RGBA", (200, 300), (10, 20, 30, 255)).save(raw)
    out = tmp_path / "items" / "story_1.png"
    compose.to_story(raw, out, "hi")
    jpg = out.with_suffix(".jpg")
    with Image.open(jpg) as img:
        assert img.format == "JPEG" and img.mode == "RGB" and img.size == (1080, 1920)
    feed = tmp_path / "items" / "post_1.png"
    compose.to_feed(raw, feed)
    assert feed.with_suffix(".jpg").exists()


def test_media_serves_jpeg_and_creates_it_lazily(tmp_path):
    make_day(tmp_path)
    publisher.ensure_media_tokens(tmp_path, D)
    token = store.item_status(tmp_path, D)["story_1"]["media_token"]
    jpg = store.item_path(tmp_path, D, "story_1", "final").with_suffix(".jpg")
    assert not jpg.exists()
    client, _, _ = make_client(tmp_path)
    resp = client.get(f"/media/{token}")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.content[:2] == b"\xff\xd8" and jpg.exists()


# --- I3 -------------------------------------------------------------------------------------


def test_regens_coalesce_and_never_overlap(tmp_path):
    gate = threading.Event()
    active, peak, runs = [0], [0], []

    def slow(d):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        runs.append(d)
        if len(runs) == 1:
            gate.wait(5)
        active[0] -= 1

    run = jobs.regen_in_thread(Settings(data_dir=tmp_path, _env_file=None), slow, FakeWhatsApp())
    first = run(D)
    while not runs:
        _time.sleep(0.01)
    run(D)
    run(D)
    gate.set()
    first.join(5)
    _time.sleep(0.1)
    assert len(runs) == 2 and peak[0] == 1


def test_serialized_run_day_blocks_overlap_for_same_day():
    active, peak = [0], [0]

    def work(d):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        _time.sleep(0.05)
        active[0] -= 1

    wrapped = jobs.serialize_days(work)
    threads = [threading.Thread(target=wrapped, args=(D,)) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(5) for t in threads]
    assert peak[0] == 1


# --- I4 -------------------------------------------------------------------------------------


def test_text_without_pending_resends_summary_and_buttons(tmp_path):
    make_day(tmp_path)
    out = store.day_dir(tmp_path, D)
    (out / "summary_tr.md").write_text("OZET", encoding="utf-8")
    wa = FakeWhatsApp()
    now = datetime(2026, 11, 4, 8, tzinfo=timezone.utc)
    assert approval.handle_incoming(tmp_path, wa, "text", "selam", now=now, base_url="https://k") is None
    assert wa.sent[0] == ("send_text", ("OZET",))
    assert wa.sent[1][0] == "send_buttons"
    assert wa.sent[1][1][1][0][0] == f"approve_all:{D.isoformat()}"
    wa2 = FakeWhatsApp()
    approval.handle_incoming(tmp_path, wa2, "button", "bogus:1", now=now, base_url="https://k")
    assert [s[0] for s in wa2.sent] == ["send_text", "send_buttons"]


def test_regen_finish_sends_review_and_alerts_on_failure(tmp_path):
    make_day(tmp_path)
    store.update_item(tmp_path, D, "story_2", decision="approved")

    def run_day(d):
        store.mark_item(tmp_path, d, "story_2", "failed", note="qa")

    wa = FakeWhatsApp()
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None)
    jobs.regen_in_thread(settings, run_day, wa)(D).join(5)
    images = [s for s in wa.sent if s[0] == "send_image_with_buttons"]
    assert len(images) == 1 and "story_1" in images[0][1][1]  # story_2 failed, so only story_1 is ready
    assert any(s[0] == "send_template" and s[1][0] == "keira_alert" and "story_2" in s[1][2][0] for s in wa.sent)


# --- I5 + minor -----------------------------------------------------------------------------


def test_quota_check_failure_alerts_once_per_day(tmp_path):
    make_day(tmp_path, stories=(time(8), time(9)))
    ig = FakeInstagram(fail_on={"publishing_usage": InstagramError("boom")})
    wa = FakeWhatsApp()
    tick(at(10, 0), tmp_path, ig, wa)
    tick(at(10, 1), tmp_path, ig, wa)
    texts = [s[1][0] for s in wa.sent if s[0] == "send_text"]
    assert [t for t in texts if "kota kontrolü başarısız: boom" in t].__len__() == 1
    assert "create_story" not in [c[0] for c in ig.calls]


def test_no_publish_when_publishing_mark_fails(tmp_path, monkeypatch):
    make_day(tmp_path, stories=(time(8),))
    real = store.update_item

    def fake(data_dir, d, item_id, **fields):
        if fields.get("publish_state") == "publishing":
            return False
        return real(data_dir, d, item_id, **fields)

    monkeypatch.setattr(store, "update_item", fake)
    ig = FakeInstagram()
    tick(at(8, 5), tmp_path, ig, FakeWhatsApp())
    assert "publish" not in [c[0] for c in ig.calls]
