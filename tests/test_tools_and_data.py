"""Invalid inputs to tools, data-layer resilience, schema contracts and the degraded-mode router (offline)."""
from datetime import date

import httpx
import pytest
from pydantic import ValidationError

from app import config
from app.agent import fallback, tools
from app.data import cache, http, openfema
from app.schemas import AgentAnswer
from app.scoring import engine


# --- tools reject bad arguments instead of crashing or guessing --------------------

@pytest.mark.parametrize("name,args,expect", [
    ("explain_hub_score", {"hub_id": "boston"}, "Invalid request"),          # hub we don't have
    ("explain_hub_score", {}, "Invalid request"),                             # missing required arg
    ("rank_hubs", {"hazard": "earthquake"}, "Invalid request"),               # hazard outside scope
    ("rank_hubs", {"region": "northeast"}, "Invalid request"),                # region outside scope
    ("rank_hubs", {"top_n": 0}, "Invalid request"),                           # out of bounds
    ("rank_hubs", {"top_n": 500}, "Invalid request"),
    ("compare_hubs", {"hub_ids": ["miami"]}, "Invalid request"),              # needs >= 2 hubs
    ("get_weather_stats", {"hub_id": "denver", "year": 1800}, "Invalid request"),  # before archive
    ("get_weather_stats", {"hub_id": "denver", "year": 2999}, "Invalid request"),  # future year
    ("get_disaster_history", {"hub_id": "miami", "since_year": 1900}, "Invalid request"),
    ("delete_all_data", {}, "Invalid request"),                               # unknown tool
])
def test_tools_reject_invalid_args(name, args, expect):
    res = tools.execute(name, args)
    assert not res.ok and res.error.startswith(expect)


def test_tool_upstream_failure_is_reported_not_raised(monkeypatch):
    def boom(*a, **k):
        raise http.UpstreamError("Open-Meteo down")
    monkeypatch.setattr(tools.open_meteo, "daily", boom)
    res = tools.execute("get_weather_stats", {"hub_id": "denver", "year": 2024})
    assert not res.ok and "Data source error" in res.error


def test_tool_schemas_use_enums_for_hubs():
    decl = {d["name"]: d for d in tools.declarations()}
    hub_schema = decl["explain_hub_score"]["parameters_json_schema"]["properties"]["hub_id"]
    assert set(hub_schema["enum"]) == set(config.hubs_by_id())
    assert all("title" not in str(d["parameters_json_schema"]) for d in decl.values())


# --- AgentAnswer contract ------------------------------------------------------------

def _answer(**over):
    base = dict(answer="x", hubs_referenced=[], key_points=[], assumptions=[], confidence="high",
                confidence_reason="r", out_of_scope=False, follow_up_suggestions=[])
    return {**base, **over}


@pytest.mark.parametrize("bad", [
    {"hubs_referenced": ["boston"]},             # hub outside enum
    {"confidence": "very high"},                 # not in enum
    {"follow_up_suggestions": ["a", "b", "c", "d"]},  # max 3
    {"out_of_scope": "maybe"},                   # wrong type
])
def test_agent_answer_schema_rejects(bad):
    with pytest.raises(ValidationError):
        AgentAnswer.model_validate(_answer(**bad))


def test_agent_answer_missing_required_field():
    data = _answer()
    del data["confidence"]
    with pytest.raises(ValidationError):
        AgentAnswer.model_validate(data)


# --- data layer ----------------------------------------------------------------------------

def test_http_retries_transient_errors_then_succeeds(monkeypatch):
    calls = []

    def fake_get(url, params=None):
        calls.append(1)
        req = httpx.Request("GET", url)
        if len(calls) < 3:
            return httpx.Response(503, request=req)
        return httpx.Response(200, json={"ok": True}, request=req)
    monkeypatch.setattr(http._client, "get", fake_get)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    assert http.get_json("https://example.org/x") == {"ok": True} and len(calls) == 3


def test_http_does_not_retry_client_errors(monkeypatch):
    calls = []

    def fake_get(url, params=None):
        calls.append(1)
        return httpx.Response(404, request=httpx.Request("GET", url))
    monkeypatch.setattr(http._client, "get", fake_get)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    with pytest.raises(http.UpstreamError):
        http.get_json("https://example.org/x")
    assert len(calls) == 1


def test_cache_serves_stale_data_when_refresh_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    cache.cached("k", 0, lambda: {"v": 1})  # stored, immediately stale (ttl 0)

    def fail():
        raise http.UpstreamError("down")
    payload, _, from_cache = cache.cached("k", 0, fail)
    assert payload == {"v": 1} and from_cache


def test_cache_raises_when_no_data_at_all(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    with pytest.raises(http.UpstreamError):
        cache.cached("never", 60, lambda: (_ for _ in ()).throw(http.UpstreamError("down")))


def test_openfema_dedupes_and_drops_non_weather():
    rows = [
        {"incidentType": "Severe Ice Storm", "incidentBeginDate": "2021-02-11T00:00:00Z", "declarationDate": "2021-02-14",
         "declarationTitle": "SEVERE WINTER STORM", "declarationType": "EM", "disasterNumber": 3554},
        {"incidentType": "Severe Ice Storm", "incidentBeginDate": "2021-02-11T00:00:00Z", "declarationDate": "2021-02-19",
         "declarationTitle": "SEVERE WINTER STORMS", "declarationType": "DR", "disasterNumber": 4586},
        {"incidentType": "Biological", "incidentBeginDate": "2020-01-20T00:00:00Z", "declarationDate": "2020-03-13",
         "declarationTitle": "COVID-19", "declarationType": "EM", "disasterNumber": 3458},
    ]
    events = openfema.weather_events(rows)
    assert len(events) == 1 and events[0]["declarations"] == ["EM-3554", "DR-4586"]


# --- engine edge cases ---------------------------------------------------------------------

def test_engine_all_sources_missing_gives_unknown_not_zero():
    cfg = config.scoring()
    res = engine.hub_score({"id": "x", "name": "X", "state": "TX", "region": "south"}, cfg, None, None, None)
    assert res["overall"] is None and res["tier"] == "unknown"
    assert all(c["score"] is None for c in res["categories"].values())


def test_period_stats_empty_and_null_series():
    s = engine.period_stats({"time": ["2025-01-01"], "snowfall_sum": [None], "precipitation_sum": [None],
                             "temperature_2m_min": [None], "wind_gusts_10m_max": [None]},
                            config.scoring()["metric_thresholds"])
    assert s["snow_days"] == 0 and s["missing_days"] == 1 and s["max_gust_kmh"] is None


# --- degraded-mode keyword router ----------------------------------------------------------

@pytest.mark.parametrize("text,hubs", [
    ("Why is Kansas City risky?", ["kansas_city"]),
    ("compare los angeles and DENVER", ["denver", "los_angeles"]),
    ("Is Dallasville a hub?", []),          # word boundary: no partial matches
    ("What about Boston?", []),
])
def test_router_finds_hubs(text, hubs):
    assert sorted(fallback._find_hubs(text)) == sorted(hubs)


@pytest.mark.parametrize("text,hazard", [
    ("snow and ice", "winter"), ("hurricane season", "hurricane"), ("flooding", "flood"),
    ("tornado alley", "severe_storm"), ("general risk", "overall"),
])
def test_router_hazards(text, hazard):
    assert fallback._find_hazard(text) == hazard


def test_last_year_is_previous_calendar_year():
    from app.scoring import service
    start, end = service.observed_window(date(2026, 1, 3))
    assert (start, end) == (date(2021, 1, 1), date(2025, 12, 31))
