"""Refresh the FEMA National Risk Index snapshot for our hub counties.

NRI releases are 1-3 years apart, so this is run by hand when FEMA publishes a
new version, not on a schedule. Usage:  python -m scripts.load_nri
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx

from app import config

SOURCE = (
    "https://services.arcgis.com/XG15cJAlne2vxtgt/ArcGIS/rest/services/"
    "National_Risk_Index_Counties/FeatureServer/0/query"
)
HAZARD_CODES = ["WNTW", "ISTM", "CWAV", "HRCN", "IFLD", "CFLD", "TRND", "SWND", "HAIL"]
SUFFIXES = ["ALR_NPCTL", "RISKS", "AFREQ"]  # loss-rate percentile (used), risk score + frequency (context)


def main() -> None:
    fips = [h["county_fips"] for h in config.hubs()]
    fields = ["STCOFIPS", "COUNTY", "STATEABBRV", "NRI_VER", "RISK_SCORE", "RISK_RATNG"]
    fields += [f"{h}_{s}" for h in HAZARD_CODES for s in SUFFIXES]
    params = {
        "where": "STCOFIPS IN (" + ",".join(f"'{f}'" for f in fips) + ")",
        "outFields": ",".join(fields),
        "returnGeometry": "false",
        "f": "json",
    }
    resp = httpx.get(SOURCE, params=params, timeout=60, headers={"User-Agent": config.USER_AGENT})
    resp.raise_for_status()
    payload = resp.json()
    if "error" in payload:
        raise SystemExit(f"ArcGIS error: {payload['error']}")
    counties = {f["attributes"]["STCOFIPS"]: f["attributes"] for f in payload["features"]}
    missing = sorted(set(fips) - set(counties))
    if missing:
        raise SystemExit(f"Counties missing from NRI response: {missing}")
    versions = {c["NRI_VER"] for c in counties.values()}
    snapshot = {
        "source": SOURCE,
        "dataset": "FEMA National Risk Index - Counties",
        "nri_version": ", ".join(sorted(versions)),
        "pulled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fields_note": "<HAZ>_ALR_NPCTL = expected annual loss rate, national percentile (0-100), used for scoring",
        "counties": counties,
    }
    config.NRI_SNAPSHOT_PATH.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    print(f"Wrote {len(counties)} counties, NRI version {snapshot['nri_version']} -> {config.NRI_SNAPSHOT_PATH}")


if __name__ == "__main__":
    main()
