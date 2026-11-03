from daydata import D, make_day
from fakes import FakeWhatsApp
from fastapi.testclient import TestClient

from keira import approval, publisher, store
from keira.app import create_app
from keira.config import Settings


def make_client(tmp_path):
    settings = Settings(data_dir=tmp_path, _env_file=None)
    return TestClient(create_app(settings, wa=FakeWhatsApp(), run_regen=lambda d: None))


def test_media_serves_final_jpeg(tmp_path):
    make_day(tmp_path)
    publisher.ensure_media_tokens(tmp_path, D)
    token = store.item_status(tmp_path, D)["story_1"]["media_token"]
    resp = make_client(tmp_path).get(f"/media/{token}")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.content == store.item_path(tmp_path, D, "story_1", "jpeg").read_bytes()


def test_media_unknown_token_404(tmp_path):
    make_day(tmp_path)
    client = make_client(tmp_path)
    assert client.get("/media/" + "0" * 32).status_code == 404
    assert client.get("/media/").status_code == 404


def test_media_rejects_non_token_and_traversal(tmp_path):
    make_day(tmp_path)
    (tmp_path / "secret.txt").write_text("s", encoding="utf-8")
    client = make_client(tmp_path)
    for bad in ("..%2Fsecret.txt", "..%2F..%2Fstatus", "story_1", "A" * 32, "0" * 31, "0" * 33, "../secret.txt"):
        assert client.get(f"/media/{bad}").status_code == 404, bad
    assert publisher.media_path(tmp_path, "../secret.txt") is None


def test_media_does_not_serve_raw_or_failed_items(tmp_path):
    make_day(tmp_path)
    publisher.ensure_media_tokens(tmp_path, D)
    token = store.item_status(tmp_path, D)["story_1"]["media_token"]
    store.item_path(tmp_path, D, "story_1", "final").unlink()
    assert make_client(tmp_path).get(f"/media/{token}").status_code == 404


def test_media_token_dies_with_regeneration(tmp_path):
    make_day(tmp_path)
    publisher.ensure_media_tokens(tmp_path, D)
    token = store.item_status(tmp_path, D)["story_1"]["media_token"]
    client = make_client(tmp_path)
    assert client.get(f"/media/{token}").status_code == 200  # fills the cache
    approval.apply_decision(tmp_path, D, "story_1", "regenerate")
    assert client.get(f"/media/{token}").status_code == 404
