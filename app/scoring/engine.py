"""Deterministic risk scoring. Pure functions only: no I/O, no LLM.

Inputs are already-fetched data; outputs are plain dicts with a full breakdown
so every number in an answer can be traced back to a source and a rule.
"""
from __future__ import annotations

from collections import defaultdict


# --- observed weather metrics -------------------------------------------------

def period_stats(daily: dict, th: dict) -> dict:
    """Event-day counts and totals for a daily Open-Meteo series."""
    snow = daily.get("snowfall_sum") or []
    precip = daily.get("precipitation_sum") or []
    tmin = daily.get("temperature_2m_min") or []
    gust = daily.get("wind_gusts_10m_max") or []
    days = len(daily.get("time") or [])

    def count(series, pred):
        return sum(1 for v in series if v is not None and pred(v))

    return {
        "days": days,
        "any_snow_days": count(snow, lambda v: v > 0),
        "measurable_snow_days": count(snow, lambda v: v >= th["measurable_snow_cm"]),
        "snow_days": count(snow, lambda v: v >= th["snow_day_cm"]),
        "extreme_cold_days": count(tmin, lambda v: v < th["extreme_cold_c"]),
        "heavy_rain_days": count(precip, lambda v: v > th["heavy_rain_mm"]),
        "strong_gust_days": count(gust, lambda v: v > th["strong_gust_kmh"]),
        "extreme_gust_days": count(gust, lambda v: v > th["extreme_gust_kmh"]),
        "total_snowfall_cm": round(sum(v for v in snow if v is not None), 1),
        "total_precip_mm": round(sum(v for v in precip if v is not None), 1),
        "max_gust_kmh": max((v for v in gust if v is not None), default=None),
        "min_temp_c": min((v for v in tmin if v is not None), default=None),
        "missing_days": sum(1 for v in snow if v is None),
    }


def per_year_stats(daily: dict, th: dict) -> dict[int, dict]:
    """Split a multi-year daily series by calendar year and compute period_stats for each."""
    buckets: dict[int, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    keys = [k for k in daily if k != "time"]
    for i, t in enumerate(daily.get("time") or []):
        b = buckets[int(t[:4])]
        b["time"].append(t)
        for k in keys:
            b[k].append(daily[k][i])
    return {year: period_stats(b, th) for year, b in sorted(buckets.items())}


def annual_averages(per_year: dict[int, dict]) -> dict:
    if not per_year:
        return {}
    n = len(per_year)
    metrics = [k for k in next(iter(per_year.values())) if k.endswith("_days")]
    return {m: round(sum(y[m] for y in per_year.values()) / n, 2) for m in metrics}


# --- scoring primitives --------------------------------------------------------

def normalize(value: float, cap: float) -> float:
    """Map a raw value onto 0-100 against a fixed cap (not relative to other hubs)."""
    if cap <= 0:
        raise ValueError("cap must be positive")
    return round(max(0.0, min(100.0, value / cap * 100.0)), 1)


def tier(score: float, tiers: dict) -> str:
    if score > tiers["high_above"]:
        return "high"
    if score < tiers["low_below"]:
        return "low"
    return "medium"


def _nri_component(cat: dict, nri_row: dict | None) -> dict | None:
    if nri_row is None:
        return None
    parts, notes = {}, []
    for code in cat["nri_hazards"]:
        v = nri_row.get(f"{code}_ALR_NPCTL")
        if v is None:
            notes.append(f"{code}: not applicable in NRI (treated as 0)")
            v = 0.0
        parts[code] = round(float(v), 1)
    return {"score": max(parts.values()), "inputs": parts, "rule": "max of NRI loss-rate national percentiles",
            "notes": notes}


def _observed_component(cat: dict, annual: dict | None) -> dict | None:
    if not cat["observed"]:
        return {"score": None, "inputs": {}, "rule": "no observed metric for this hazard", "notes": []}
    if annual is None:
        return None
    parts = {}
    for m in cat["observed"]:
        per_year = annual.get(m["metric"], 0.0)
        parts[m["metric"]] = {"per_year": per_year, "cap_per_year": m["cap_per_year"],
                              "score": normalize(per_year, m["cap_per_year"])}
    score = round(sum(p["score"] for p in parts.values()) / len(parts), 1)
    return {"score": score, "inputs": parts, "rule": "mean of normalised annual event-day counts", "notes": []}


def _declarations_component(cat: dict, events: list[dict] | None) -> dict | None:
    if events is None:
        return None
    matched = [e for e in events if e["incident_type"] in cat["declaration_types"]]
    return {
        "score": normalize(len(matched), cat["declarations_cap"]),
        "inputs": {"events": len(matched), "cap": cat["declarations_cap"],
                   "examples": [f"{e['begin_date'][:4]} {e['title']}" for e in matched[:4]]},
        "rule": "distinct declared events in window, normalised to cap",
        "notes": [],
    }


def category_score(cat: dict, weights: dict, tiers: dict, nri_row: dict | None,
                   annual: dict | None, events: list[dict] | None) -> dict:
    comps = {
        "nri": _nri_component(cat, nri_row),
        "observed": _observed_component(cat, annual),
        "declarations": _declarations_component(cat, events),
    }
    gaps = [name for name, c in comps.items() if c is None]
    usable = {name: c for name, c in comps.items() if c is not None and c["score"] is not None}
    total_w = sum(weights[name] for name in usable)
    if not usable or total_w == 0:
        return {"label": cat["label"], "score": None, "tier": "unknown", "components": comps, "data_gaps": gaps}
    score = 0.0
    for name, c in usable.items():
        w = weights[name] / total_w  # redistribute weight of missing / not-applicable components
        c["weight"] = round(w, 3)
        c["points"] = round(w * c["score"], 1)
        score += w * c["score"]
    score = round(score, 1)
    return {"label": cat["label"], "score": score, "tier": tier(score, tiers), "components": comps,
            "data_gaps": gaps}


def overall_score(categories: dict[str, dict], cfg: dict) -> float | None:
    scores = [c["score"] for c in categories.values() if c["score"] is not None]
    if not scores:
        return None
    o = cfg["overall"]
    return round(o["max_weight"] * max(scores) + o["mean_weight"] * sum(scores) / len(scores), 1)


def hub_score(hub: dict, cfg: dict, nri_row: dict | None, annual: dict | None,
              events: list[dict] | None) -> dict:
    cats = {
        name: category_score(cat, cfg["weights"], cfg["tiers"], nri_row, annual, events)
        for name, cat in cfg["categories"].items()
    }
    overall = overall_score(cats, cfg)
    ranked = sorted((c for c in cats.items() if c[1]["score"] is not None), key=lambda c: -c[1]["score"])
    gaps = sorted({g for c in cats.values() for g in c["data_gaps"]})
    return {
        "hub_id": hub["id"],
        "hub": f"{hub['name']}, {hub['state']}",
        "region": hub["region"],
        "overall": overall,
        "tier": tier(overall, cfg["tiers"]) if overall is not None else "unknown",
        "top_hazard": ranked[0][0] if ranked else None,
        "categories": cats,
        "data_gaps": gaps,
    }
