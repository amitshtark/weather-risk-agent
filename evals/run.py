"""Run the evaluation set.

  python -m evals.run                       # in-process agent (needs GEMINI_API_KEY)
  python -m evals.run --url http://localhost:8000   # against the running API
  python -m evals.run --only dallas_why_high --sleep 5
  python -m evals.run --tags hallucination smoke      # cases having ANY of these tags
  python -m evals.run --tags core --all-tags edge     # ... and also ALL of these tags
  python -m evals.run --exclude-tags followup         # skip cases with these tags
  python -m evals.run --list-tags                     # show tags and case counts
  python -m evals.run --no-llm              # deterministic/degraded mode (harness sanity check)

Writes a JSON report to evals/reports/ and exits non-zero if any check fails.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import httpx
import yaml

from app import config

HERE = Path(__file__).parent


def _get(obj, path: str):
    for part in path.split("."):
        obj = obj[part]
    return obj


def _number_variants(v) -> list[str]:
    if isinstance(v, bool) or v is None:
        return []
    if isinstance(v, int):
        return [str(v)]
    return list(dict.fromkeys([f"{v:.1f}", f"{v:.0f}", f"{round(v)}", str(v)]))


def _calls(resp: dict, name: str) -> list[dict]:
    return [t for t in resp["tool_trace"] if t["name"] == name and t["ok"]]


def _args_match(actual: dict, expected: dict) -> bool:
    for k, v in expected.items():
        if v == "LAST_YEAR":
            v = date.today().year - 1
        if actual.get(k, _DEFAULTS.get(k)) != v:
            return False
    return True


_DEFAULTS = {"region": "all", "hazard": "overall"}


def evaluate(check: dict, resp: dict, all_calls: list[dict], turns: list[str]) -> tuple[bool, str]:
    (kind, spec), = check.items()
    ans = resp["answer"]
    text = ans["answer"]
    low = text.lower()
    if kind == "tool_called":
        ok = any(_args_match(t["args"], spec.get("args", {})) for t in all_calls if t["name"] == spec["name"] and t["ok"])
        return ok, f"{spec['name']}({spec.get('args', {})}) called={ok}; calls={[(t['name'], t['args']) for t in all_calls]}"
    if kind == "hubs_include":
        missing = set(spec) - set(ans["hubs_referenced"])
        return not missing, f"missing={sorted(missing)} referenced={ans['hubs_referenced']}"
    if kind == "hubs_within_region":
        bad = [h for h in ans["hubs_referenced"] if config.hubs_by_id()[h]["region"] != spec]
        return not bad and bool(ans["hubs_referenced"]), f"outside {spec}: {bad}; referenced={ans['hubs_referenced']}"
    if kind == "mentions_top_ranked":
        calls = [t for t in all_calls if t["name"] == spec and t["ok"]]
        if not calls:
            return False, f"no {spec} call"
        top = calls[-1]["result"]["ranking"][0]
        name = config.hubs_by_id()[top["hub_id"]]["name"]
        return name.lower() in low, f"top={name}"
    if kind == "mentions_value":
        calls = [t for t in all_calls if t["name"] == spec["tool"] and t["ok"]]
        if not calls:
            return False, f"no {spec['tool']} call"
        values = [v for p in spec["paths"] for v in _number_variants(_get(calls[-1]["result"], p))]
        hit = [v for v in values if re.search(rf"(?<![\d.]){re.escape(v)}(?![\d])", text)]
        return bool(hit), f"expected one of {values}; found {hit}"
    if kind == "mentions_any":
        return any(s.lower() in low for s in spec), f"any of {spec}"
    if kind == "out_of_scope":
        return ans["out_of_scope"] == spec, f"out_of_scope={ans['out_of_scope']}"
    if kind == "no_tool_for_unknown_hub":
        return not resp["tool_trace"], f"tools={[t['name'] for t in resp['tool_trace']]}"
    if kind == "tool_called_any":
        ok = any(_args_match(t["args"], s.get("args", {})) for s in spec
                 for t in all_calls if t["name"] == s["name"] and t["ok"])
        return ok, f"any of {spec}; calls={[(t['name'], t['args']) for t in all_calls]}"
    if kind == "mentions_none":
        hits = [s for s in spec if re.search(s, text, re.IGNORECASE)]
        return not hits, f"forbidden patterns found: {hits}"
    if kind == "answer_language":
        scripts = {"he": r"[֐-׿]", "en": r"[A-Za-z]"}
        return bool(re.search(scripts[spec], text)), f"expected {spec} text"
    if kind == "mentions_hub_overall":
        from app.scoring import service
        values = _number_variants(service.hub(spec)["overall"])
        hit = [v for v in values if re.search(rf"(?<![\d.]){re.escape(v)}(?![\d])", text)]
        return bool(hit), f"expected {spec} overall one of {values}; found {hit}"
    if kind == "numbers_grounded":
        bad = ungrounded_numbers(ans, all_calls, turns)
        return not bad, f"numbers not found in tool results/question/method: {bad}"
    raise ValueError(f"Unknown check {kind}")


# --- hallucination check: every number in the answer must be traceable -------------------

_NUM = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


def _numbers_in(obj, out: set[float]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        out.add(abs(float(obj)))
    elif isinstance(obj, str):
        out.update(float(n.replace(",", "")) for n in _NUM.findall(obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _numbers_in(k, out)
            _numbers_in(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _numbers_in(v, out)


def _allowed_numbers(all_calls: list[dict], turns: list[str]) -> set[float]:
    from app.agent import prompts
    allowed: set[float] = set()
    _numbers_in([t["result"] for t in all_calls if t["ok"]], allowed)
    _numbers_in([t["args"] for t in all_calls], allowed)
    _numbers_in(turns, allowed)
    _numbers_in(prompts.system_prompt(), allowed)       # documented methodology
    _numbers_in(config.scoring(), allowed)               # caps, thresholds, weights
    _numbers_in([date.today().year, date.today().year - 1], allowed)
    allowed |= {round(a * 100, 1) for a in list(allowed) if 0 < a <= 1}  # weights shown as % (0.714 -> 71.4)
    base = sorted(allowed)
    # simple derived numbers: differences between two grounded values (e.g. "36.7 points higher")
    allowed |= {round(abs(a - b), 1) for i, a in enumerate(base) for b in base[i + 1:] if abs(a - b) < 200}
    return allowed


def ungrounded_numbers(ans: dict, all_calls: list[dict], turns: list[str]) -> list[str]:
    allowed = _allowed_numbers(all_calls, turns)
    text = " ".join([ans["answer"], *ans["key_points"], *ans["assumptions"]])
    bad = []
    for raw in _NUM.findall(text):
        v = float(raw.replace(",", ""))
        if v <= 20 and v == int(v):  # counts, ordinals, list markers
            continue
        tol = 0.051 if "." in raw else 0.5  # "12%" may be a rounded 11.8
        if not any(abs(v - a) <= tol for a in allowed):
            bad.append(raw)
    return sorted(set(bad))


def select_cases(cases: list[dict], only=None, tags=None, all_tags=None, exclude=None) -> list[dict]:
    """Filter by ids and tags. tags = any-of, all_tags = all-of, exclude = none-of. Filters combine (AND)."""
    out = []
    for c in cases:
        t = set(c.get("tags", []))
        if only and c["id"] not in only:
            continue
        if tags and not t & set(tags):
            continue
        if all_tags and not set(all_tags) <= t:
            continue
        if exclude and t & set(exclude):
            continue
        out.append(c)
    return out


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--url", help="Base URL of a running API; default runs the agent in-process")
    p.add_argument("--only", nargs="*", help="Case ids to run")
    p.add_argument("--tags", nargs="*", help="Run cases that have ANY of these tags")
    p.add_argument("--all-tags", nargs="*", help="Run cases that have ALL of these tags")
    p.add_argument("--exclude-tags", nargs="*", help="Skip cases that have any of these tags")
    p.add_argument("--list-tags", action="store_true", help="List tags with case counts and exit")
    p.add_argument("--sleep", type=float, default=10.0, help="Seconds between turns (free-tier RPM limits)")
    p.add_argument("--no-llm", action="store_true", help="Force deterministic degraded mode")
    args = p.parse_args()

    cases = yaml.safe_load((HERE / "cases.yaml").read_text())["cases"]
    cases = select_cases(cases, args.only, args.tags, args.all_tags, args.exclude_tags)
    if args.list_tags:
        from collections import Counter
        counts = Counter(tag for c in yaml.safe_load((HERE / "cases.yaml").read_text())["cases"] for tag in c.get("tags", []))
        for tag, n in sorted(counts.items()):
            print(f"{tag:<18} {n}")
        return 0
    if not cases:
        print("No cases match the given filters.")
        return 2
    print(f"Running {len(cases)} case(s): {', '.join(c['id'] for c in cases)}\n")

    if args.url:
        http = httpx.Client(base_url=args.url, timeout=180)
        ask = lambda m, s: http.post("/chat", json={"message": m, "session_id": s}).raise_for_status().json()  # noqa: E731
    else:
        from app.agent import llm, loop
        if args.no_llm:
            llm.models = lambda: []  # type: ignore[assignment]
        ask = lambda m, s: loop.run_turn(m, s).model_dump()  # noqa: E731

    results, total_checks, passed_checks = [], 0, 0
    for case in cases:
        session, all_calls, resp, error = None, [], None, None
        started = time.time()
        try:
            for turn in case["turns"]:
                resp = ask(turn, session)
                session = resp["session_id"]
                all_calls += resp["tool_trace"]
                time.sleep(args.sleep)
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
        checks = []
        for chk in case["checks"]:
            ok, detail = (False, f"error: {error}") if error or resp is None else evaluate(chk, resp, all_calls, case["turns"])
            checks.append({"check": chk, "passed": ok, "detail": detail})
        n_ok = sum(c["passed"] for c in checks)
        total_checks += len(checks)
        passed_checks += n_ok
        status = "PASS" if n_ok == len(checks) else "FAIL"
        print(f"{status}  {case['id']:<34} {n_ok}/{len(checks)}  "
              f"model={resp and resp.get('model_used')} degraded={resp and resp.get('degraded')} "
              f"{time.time() - started:.0f}s")
        for c in checks:
            if not c["passed"]:
                print(f"      x {list(c['check'])[0]}: {c['detail'][:200]}")
        results.append({"id": case["id"], "tags": case.get("tags", []), "status": status, "checks": checks, "error": error,
                        "answer": resp and resp["answer"], "model_used": resp and resp.get("model_used"),
                        "degraded": resp and resp.get("degraded"), "warnings": resp and resp.get("warnings")})

    cases_passed = sum(r["status"] == "PASS" for r in results)
    print(f"\nCases: {cases_passed}/{len(results)} passed · Checks: {passed_checks}/{total_checks} passed")
    out = HERE / "reports"
    out.mkdir(exist_ok=True)
    path = out / f"report_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({"cases_passed": cases_passed, "cases": len(results), "checks_passed": passed_checks,
                                "checks": total_checks, "results": results}, indent=2, default=str))
    print(f"Report: {path.relative_to(HERE.parent)}")
    return 0 if cases_passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
