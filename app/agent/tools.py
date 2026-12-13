"""Tools the LLM can call. Each has a pydantic args model (-> JSON schema) and a deterministic implementation.

The LLM never computes scores: it chooses a tool and arguments, the code returns data.
"""
from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from app import config
from app.data import nri, nws, open_meteo, openfema
from app.schemas import Hazard, HazardOrOverall, HubId, Region, ToolCall
from app.scoring import engine, service

ALL_HAZARDS = list(config.HAZARDS)


# --- argument models -----------------------------------------------------------

class ListHubsArgs(BaseModel):
    region: Region = "all"


class RankHubsArgs(BaseModel):
    hazard: HazardOrOverall = Field("overall", description="Hazard category to rank by, or overall")
    region: Region = "all"
    top_n: int = Field(5, ge=1, le=13)


class CompareHubsArgs(BaseModel):
    hub_ids: list[HubId] = Field(min_length=2, max_length=5)
    hazards: list[Hazard] = Field(default_factory=lambda: list(ALL_HAZARDS))


class ExplainArgs(BaseModel):
    hub_id: HubId


class WeatherStatsArgs(BaseModel):
    hub_id: HubId
    year: int = Field(description="Calendar year, 1940 or later. 'Last year' = previous calendar year.", ge=1940)


class DisasterHistoryArgs(BaseModel):
    hub_id: HubId
    hazard: Literal["all", "winter", "hurricane", "flood", "severe_storm"] = Field(
        "all", description="Filter to one hazard category, or all weather events")
    since_year: int = Field(2006, ge=1953)


class AlertsArgs(BaseModel):
    hub_id: HubId


# --- implementations -------------------------------------------------------------

def _hub_brief(s: dict, hazard: str) -> dict:
    cat = s["categories"].get(hazard) if hazard != "overall" else None
    return {
        "hub_id": s["hub_id"], "hub": s["hub"], "region": s["region"],
        "score": cat["score"] if cat else s["overall"],
        "tier": cat["tier"] if cat else s["tier"],
        "overall": s["overall"], "overall_tier": s["tier"], "top_hazard": s["top_hazard"],
    }


def list_hubs(a: ListHubsArgs) -> dict:
    hubs = [h for h in config.hubs() if a.region == "all" or h["region"] == a.region]
    return {"hubs": [{k: h[k] for k in ("id", "name", "state", "region", "county")} for h in hubs]}


def rank_hubs(a: RankHubsArgs) -> dict:
    region = None if a.region == "all" else a.region
    rows = service.rank(a.hazard, region, a.top_n)
    return {
        "hazard": a.hazard, "region": a.region,
        "ranking": [{"rank": i + 1, **_hub_brief(s, a.hazard)} for i, s in enumerate(rows)],
        "method": "Deterministic score 0-100 per hazard = 0.5 NRI + 0.3 observed + 0.2 declarations "
                  "(weights redistributed if a component is absent). Overall = 0.5*max + 0.5*mean of hazards.",
        "data_window": rows[0]["data_window"] if rows else None,
    }


def _compact_category(c: dict) -> dict:
    comps = {}
    for name, comp in c["components"].items():
        if comp is None:
            comps[name] = "unavailable"
        elif comp["score"] is None:
            comps[name] = comp["rule"]
        else:
            comps[name] = {"score": comp["score"], "weight": comp.get("weight"), "points": comp.get("points"),
                           "inputs": comp["inputs"], **({"notes": comp["notes"]} if comp["notes"] else {})}
    return {"label": c["label"], "score": c["score"], "tier": c["tier"], "components": comps}


def compare_hubs(a: CompareHubsArgs) -> dict:
    out = []
    for hid in dict.fromkeys(a.hub_ids):
        s = service.hub(hid)
        out.append({"hub_id": hid, "hub": s["hub"], "overall": s["overall"], "overall_tier": s["tier"],
                    "hazards": {h: _compact_category(s["categories"][h]) for h in a.hazards}})
    return {"comparison": out, "data_window": service.hub(a.hub_ids[0])["data_window"]}


def explain_hub_score(a: ExplainArgs) -> dict:
    s = service.hub(a.hub_id)
    all_scores = service.all_scores()
    rank = sorted(all_scores, key=lambda x: -(x["overall"] or 0)).index(s) + 1
    drivers = sorted(
        ((h, c["score"]) for h, c in s["categories"].items() if c["score"] is not None),
        key=lambda x: -x[1],
    )
    return {
        "hub_id": s["hub_id"], "hub": s["hub"], "overall": s["overall"], "tier": s["tier"],
        "overall_rank": f"{rank} of {len(all_scores)}",
        "hazards_by_score": [{"hazard": h, "score": v} for h, v in drivers],
        "breakdown": {h: _compact_category(c) for h, c in s["categories"].items()},
        "tier_thresholds": config.scoring()["tiers"],
        "data_gaps": s["data_gaps"], "notes": s["notes"], "data_window": s["data_window"],
    }


