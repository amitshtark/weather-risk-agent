"""FastAPI app: the agent API used by the chat UI, plus read-only score endpoints and alerts."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.concurrency import run_in_threadpool

from app import config
from app.agent import loop
from app.alerts import job
from app.data import cache, nri
from app.schemas import ChatRequest, ChatResponse, HazardOrOverall, Region
from app.scoring import service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


async def _alert_loop(minutes: int) -> None:
    while True:
        try:
            result = await run_in_threadpool(job.check)
            log.info("Alert check: %d change(s)", len(result["changes"]))
        except Exception:  # noqa: BLE001
            log.exception("Alert check failed")
        await asyncio.sleep(minutes * 60)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # warm the cache in the background so the first chat question is fast
    warm = asyncio.create_task(run_in_threadpool(service.all_scores))
    minutes = int(config.env("ALERT_INTERVAL_MINUTES", "0"))
    alerts = asyncio.create_task(_alert_loop(minutes)) if minutes > 0 else None
    yield
    for t in (warm, alerts):
        if t:
            t.cancel()


app = FastAPI(title="Weather Risk Intelligence Agent", version="0.1.0", lifespan=lifespan)


@app.get("/", include_in_schema=False)
def ui():
    return FileResponse(config.ROOT / "web" / "index.html")


@app.get("/health")
def health():
    return {"status": "ok", "llm_configured": bool(config.env("GEMINI_API_KEY")),
            "models": config.llm()["models"], "nri": nri.meta()}


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest) -> ChatResponse:
    return loop.run_turn(req.message, req.session_id)


@app.get("/hubs")
def hubs():
    return config.hubs()


@app.get("/scores")
def scores(hazard: HazardOrOverall = "overall", region: Region = "all", top_n: int | None = Query(None, ge=1, le=13)):
    rows = service.rank(hazard, None if region == "all" else region, top_n)
    return [{"rank": i + 1, "hub_id": s["hub_id"], "hub": s["hub"], "region": s["region"],
             "score": s["overall"] if hazard == "overall" else s["categories"][hazard]["score"],
             "overall": s["overall"], "tier": s["tier"], "top_hazard": s["top_hazard"]}
            for i, s in enumerate(rows)]


@app.get("/scores/{hub_id}")
def score(hub_id: str):
    if hub_id not in config.hubs_by_id():
        raise HTTPException(404, f"Unknown hub {hub_id!r}")
    return service.hub(hub_id)


@app.post("/alerts/run")
def run_alerts():
    """Webhook-triggerable: recompute scores and alert on changes."""
    return job.check()


@app.get("/alerts")
def alerts(limit: int = Query(20, ge=1, le=200)):
    """Alert rule, when the last check ran, and the latest alerts (newest first)."""
    return job.status(limit)
