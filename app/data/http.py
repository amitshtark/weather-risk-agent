"""Shared HTTP GET with retry/backoff for transient failures (429, 5xx, timeouts)."""
from __future__ import annotations

import random
import threading
import time

import httpx

from app import config

RETRY_STATUS = {408, 429, 500, 502, 503, 504}
_client = httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), headers={"User-Agent": config.USER_AGENT})

# Open-Meteo counts long date ranges as several calls and returned 429s when we
# fired 8 multi-year requests in parallel, so its requests are serialised and spaced.
_host_locks: dict[str, threading.Lock] = {"archive-api.open-meteo.com": threading.Lock()}
_host_min_interval = {"archive-api.open-meteo.com": 1.0}
_host_last: dict[str, float] = {}


class UpstreamError(RuntimeError):
    """An upstream data source failed after retries."""


def get_json(url: str, params: dict | None = None, attempts: int = 4) -> dict:
    host = httpx.URL(url).host
    lock = _host_locks.get(host)
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            if lock:
                with lock:
                    wait = _host_min_interval[host] - (time.time() - _host_last.get(host, 0))
                    if wait > 0:
                        time.sleep(wait)
                    resp = _client.get(url, params=params)
                    _host_last[host] = time.time()
            else:
                resp = _client.get(url, params=params)
            if resp.status_code in RETRY_STATUS:
                raise httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
            resp.raise_for_status()
            return resp.json()
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            last_exc = exc
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            if status is not None and status not in RETRY_STATUS:
                break
            if attempt < attempts - 1:
                retry_after = exc.response.headers.get("Retry-After") if status else None
                delay = float(retry_after) if retry_after and retry_after.isdigit() else 2 ** attempt * 2
                time.sleep(min(delay, 30) + random.uniform(0, 0.5))
    raise UpstreamError(f"GET {host} failed: {last_exc}") from last_exc
