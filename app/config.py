"""Loads config files and environment once. Everything tunable lives in config/."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
DB_PATH = Path(os.getenv("APP_DB_PATH", DATA_DIR / "app.db"))
NRI_SNAPSHOT_PATH = DATA_DIR / "nri_snapshot.json"

load_dotenv(ROOT / ".env")

USER_AGENT = "weather-risk-agent/0.1 (demo project)"
REGIONS = ("midwest", "south", "west")
HAZARDS = ("winter", "hurricane", "flood", "severe_storm")


def _load(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def hubs() -> list[dict]:
    return _load("hubs.yaml")["hubs"]


@lru_cache
def hubs_by_id() -> dict[str, dict]:
    return {h["id"]: h for h in hubs()}


@lru_cache
def scoring() -> dict:
    return _load("scoring.yaml")


@lru_cache
def llm() -> dict:
    return _load("llm.yaml")


def env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default
