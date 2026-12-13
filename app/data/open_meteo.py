"""Open-Meteo Historical Weather API (ERA5 reanalysis). Free, no key, CC BY 4.0."""
from __future__ import annotations

from datetime import date, timedelta

from app.data import cache
from app.data.http import get_json

URL = "https://archive-api.open-meteo.com/v1/archive"
DAILY_VARS = ["snowfall_sum", "precipitation_sum", "temperature_2m_min", "temperature_2m_max", "wind_gusts_10m_max"]
ATTRIBUTION = "Weather data by Open-Meteo.com (ERA5 reanalysis), CC BY 4.0"
DATA_LAG_DAYS = 5  # archive is complete up to ~5 days ago


def daily(hub: dict, start: date, end: date) -> dict:
    """Daily series for a hub between start and end (inclusive), clipped to available data."""
    latest = date.today() - timedelta(days=DATA_LAG_DAYS)
    end = min(end, latest)
    if end < start:
        raise ValueError(f"No archive data available for {start}..{end}")
    # finished periods never change -> cache long; recent ones refresh daily
    ttl = 30 * 86400 if end < latest - timedelta(days=30) else 86400
    key = f"open_meteo:{hub['id']}:{start}:{end}"

    def fetch() -> dict:
        data = get_json(URL, {
            "latitude": hub["lat"], "longitude": hub["lon"],
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            "daily": ",".join(DAILY_VARS), "timezone": "auto",
        })
        return {"daily": data["daily"], "units": data.get("daily_units", {})}

    payload, fetched_at, _ = cache.cached(key, ttl, fetch)
    payload["fetched_at"] = fetched_at
    payload["start"], payload["end"] = start.isoformat(), end.isoformat()
    return payload
