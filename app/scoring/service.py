"""Gathers data for each hub and runs the pure scoring engine. Results are memoised briefly."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from app import config
from app.data import nri, open_meteo, openfema
from app.scoring import engine

log = logging.getLogger(__name__)
_memo: dict = {"at": 0.0, "scores": None}
_memo_lock = threading.Lock()
MEMO_SECONDS = 900


def observed_window(today: date | None = None) -> tuple[date, date]:
    """Last N complete calendar years, e.g. 2021-01-01..2025-12-31 when today is in 2026."""
    today = today or date.today()
    n = config.scoring()["observed_window_years"]
    return date(today.year - n, 1, 1), date(today.year - 1, 12, 31)


def declarations_since(today: date | None = None) -> date:
    today = today or date.today()
    years = config.scoring()["declarations_window_years"]
    return today.replace(year=today.year - years)


def compute_hub(hub_id: str) -> dict:
    hub = config.hubs_by_id()[hub_id]
    cfg = config.scoring()
    start, end = observed_window()
    notes = []

    nri_row = nri.county(hub["county_fips"])
    try:
        om = open_meteo.daily(hub, start, end)
        annual = engine.annual_averages(engine.per_year_stats(om["daily"], cfg["metric_thresholds"]))
    except Exception as exc:  # noqa: BLE001 - any upstream failure becomes a documented data gap
        log.warning("Open-Meteo failed for %s: %s", hub_id, exc)
        annual, notes = None, notes + [f"Observed weather unavailable: {exc}"]
    try:
        decl = openfema.declarations(hub, declarations_since())
        events = openfema.weather_events(decl["rows"])
    except Exception as exc:  # noqa: BLE001
        log.warning("OpenFEMA failed for %s: %s", hub_id, exc)
        events, notes = None, notes + [f"Disaster declarations unavailable: {exc}"]

    result = engine.hub_score(hub, cfg, nri_row, annual, events)
    result["notes"] = notes
    result["data_window"] = {
        "observed": f"{start.year}-{end.year} (complete calendar years)",
        "declarations_since": declarations_since().isoformat(),
        "nri_version": nri.meta()["nri_version"],
    }
    return result


def all_scores(force: bool = False) -> list[dict]:
    with _memo_lock:
        if not force and _memo["scores"] and time.time() - _memo["at"] < MEMO_SECONDS:
            return _memo["scores"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        scores = list(pool.map(compute_hub, [h["id"] for h in config.hubs()]))
    with _memo_lock:
        _memo.update(at=time.time(), scores=scores)
    return scores


def hub(hub_id: str) -> dict:
    return next(s for s in all_scores() if s["hub_id"] == hub_id)


def rank(hazard: str = "overall", region: str | None = None, top_n: int | None = None) -> list[dict]:
    rows = [s for s in all_scores() if region is None or s["region"] == region]

    def key(s):
        v = s["overall"] if hazard == "overall" else s["categories"][hazard]["score"]
        return -1 if v is None else v

    rows = sorted(rows, key=key, reverse=True)
    return rows[:top_n] if top_n else rows
