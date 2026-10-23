from datetime import date

import httpx

from keira import weather


class _Resp:
    def raise_for_status(self):
        pass

    def json(self):
        return {"daily": {"temperature_2m_max": [26.6], "temperature_2m_min": [18.2], "weather_code": [0]}}


def test_la_forecast_success(monkeypatch):
    seen = {}

    def fake_get(url, params=None, timeout=None):
        seen.update(url=url, params=params, timeout=timeout)
        return _Resp()

    monkeypatch.setattr(httpx, "get", fake_get)
    assert weather.la_forecast(date(2026, 10, 26)) == "sunny, 18–27°C"
    assert seen["params"]["start_date"] == seen["params"]["end_date"] == "2026-10-26"
    assert seen["params"]["timezone"] == "America/Los_Angeles"
    assert seen["timeout"] == 10


def test_la_forecast_error_returns_none(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectTimeout("slow")

    monkeypatch.setattr(httpx, "get", boom)
    assert weather.la_forecast(date(2026, 10, 26)) is None


def test_la_forecast_malformed_returns_none(monkeypatch):
    class Bad(_Resp):
        def json(self):
            return {"nope": 1}

    monkeypatch.setattr(httpx, "get", lambda *a, **k: Bad())
    assert weather.la_forecast(date(2026, 10, 26)) is None
