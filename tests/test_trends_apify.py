import json

import httpx
import pytest

from keira.budget import HARD_STOP_KINDS
from keira.config import Settings
from keira.trends.apify import ApifyError, ApifyGateway

ACTOR = "automation-lab/tiktok-trends-scraper"


def _gateway(tmp_path, handler):
    settings = Settings(data_dir=tmp_path, apify_token="TOKEN", _env_file=None)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ApifyGateway(settings, client=client)


def _last_row(tmp_path):
    return json.loads((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[-1])


def test_run_actor_returns_items_and_logs_usage(tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST":
            assert request.url.path == f"/v2/acts/{ACTOR.replace('/', '~')}/runs"
            assert request.url.params["waitForFinish"] == "300"
            assert request.url.params["maxTotalChargeUsd"] == "1.5"
            assert json.loads(request.content) == {"x": 1}
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "r1",
                        "status": "SUCCEEDED",
                        "defaultDatasetId": "ds1",
                        "usageTotalUsd": 0.42,
                    }
                },
            )
        assert request.url.path == "/v2/datasets/ds1/items"
        assert request.url.params["clean"] == "true"
        return httpx.Response(200, json=[{"a": 1}])

    gw = _gateway(tmp_path, handler)
    items = gw.run_actor(ACTOR, {"x": 1}, max_usd=1.5, label="tiktok:US")
    assert items == [{"a": 1}]
    row = _last_row(tmp_path)
    assert row["service"] == "apify" and row["kind"] == "trends"
    assert row["usd"] == 0.42 and row["label"] == "tiktok:US"
    assert all(r.headers["Authorization"] == "Bearer TOKEN" for r in seen)
    assert all("TOKEN" not in str(r.url) for r in seen)


def test_run_actor_polls_until_terminal(tmp_path):
    polls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                201, json={"data": {"id": "r1", "status": "RUNNING", "defaultDatasetId": "ds1"}}
            )
        if request.url.path == "/v2/actor-runs/r1":
            polls.append(request.url.params["waitForFinish"])
            status = "RUNNING" if len(polls) < 2 else "SUCCEEDED"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "r1",
                        "status": status,
                        "defaultDatasetId": "ds1",
                        "usageTotalUsd": 0.3,
                    }
                },
            )
        return httpx.Response(200, json=[{"b": 2}])

    gw = _gateway(tmp_path, handler)
    assert gw.run_actor(ACTOR, {}, max_usd=1.0, label="l") == [{"b": 2}]
    assert polls == ["60", "60"]
    assert _last_row(tmp_path)["usd"] == 0.3


def test_run_actor_failed_status_raises_and_still_logs(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json={
                "data": {
                    "id": "r1",
                    "status": "FAILED",
                    "defaultDatasetId": "ds1",
                    "usageTotalUsd": 0.1,
                }
            },
        )

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=1.0, label="tiktok:US")
    assert _last_row(tmp_path)["usd"] == 0.1


def test_run_actor_http_error_raises(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError) as exc:
        gw.run_actor(ACTOR, {}, max_usd=1.0, label="l")
    assert "TOKEN" not in str(exc.value)


def test_missing_token_raises(tmp_path):
    with pytest.raises(ApifyError):
        ApifyGateway(Settings(data_dir=tmp_path, apify_token="", _env_file=None))


def test_trend_kinds_hard_stop():
    assert {"trends", "trends_analysis", "trends_transcribe"} <= HARD_STOP_KINDS


def test_trend_config_consistent():
    from keira import config

    assert config.APIFY_ACTORS["tiktok_trends"] == ACTOR
    assert config.APIFY_RUN_START_USD >= 0
    assert set(config.APIFY_UNIT_USD) == set(config.APIFY_ACTORS) | {"tiktok_video_download"}
    # The actor takes 2-letter country codes, so no TREND_COUNTRY_LABELS map is needed.
    assert all(len(c) == 2 for c in config.TREND_COUNTRIES)
    assert not hasattr(config, "TREND_COUNTRY_LABELS")