def get_weather_stats(a: WeatherStatsArgs) -> dict:
    hub = config.hubs_by_id()[a.hub_id]
    latest = date.today() - timedelta(days=open_meteo.DATA_LAG_DAYS)
    if a.year > latest.year:
        raise ValueError(f"No data for {a.year}; archive ends {latest.isoformat()}")
    om = open_meteo.daily(hub, date(a.year, 1, 1), date(a.year, 12, 31))
    th = config.scoring()["metric_thresholds"]
    s = engine.period_stats(om["daily"], th)
    days = s["days"] or 1
    pct = lambda k: round(100 * s[k] / days, 1)  # noqa: E731
    return {
        "hub_id": a.hub_id, "year": a.year, "period": f"{om['start']}..{om['end']}",
        "partial_year": om["end"] != f"{a.year}-12-31",
        "days_with_data": s["days"],
        "snowfall": {
            "any_snow_days": s["any_snow_days"], "any_snow_pct": pct("any_snow_days"),
            "measurable_snow_days": s["measurable_snow_days"], "measurable_snow_pct": pct("measurable_snow_days"),
            "snow_days_1cm": s["snow_days"], "snow_days_1cm_pct": pct("snow_days"),
            "total_snowfall_cm": s["total_snowfall_cm"],
        },
        "extreme_cold_days": s["extreme_cold_days"], "min_temp_c": s["min_temp_c"],
        "heavy_rain_days": s["heavy_rain_days"], "total_precip_mm": s["total_precip_mm"],
        "strong_gust_days": s["strong_gust_days"], "extreme_gust_days": s["extreme_gust_days"],
        "max_gust_kmh": s["max_gust_kmh"],
        "definitions": {
            "any_snow": "daily snowfall_sum > 0 cm", "measurable_snow": f">= {th['measurable_snow_cm']} cm",
            "snow_day_1cm": f">= {th['snow_day_cm']} cm", "extreme_cold": f"daily min < {th['extreme_cold_c']} C",
            "heavy_rain": f"> {th['heavy_rain_mm']} mm/day", "strong_gust": f"> {th['strong_gust_kmh']} km/h",
            "extreme_gust": f"> {th['extreme_gust_kmh']} km/h",
        },
        "source": open_meteo.ATTRIBUTION + f"; grid cell at {hub['lat']},{hub['lon']} (city centre)",
    }


def get_disaster_history(a: DisasterHistoryArgs) -> dict:
    hub = config.hubs_by_id()[a.hub_id]
    decl = openfema.declarations(hub, date(a.since_year, 1, 1))
    events = openfema.weather_events(decl["rows"])
    if a.hazard != "all":
        types = config.scoring()["categories"][a.hazard]["declaration_types"]
        events = [e for e in events if e["incident_type"] in types]
    return {
        "hub_id": a.hub_id, "county": f"{hub['county']} County, {hub['state']}", "since": decl["since"],
        "hazard_filter": a.hazard, "event_count": len(events),
        "events": events[:25], "truncated": len(events) > 25,
        "source": openfema.ATTRIBUTION + " (deduplicated by incident type + begin date)",
    }


def get_active_alerts(a: AlertsArgs) -> dict:
    hub = config.hubs_by_id()[a.hub_id]
    res = nws.active_alerts(hub)
    return {"hub_id": a.hub_id, "active_alert_count": len(res["alerts"]), "alerts": res["alerts"],
            "source": nws.ATTRIBUTION}


# --- registry ----------------------------------------------------------------------

TOOLS: dict[str, tuple[type[BaseModel], Callable, str]] = {
    "list_hubs": (ListHubsArgs, list_hubs, "List the company's distribution hubs, optionally by region."),
    "rank_hubs": (RankHubsArgs, rank_hubs,
                  "Rank hubs by deterministic risk score for one hazard (winter, hurricane, flood, severe_storm) "
                  "or overall, optionally within a region (midwest, south, west)."),
    "compare_hubs": (CompareHubsArgs, compare_hubs,
                     "Side-by-side risk scores with full component breakdown for 2-5 hubs."),
    "explain_hub_score": (ExplainArgs, explain_hub_score,
                          "Explain one hub's overall risk: rank, hazard scores, and what drives each score."),
    "get_weather_stats": (WeatherStatsArgs, get_weather_stats,
                          "Observed daily weather statistics for one hub and one calendar year "
                          "(snow days and % of days, extreme cold, heavy rain, strong gusts)."),
    "get_disaster_history": (DisasterHistoryArgs, get_disaster_history,
                             "Federally declared weather disasters (FEMA) for the hub's county."),
    "get_active_alerts": (AlertsArgs, get_active_alerts, "Current National Weather Service alerts at the hub."),
}


def _strip_titles(schema):
    if isinstance(schema, dict):
        return {k: _strip_titles(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [_strip_titles(v) for v in schema]
    return schema


def declarations() -> list[dict]:
    """Function declarations for the LLM (name, description, JSON schema)."""
    return [
        {"name": name, "description": desc, "parameters_json_schema": _strip_titles(model.model_json_schema())}
        for name, (model, _, desc) in TOOLS.items()
    ]


def execute(name: str, raw_args: dict | None) -> ToolCall:
    start = time.perf_counter()
    args = dict(raw_args or {})
    try:
        if name not in TOOLS:
            raise ValueError(f"Unknown tool {name!r}")
        model, fn, _ = TOOLS[name]
        result = fn(model.model_validate(args))
        return ToolCall(name=name, args=args, ok=True, result=result,
                        duration_ms=int((time.perf_counter() - start) * 1000))
    except (ValidationError, ValueError, KeyError) as exc:
        err = f"Invalid request: {exc}"
    except Exception as exc:  # noqa: BLE001 - upstream failure is reported to the LLM, not raised
        err = f"Data source error: {exc}"
    return ToolCall(name=name, args=args, ok=False, error=err[:500],
                    duration_ms=int((time.perf_counter() - start) * 1000))
