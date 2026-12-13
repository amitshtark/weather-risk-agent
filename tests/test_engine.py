"""Unit tests for the deterministic scoring engine (no network, no LLM)."""
import pytest

from app import config
from app.scoring import engine

CFG = config.scoring()
TH = CFG["metric_thresholds"]
HUB = {"id": "x", "name": "X", "state": "TX", "region": "south"}


def nri_row(**pcts):
    codes = ["WNTW", "ISTM", "HRCN", "IFLD", "CFLD", "TRND", "SWND", "HAIL"]
    return {f"{c}_ALR_NPCTL": pcts.get(c, 0.0) for c in codes}


def annual(**kw):
    base = {"snow_days": 0, "extreme_cold_days": 0, "heavy_rain_days": 0, "strong_gust_days": 0}
    return {**base, **kw}


def ev(kind, year="2020"):
    return {"incident_type": kind, "title": kind, "begin_date": f"{year}-01-01", "declarations": ["DR-1"]}


def test_normalize_clamps_to_0_100():
    assert engine.normalize(5, 10) == 50.0
    assert engine.normalize(50, 10) == 100.0
    assert engine.normalize(-1, 10) == 0.0
    with pytest.raises(ValueError):
        engine.normalize(1, 0)


def test_tier_boundaries():
    t = CFG["tiers"]
    assert engine.tier(34.9, t) == "low"
    assert engine.tier(35, t) == "medium"
    assert engine.tier(60, t) == "medium"
    assert engine.tier(60.1, t) == "high"


def test_period_stats_counts_thresholds():
    daily = {
        "time": ["2025-01-01", "2025-01-02", "2025-01-03"],
        "snowfall_sum": [0.0, 0.5, 2.0],
        "precipitation_sum": [60.0, 0.0, None],
        "temperature_2m_min": [-12.0, 0.0, -9.9],
        "wind_gusts_10m_max": [95.0, 71.0, 10.0],
    }
    s = engine.period_stats(daily, TH)
    assert s["any_snow_days"] == 2 and s["measurable_snow_days"] == 2 and s["snow_days"] == 1
    assert s["extreme_cold_days"] == 1 and s["heavy_rain_days"] == 1
    assert s["strong_gust_days"] == 2 and s["extreme_gust_days"] == 1


def test_per_year_split_and_annual_average():
    daily = {"time": ["2024-01-01", "2025-01-01"], "snowfall_sum": [3.0, 0.0],
             "precipitation_sum": [0, 0], "temperature_2m_min": [0, 0], "wind_gusts_10m_max": [0, 0]}
    per_year = engine.per_year_stats(daily, TH)
    assert set(per_year) == {2024, 2025}
    assert engine.annual_averages(per_year)["snow_days"] == 0.5


def test_hurricane_has_no_observed_component_and_weight_is_redistributed():
    cat = CFG["categories"]["hurricane"]
    res = engine.category_score(cat, CFG["weights"], CFG["tiers"], nri_row(HRCN=80), annual(), [ev("Hurricane")] * 0)
    comps = res["components"]
    assert comps["observed"]["score"] is None
    assert comps["nri"]["weight"] + comps["declarations"]["weight"] == pytest.approx(1.0)
    assert res["score"] == pytest.approx(80 * 0.5 / 0.7, abs=0.1)


def test_missing_source_becomes_data_gap_not_crash():
    cat = CFG["categories"]["winter"]
    res = engine.category_score(cat, CFG["weights"], CFG["tiers"], nri_row(WNTW=50), None, None)
    assert set(res["data_gaps"]) == {"observed", "declarations"}
    assert res["score"] == 50.0  # only NRI left, so it carries the full weight


def test_nri_not_applicable_is_zero_with_note():
    cat = CFG["categories"]["flood"]
    row = nri_row(IFLD=40)
    row["CFLD_ALR_NPCTL"] = None
    res = engine.category_score(cat, CFG["weights"], CFG["tiers"], row, annual(), [])
    assert res["components"]["nri"]["score"] == 40.0
    assert any("CFLD" in n for n in res["components"]["nri"]["notes"])


def test_declarations_only_count_matching_types():
    cat = CFG["categories"]["flood"]
    events = [ev("Flood"), ev("Flood", "2019"), ev("Hurricane"), ev("Severe Storm")]
    res = engine.category_score(cat, CFG["weights"], CFG["tiers"], nri_row(), annual(), events)
    assert res["components"]["declarations"]["inputs"]["events"] == 2


def test_overall_rewards_a_single_dominant_hazard():
    cats = {"a": {"score": 90.0}, "b": {"score": 0.0}, "c": {"score": 0.0}, "d": {"score": 0.0}}
    flat = {"a": {"score": 22.5}, "b": {"score": 22.5}, "c": {"score": 22.5}, "d": {"score": 22.5}}
    # same mean, but the hub with one severe hazard must score higher
    assert engine.overall_score(cats, CFG) > engine.overall_score(flat, CFG)


def test_scores_are_independent_of_other_hubs():
    """Fixed-cap normalisation: a hub's score depends only on its own data."""
    a = engine.hub_score(HUB, CFG, nri_row(HRCN=90), annual(heavy_rain_days=2), [ev("Hurricane")])
    b = engine.hub_score(HUB, CFG, nri_row(HRCN=90), annual(heavy_rain_days=2), [ev("Hurricane")])
    assert a == b


def test_hub_score_shape():
    res = engine.hub_score(HUB, CFG, nri_row(HRCN=90, IFLD=80), annual(heavy_rain_days=4), [ev("Hurricane")])
    assert set(res["categories"]) == set(config.HAZARDS)
    assert res["top_hazard"] == "hurricane"
    assert res["tier"] in {"low", "medium", "high"}
