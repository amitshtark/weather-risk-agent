"""FEMA National Risk Index: read from the committed snapshot (refresh: python -m scripts.load_nri)."""
from __future__ import annotations

import json
from functools import lru_cache

from app import config

ATTRIBUTION = "FEMA National Risk Index (county level)"
HAZARD_NAMES = {
    "WNTW": "Winter Weather", "ISTM": "Ice Storm", "CWAV": "Cold Wave", "HRCN": "Hurricane",
    "IFLD": "Inland Flooding", "CFLD": "Coastal Flooding", "TRND": "Tornado",
    "SWND": "Strong Wind", "HAIL": "Hail",
}


@lru_cache
def snapshot() -> dict:
    return json.loads(config.NRI_SNAPSHOT_PATH.read_text(encoding="utf-8"))


def county(fips: str) -> dict | None:
    return snapshot()["counties"].get(fips)


def meta() -> dict:
    s = snapshot()
    return {"nri_version": s["nri_version"], "pulled_at": s["pulled_at"], "source": s["source"]}
