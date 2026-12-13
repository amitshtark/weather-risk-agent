"""SQLite storage: HTTP response cache, score history, chat sessions, alert events.

One file, no server: easy to run in an interview and enough for 13 hubs.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable

from app import config

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key TEXT PRIMARY KEY, fetched_at REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS score_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, computed_at REAL NOT NULL,
    hub_id TEXT NOT NULL, overall REAL NOT NULL, tier TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_score_hub ON score_history(hub_id, computed_at);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
    role TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chat_session ON chat_messages(session_id, id);
CREATE TABLE IF NOT EXISTS alert_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL,
    hub_id TEXT NOT NULL, payload TEXT NOT NULL, delivered INTEGER NOT NULL
);
"""


@contextmanager
def connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = sqlite3.connect(config.DB_PATH)
        try:
            conn.executescript(SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()


def cached(key: str, ttl_seconds: float, fetch: Callable[[], Any]) -> tuple[Any, float, bool]:
    """Return (payload, fetched_at, from_cache). Stale cache is served if a refresh fails."""
    with connect() as conn:
        row = conn.execute("SELECT fetched_at, payload FROM http_cache WHERE key=?", (key,)).fetchone()
    if row and time.time() - row[0] < ttl_seconds:
        return json.loads(row[1]), row[0], True
    try:
        payload = fetch()
    except Exception:
        if row:  # degrade gracefully: stale data beats no data
            return json.loads(row[1]), row[0], True
        raise
    now = time.time()
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO http_cache(key, fetched_at, payload) VALUES (?,?,?)",
            (key, now, json.dumps(payload)),
        )
    return payload, now, False


# --- chat sessions -----------------------------------------------------------

def append_message(session_id: str, role: str, content: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO chat_messages(session_id, role, content, created_at) VALUES (?,?,?,?)",
            (session_id, role, content, time.time()),
        )


def session_history(session_id: str, limit: int = 12) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    return [{"role": r, "content": c} for r, c in reversed(rows)]


# --- score history & alerts -------------------------------------------------

def last_score(hub_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT computed_at, overall, tier, detail FROM score_history WHERE hub_id=? "
            "ORDER BY computed_at DESC LIMIT 1",
            (hub_id,),
        ).fetchone()
    if not row:
        return None
    return {"computed_at": row[0], "overall": row[1], "tier": row[2], "detail": json.loads(row[3])}


def save_score(hub_id: str, overall: float, tier: str, detail: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO score_history(computed_at, hub_id, overall, tier, detail) VALUES (?,?,?,?,?)",
            (time.time(), hub_id, overall, tier, json.dumps(detail)),
        )


def save_alert(hub_id: str, payload: dict, delivered: bool) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO alert_events(created_at, hub_id, payload, delivered) VALUES (?,?,?,?)",
            (time.time(), hub_id, json.dumps(payload), int(delivered)),
        )


def recent_alerts(limit: int = 20) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT created_at, hub_id, payload, delivered FROM alert_events ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [{"created_at": _iso(r[0]), **json.loads(r[2]), "webhook_delivered": bool(r[3])} for r in rows]


def score_history_summary() -> dict | None:
    """When scores were last snapshotted (= last alert check) and for how many hubs; None if never."""
    with connect() as conn:
        row = conn.execute("SELECT MAX(computed_at), COUNT(DISTINCT hub_id) FROM score_history").fetchone()
    return None if row[0] is None else {"last_check_at": _iso(row[0]), "hubs_with_baseline": row[1]}


def _iso(ts: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
