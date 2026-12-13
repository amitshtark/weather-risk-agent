"""Risk-change alerts (bonus). Recomputes scores, compares with the last stored snapshot, and POSTs a
webhook when a hub's overall score moves by >= THRESHOLD points or its tier changes.

Triggers: background interval (ALERT_INTERVAL_MINUTES), POST /alerts/run (webhook-triggered),
or CLI:  python -m app.alerts.job [--webhook URL]
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone

import httpx

from app import config
from app.data import cache
from app.scoring import service

log = logging.getLogger(__name__)
THRESHOLD = 2.0


def check(webhook_url: str | None = None) -> dict:
    webhook_url = webhook_url or config.env("ALERT_WEBHOOK_URL")
    scores = service.all_scores(force=True)
    changes, baseline = [], []
    for s in scores:
        prev = cache.last_score(s["hub_id"])
        cats = {h: c["score"] for h, c in s["categories"].items()}
        cache.save_score(s["hub_id"], s["overall"], s["tier"], {"categories": cats})
        if prev is None:
            baseline.append(s["hub_id"])
            continue
        delta = round(s["overall"] - prev["overall"], 1)
        if abs(delta) >= THRESHOLD or s["tier"] != prev["tier"]:
            changes.append({
                "hub_id": s["hub_id"], "hub": s["hub"],
                "previous": {"overall": prev["overall"], "tier": prev["tier"]},
                "current": {"overall": s["overall"], "tier": s["tier"]},
                "delta": delta,
                "category_deltas": {h: round((v or 0) - (prev["detail"]["categories"].get(h) or 0), 1)
                                    for h, v in cats.items()},
            })
    for ch in changes:
        delivered = False
        if webhook_url:
            try:
                httpx.post(webhook_url, json={"type": "hub_risk_changed", "at": _now(), **ch},
                           timeout=10).raise_for_status()
                delivered = True
            except httpx.HTTPError as exc:
                log.warning("Webhook delivery failed for %s: %s", ch["hub_id"], exc)
        cache.save_alert(ch["hub_id"], ch, delivered)
    return {"checked_at": _now(), "hubs_checked": len(scores), "baseline_created": baseline,
            "changes": changes, "webhook_configured": bool(webhook_url)}


def status(limit: int = 20) -> dict:
    """What GET /alerts shows: the rule, whether a check ever ran, and the latest alerts (newest first)."""
    history = cache.score_history_summary()
    alerts = cache.recent_alerts(limit)
    if history is None:
        note = "No check has run yet. POST /alerts/run once to store a baseline; later runs compare against it."
    elif not alerts:
        note = "Checks have run and no hub's score changed enough to alert."
    else:
        note = f"{len(alerts)} alert(s), newest first."
    return {
        "rule": {"overall_change_points": THRESHOLD, "or_tier_change": True},
        "webhook_configured": bool(config.env("ALERT_WEBHOOK_URL")),
        "last_check": history,
        "note": note,
        "alerts": alerts,
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Check hub risk scores and alert on changes.")
    p.add_argument("--webhook", help="URL to POST alerts to (overrides ALERT_WEBHOOK_URL)")
    print(json.dumps(check(p.parse_args().webhook), indent=2))
