import json

import httpx
import pytest

from keira.budget import HARD_STOP_KINDS
from keira.config import APIFY_RUN_START_USD, Settings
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


def _running(run_id="r1"):
    return httpx.Response(
        201, json={"data": {"id": run_id, "status": "RUNNING", "defaultDatasetId": "ds1"}}
    )


def test_run_actor_deadline_aborts_and_logs_real_usage(tmp_path, monkeypatch):
    from keira.trends import apify

    clock = iter([0.0, apify.MAX_WAIT_S + 1.0])
    monkeypatch.setattr(apify.time, "monotonic", lambda: next(clock))
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST" and request.url.path.endswith("/abort"):
            return httpx.Response(200, json={"data": {"id": "r1", "status": "ABORTING"}})
        if request.method == "POST":
            return _running()
        assert request.url.path == "/v2/actor-runs/r1"
        return httpx.Response(
            200, json={"data": {"id": "r1", "status": "ABORTED", "usageTotalUsd": 0.77}}
        )

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=2.0, label="l")
    abort = [r for r in seen if r.url.path == "/v2/actor-runs/r1/abort"]
    assert len(abort) == 1 and abort[0].method == "POST"
    assert all(r.headers["Authorization"] == "Bearer TOKEN" for r in seen)
    assert all("TOKEN" not in str(r.url) for r in seen)
    assert _last_row(tmp_path)["usd"] == 0.77


def test_run_actor_poll_failure_aborts_and_logs_max_usd(tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST" and not request.url.path.endswith("/abort"):
            return _running()
        return httpx.Response(503, text="down")

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=2.0, label="l")
    assert any(r.url.path == "/v2/actor-runs/r1/abort" for r in seen)
    row = _last_row(tmp_path)
    assert row["usd"] == 2.0 and row["kind"] == "trends"


def test_run_actor_poll_transport_error_aborts_and_logs(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and not request.url.path.endswith("/abort"):
            return _running()
        if request.url.path.endswith("/abort"):
            return httpx.Response(200, json={"data": {}})
        if "waitForFinish" in request.url.params:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"data": {"id": "r1", "usageTotalUsd": 0.5}})

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=2.0, label="l")
    assert _last_row(tmp_path)["usd"] == 0.5


@pytest.mark.parametrize("body", [{}, {"data": None}, {"data": {"status": "RUNNING"}}, "not json"])
def test_run_actor_malformed_start_response_is_apify_error(tmp_path, body):
    def handler(request: httpx.Request) -> httpx.Response:
        if body == "not json":
            return httpx.Response(201, text="<html>")
        return httpx.Response(201, json=body)

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=1.0, label="l")


def test_run_actor_missing_dataset_id_is_apify_error_but_logged(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201, json={"data": {"id": "r1", "status": "SUCCEEDED", "usageTotalUsd": 0.2}}
        )

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=1.0, label="l")
    assert _last_row(tmp_path)["usd"] == 0.2


def test_run_actor_malformed_items_is_apify_error(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "r1",
                        "status": "SUCCEEDED",
                        "defaultDatasetId": "ds1",
                        "usageTotalUsd": 0.2,
                    }
                },
            )
        return httpx.Response(200, text="not json")

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=1.0, label="l")
    assert _last_row(tmp_path)["usd"] == 0.2


def test_run_actor_unreadable_usage_logs_max_usd(tmp_path, monkeypatch):
    """Abandon path: the run may still be charging, so unreadable usage records the cap."""
    monkeypatch.setattr("keira.trends.apify.MAX_WAIT_S", -1)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/runs"):
            return httpx.Response(201, json={"data": {"id": "r1", "status": "RUNNING"}})
        if request.method == "POST":  # abort
            return httpx.Response(200, json={"data": {}})
        return httpx.Response(200, json={"data": {"id": "r1", "status": "ABORTED", "usageTotalUsd": None}})

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=1.25, label="l")
    assert _last_row(tmp_path)["usd"] == 1.25


def test_run_actor_succeeded_without_usage_logs_estimate(tmp_path, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(201, json={"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "ds"}})
        return httpx.Response(200, json=[{"a": 1}, {"a": 2}, {"a": 3}])

    gw = _gateway(tmp_path, handler)
    items = gw.run_actor(ACTOR, {}, max_usd=5.0, label="l", unit_usd=0.01)
    assert len(items) == 3
    assert _last_row(tmp_path)["usd"] == pytest.approx(APIFY_RUN_START_USD + 0.03)
    err = capsys.readouterr().err
    assert "no readable usage" in err and "TOKEN" not in err


def test_run_actor_failed_without_usage_logs_start_fee_only(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"data": {"id": "r1", "status": "FAILED"}})

    gw = _gateway(tmp_path, handler)
    with pytest.raises(ApifyError):
        gw.run_actor(ACTOR, {}, max_usd=5.0, label="l", unit_usd=0.01)
    assert _last_row(tmp_path)["usd"] == pytest.approx(APIFY_RUN_START_USD)


def test_run_actor_usage_estimate_is_capped_at_max_usd(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(201, json={"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "ds"}})
        return httpx.Response(200, json=[{"a": 1}] * 10)

    gw = _gateway(tmp_path, handler)
    gw.run_actor(ACTOR, {}, max_usd=0.06, label="l", unit_usd=0.01)
    assert _last_row(tmp_path)["usd"] == pytest.approx(0.06)


def test_storage_headers_only_for_apify_api_host(tmp_path):
    gw = _gateway(tmp_path, lambda r: None)
    assert gw.storage_headers("https://api.apify.com/v2/key-value-stores/s/records/v.mp4")["Authorization"].startswith("Bearer ")
    assert gw.storage_headers("https://v16.tiktokcdn.com/v.mp4") is None
    assert gw.storage_headers("https://api.apify.com.evil.example/v.mp4") is None
