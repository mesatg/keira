from urllib.parse import parse_qs

import httpx
import pytest

from keira.config import Settings
from keira.instagram import InstagramError, InstagramGateway

TOKEN = "SECRET-TOKEN-123"


def make(handler, **kw):
    settings = Settings(ig_access_token=kw.get("token", TOKEN), ig_user_id=kw.get("user", "42"))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return InstagramGateway(settings, client=client)


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def test_requires_token_and_user_id():
    with pytest.raises(InstagramError):
        InstagramGateway(Settings(ig_access_token="", ig_user_id="42"))
    with pytest.raises(InstagramError):
        InstagramGateway(Settings(ig_access_token="t", ig_user_id=""))


def test_story_container_params():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"id": "c1"})

    assert make(handler).create_story("https://x/a.jpg") == "c1"
    req = seen[0]
    assert req.method == "POST"
    assert req.url.path == "/v24.0/42/media"
    assert req.url.params["access_token"] == TOKEN
    assert form(req) == {
        "image_url": "https://x/a.jpg",
        "media_type": "STORIES",
        "is_ai_generated": "true",
    }


def test_carousel_child_has_no_ai_flag_and_parent_has_it():
    bodies = []

    def handler(request):
        bodies.append(form(request))
        return httpx.Response(200, json={"id": f"c{len(bodies)}"})

    gw = make(handler)
    child = gw.create_image("https://x/1.jpg", carousel_item=True)
    parent = gw.create_carousel([child, "c9"], "hello")
    assert bodies[0] == {"image_url": "https://x/1.jpg", "is_carousel_item": "true"}
    assert bodies[1] == {
        "media_type": "CAROUSEL",
        "children": "c1,c9",
        "caption": "hello",
        "is_ai_generated": "true",
    }
    assert parent == "c2"


def test_single_image_is_flagged_ai():
    bodies = []

    def handler(request):
        bodies.append(form(request))
        return httpx.Response(200, json={"id": "c1"})

    make(handler).create_image("https://x/1.jpg", carousel_item=False)
    assert bodies[0] == {"image_url": "https://x/1.jpg", "is_ai_generated": "true"}


def test_waits_for_container_finished():
    statuses = iter(["IN_PROGRESS", "IN_PROGRESS", "FINISHED"])
    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path == "/v24.0/c1"
        assert request.url.params["fields"] == "status_code"
        return httpx.Response(200, json={"status_code": next(statuses)})

    make(handler).wait_finished("c1", delay_s=0)
    assert len(calls) == 3


@pytest.mark.parametrize("status", ["ERROR", "EXPIRED"])
def test_failed_container_status_raises(status):
    gw = make(lambda r: httpx.Response(200, json={"status_code": status}))
    with pytest.raises(InstagramError, match=status):
        gw.wait_finished("c1", delay_s=0)


def test_wait_gives_up_after_tries():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"status_code": "IN_PROGRESS"})

    with pytest.raises(InstagramError):
        make(handler).wait_finished("c1", tries=3, delay_s=0)
    assert len(calls) == 3


def test_publish_returns_media_id():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"id": "m1"})

    assert make(handler).publish("c1") == "m1"
    assert seen[0].url.path == "/v24.0/42/media_publish"
    assert form(seen[0]) == {"creation_id": "c1"}


def test_publishing_usage():
    def handler(request):
        assert request.url.path == "/v24.0/42/content_publishing_limit"
        assert request.url.params["fields"] == "quota_usage,config"
        return httpx.Response(
            200,
            json={"data": [{"quota_usage": 7, "config": {"quota_total": 100, "quota_duration": 86400}}]},
        )

    assert make(handler).publishing_usage() == (7, 100)


def test_refresh_token():
    def handler(request):
        assert request.url.path == "/refresh_access_token"
        assert request.url.params["grant_type"] == "ig_refresh_token"
        assert request.url.params["access_token"] == TOKEN
        return httpx.Response(200, json={"access_token": "NEW", "token_type": "bearer", "expires_in": 5184000})

    assert make(handler).refresh_token() == ("NEW", 5184000)


