"""Degraded mode (layer 3): answer without any LLM using keyword routing + deterministic tools.

Used when every configured model fails. It proves the scores do not depend on the LLM.
"""
from __future__ import annotations

import re
from datetime import date

from app import config
from app.agent import tools
from app.schemas import AgentAnswer, ToolCall

HAZARD_WORDS = {
    "winter": ["winter", "snow", "ice", "icy", "cold", "freez", "blizzard"],
    "hurricane": ["hurricane", "tropical", "cyclone"],
    "flood": ["flood", "rain", "inundat"],
    "severe_storm": ["tornado", "hail", "thunder", "wind", "severe storm"],
}


def _find_hubs(text: str) -> list[str]:
    t = text.lower()
    found = []
    for h in config.hubs():
        names = {h["name"].lower(), h["id"].replace("_", " ")}
        if any(re.search(rf"\b{re.escape(n)}\b", t) for n in names):
            found.append(h["id"])
    return found


def _find_hazard(text: str) -> str:
    t = text.lower()
    for hazard, words in HAZARD_WORDS.items():
        if any(w in t for w in words):
            return hazard
    return "overall"


def _find_region(text: str) -> str:
    t = text.lower()
    return next((r for r in config.REGIONS if r in t), "all")


def answer(message: str, reason: str) -> tuple[AgentAnswer, list[ToolCall]]:
    hubs, hazard, region = _find_hubs(message), _find_hazard(message), _find_region(message)
    note = f"AI narrative unavailable ({reason}). This is a deterministic summary from the scoring engine."

    if len(hubs) == 1 and re.search(r"%|percent|how many days|days", message.lower()):
        call = tools.execute("get_weather_stats", {"hub_id": hubs[0], "year": date.today().year - 1})
        if call.ok:
            r = call.result
            sf = r["snowfall"]
            text = (f"{hubs[0]} in {r['year']}: snowfall on {sf['any_snow_pct']}% of days ({sf['any_snow_days']} days); "
                    f"{sf['snow_days_1cm_pct']}% of days had >= 1 cm. Extreme-cold days: {r['extreme_cold_days']}; "
                    f"heavy-rain days: {r['heavy_rain_days']}; strong-gust days: {r['strong_gust_days']}.")
            return _wrap(text, hubs, note), [call]
    if len(hubs) >= 2:
        call = tools.execute("compare_hubs", {"hub_ids": hubs[:5]})
        if call.ok:
            lines = [f"{c['hub']}: overall {c['overall']} ({c['overall_tier']}); " +
                     ", ".join(f"{h} {v['score']}" for h, v in c["hazards"].items())
                     for c in call.result["comparison"]]
            return _wrap("\n".join(lines), hubs, note), [call]
    if len(hubs) == 1:
        call = tools.execute("explain_hub_score", {"hub_id": hubs[0]})
        if call.ok:
            r = call.result
            text = (f"{r['hub']}: overall {r['overall']} ({r['tier']}), rank {r['overall_rank']}. Hazards: " +
                    ", ".join(f"{d['hazard']} {d['score']}" for d in r["hazards_by_score"]))
            return _wrap(text, hubs, note), [call]
    call = tools.execute("rank_hubs", {"hazard": hazard, "region": region, "top_n": 5})
    if call.ok:
        rows = call.result["ranking"]
        text = f"Top hubs by {hazard} risk ({region}): " + "; ".join(
            f"{r['rank']}. {r['hub']} {r['score']} ({r['tier']})" for r in rows)
        return _wrap(text, [r["hub_id"] for r in rows], note), [call]
    return _wrap("Risk data is temporarily unavailable. Please try again shortly.", [], note, "low"), [call]


def _wrap(text: str, hubs: list[str], note: str, confidence: str = "medium") -> AgentAnswer:
    return AgentAnswer(
        answer=text, hubs_referenced=hubs, key_points=[], assumptions=[note],
        confidence=confidence, confidence_reason="Scores are deterministic; the question was routed by keywords.",
        out_of_scope=False, follow_up_suggestions=[],
    )
