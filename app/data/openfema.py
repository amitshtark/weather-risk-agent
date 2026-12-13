"""OpenFEMA Disaster Declarations Summaries v2. Free, no key.

Findings from live testing (see docs/DECISIONS.md D1):
- filter by fipsStateCode + fipsCountyCode; filtering by county *name* silently returns 0 rows
- one event can produce several declarations (emergency + major disaster) -> deduplicated here
"""
from __future__ import annotations

from datetime import date

from app.data import cache
from app.data.http import get_json

URL = "https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries"
ATTRIBUTION = "FEMA OpenFEMA Disaster Declarations Summaries (v2)"
NON_WEATHER = {"Biological", "Fire", "Earthquake", "Terrorist", "Chemical", "Toxic Substances",
               "Human Cause", "Other", "Fishing Losses", "Volcanic Eruption", "Mud/Landslide"}


def declarations(hub: dict, since: date) -> dict:
    fips = hub["county_fips"]
    key = f"openfema:{fips}:{since}"

    def fetch() -> list[dict]:
        data = get_json(URL, {
            "$filter": (f"fipsStateCode eq '{fips[:2]}' and fipsCountyCode eq '{fips[2:]}' "
                        f"and declarationDate ge '{since.isoformat()}T00:00:00.000Z'"),
            "$select": "disasterNumber,declarationType,declarationDate,incidentType,declarationTitle,incidentBeginDate",
            "$orderby": "declarationDate desc",
            "$top": "1000",
        })
        return data["DisasterDeclarationsSummaries"]

    rows, fetched_at, _ = cache.cached(key, 86400, fetch)
    return {"rows": rows, "fetched_at": fetched_at, "since": since.isoformat()}


def weather_events(rows: list[dict]) -> list[dict]:
    """Collapse declarations into distinct weather events keyed by (incident type, begin date)."""
    events: dict[tuple, dict] = {}
    for r in rows:
        if r["incidentType"] in NON_WEATHER:
            continue
        k = (r["incidentType"], (r.get("incidentBeginDate") or r["declarationDate"])[:10])
        ev = events.setdefault(k, {
            "incident_type": r["incidentType"],
            "title": r["declarationTitle"].title(),
            "begin_date": k[1],
            "declarations": [],
        })
        ev["declarations"].append(f"{r['declarationType']}-{r['disasterNumber']}")
    return sorted(events.values(), key=lambda e: e["begin_date"], reverse=True)