def test_media_insights():
    def handler(request):
        assert request.url.path == "/v24.0/999/insights"
        assert request.url.params["metric"] == "reach,views"
        return httpx.Response(200, json={"data": [
            {"name": "reach", "period": "lifetime", "values": [{"value": 12}]},
            {"name": "views", "period": "lifetime", "values": [{"value": 30}]},
        ]})

    assert make(handler).media_insights("999", ("reach", "views")) == {"reach": 12, "views": 30}


def test_media_insights_bad_shape_raises():
    with pytest.raises(InstagramError):
        make(lambda r: httpx.Response(200, json={"data": [{"name": "reach"}]})).media_insights("1", ("reach",))


def test_error_message_surfaces_without_token():
    def handler(request):
        return httpx.Response(400, json={"error": {"message": "Invalid image", "code": 100}})

    with pytest.raises(InstagramError) as exc:
        make(handler).create_story("https://x/a.jpg")
    assert "Invalid image" in str(exc.value)
    assert TOKEN not in str(exc.value)


def test_transport_error_does_not_leak_token():
    def handler(request):
        raise httpx.ConnectError(f"boom {request.url}")

    with pytest.raises(InstagramError) as exc:
        make(handler).publish("c1")
    assert TOKEN not in str(exc.value)


def test_fake_instagram_records_and_follows_status_sequence():
    from fakes import FakeInstagram

    fake = FakeInstagram(status_sequence=["IN_PROGRESS", "ERROR"])
    cid = fake.create_story("https://x/a.jpg")
    fake.wait_finished(cid)
    with pytest.raises(InstagramError):
        fake.wait_finished(cid)
    assert [c[0] for c in fake.calls] == ["create_story", "wait_finished", "wait_finished"]


@pytest.mark.parametrize("response", [
    httpx.Response(200, json={}),
    httpx.Response(200, text="not json"),
    httpx.Response(200, json=[1]),
])
def test_malformed_2xx_responses_raise_instagram_error(response):
    gw = make(lambda r: response)
    with pytest.raises(InstagramError, match="Unexpected"):
        gw.create_story("https://x/a.jpg")
    with pytest.raises(InstagramError, match="Unexpected"):
        gw.publish("c1")
    with pytest.raises(InstagramError, match="Unexpected"):
        gw.refresh_token()


def test_refresh_token_non_numeric_expiry():
    gw = make(lambda r: httpx.Response(200, json={"access_token": "N", "expires_in": "soon"}))
    with pytest.raises(InstagramError, match="Unexpected"):
        gw.refresh_token()


def _token_gateway(tmp_path, seen):
    def handler(request):
        seen.append(request.url.params["access_token"])
        return httpx.Response(200, json={"id": "1"})

    settings = Settings(ig_access_token="ENV-TOKEN", ig_user_id="42", data_dir=tmp_path)
    return InstagramGateway(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_prefers_token_from_secrets_file(tmp_path):
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "ig_token.json").write_text('{"access_token": "FILE-TOKEN"}', encoding="utf-8")
    seen = []
    _token_gateway(tmp_path, seen).create_story("https://x/y")
    assert seen == ["FILE-TOKEN"]


def test_falls_back_to_env_token_without_file(tmp_path):
    seen = []
    _token_gateway(tmp_path, seen).create_story("https://x/y")
    assert seen == ["ENV-TOKEN"]


def test_live_stories():
    def handler(request):
        assert request.url.path == "/v24.0/42/stories"
        assert request.url.params["fields"] == "id,timestamp"
        return httpx.Response(200, json={"data": [{"id": "9", "timestamp": "2026-11-08T18:10:00+0000"}]})

    (sid, ts), = make(handler).live_stories()
    assert sid == "9" and ts.isoformat() == "2026-11-08T18:10:00+00:00"
