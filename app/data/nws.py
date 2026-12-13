"""National Weather Service active alerts (api.weather.gov). Free, no key, needs a User-Agent."""
from __future__ import annotations

from app.data import cache
from app.data.http import get_json

URL = "https://api.weather.gov/alerts/active"
ATTRIBUTION = "NOAA National Weather Service (api.weather.gov)"


def active_alerts(hub: dict) -> dict:
    key = f"nws:{hub['id']}"

    def fetch() -> list[dict]:
        data = get_json(URL, {"point": f"{hub['lat']},{hub['lon']}"})
        return [
            {
                "event": p.get("event"), "severity": p.get("severity"), "urgency": p.get("urgency"),
                "headline": p.get("headline"), "onset": p.get("onset"), "ends": p.get("ends") or p.get("expires"),
            }
            for p in (f.get("properties", {}) for f in data.get("features", []))
        ]

    alerts, fetched_at, _ = cache.cached(key, 300, fetch)
    return {"alerts": alerts, "fetched_at": fetched_at}
