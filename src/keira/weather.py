from datetime import date

import httpx

URL = "https://api.open-meteo.com/v1/forecast"

_CODES = (
    ({0}, "sunny"),
    ({1, 2}, "mostly sunny"),
    ({3}, "overcast"),
    ({45, 48}, "foggy"),
    ({51, 53, 55, 56, 57}, "drizzly"),
    ({61, 63, 65, 66, 67, 80, 81, 82}, "rainy"),
    ({71, 73, 75, 77, 85, 86}, "snowy"),
    ({95, 96, 99}, "stormy"),
)


def _describe(code: int) -> str:
    for codes, label in _CODES:
        if code in codes:
            return label
    return "mixed weather"


def la_forecast(d: date) -> str | None:
    """Short Los Angeles forecast for d, e.g. "sunny, 18–27°C"; None on any failure."""
    try:
        r = httpx.get(
            URL,
            params={
                "latitude": 34.05,
                "longitude": -118.24,
                "daily": "temperature_2m_max,temperature_2m_min,weather_code",
                "timezone": "America/Los_Angeles",
                "start_date": d.isoformat(),
                "end_date": d.isoformat(),
            },
            timeout=10,
        )
        r.raise_for_status()
        daily = r.json()["daily"]
        hi = round(daily["temperature_2m_max"][0])
        lo = round(daily["temperature_2m_min"][0])
        code = int(daily["weather_code"][0])
        return f"{_describe(code)}, {lo}–{hi}°C"
    except Exception:
        return None
