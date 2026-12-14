# Weather Risk Intelligence Agent: project map

Read this first. It says which files to open for a feature or a bug, so you don't have to explore.
Why decisions were made: `docs/DECISIONS.md`. How components talk: `docs/ARCHITECTURE.md`.

## Flow of one question
`web/index.html` → `POST /chat` (`app/main.py`) → `app/agent/loop.py`
→ Gemini picks tools (`app/agent/tools.py`) → `app/scoring/service.py` → `app/scoring/engine.py`
→ data from `app/data/*` (SQLite cache in `app/data/cache.py`)
→ Gemini writes `AgentAnswer` JSON (`app/schemas.py`) → validated in `loop.py` → UI.
If every model fails: `app/agent/fallback.py` (no LLM, keyword routing).

## Tree
```
config/                       ← tunables only. Change behaviour here before touching code
  hubs.yaml                   hub list: id, name, state, region, lat/lon, county_fips
  scoring.yaml                weights, caps, tier thresholds, hazard→NRI codes/declaration types, metric thresholds
  llm.yaml                    model order (fallback chain), api_version (v1beta!), retry, max_tool_rounds
app/
  main.py                     FastAPI routes: / /health /chat /hubs /scores /scores/{id} /alerts /alerts/run; startup warm-up + alert interval
  config.py                   loads config/*.yaml + .env; paths; REGIONS, HAZARDS constants
  schemas.py                  pydantic contracts: AgentAnswer (LLM final JSON), ChatRequest/Response, ToolCall; HubId/Hazard/Region enums
  agent/
    loop.py                   one turn: tool loop → structured answer → validation (schema + hub grounding) → model fallback → degraded
    tools.py                  the 7 LLM tools: args model (JSON schema) + implementation + TOOLS registry + execute()
    prompts.py                system prompt (rules, methodology text, "last year") + FINAL_INSTRUCTION
    llm.py                    google-genai client (api_version, HTTP retry), tool/answer GenerateContentConfig
    fallback.py               degraded mode: keyword router (hubs/hazard/region) → deterministic tools → AgentAnswer
  scoring/
    engine.py                 PURE functions: period_stats, per_year_stats, normalize, tier, category_score, overall_score, hub_score
    service.py                fetch inputs per hub → engine; observed_window(), declarations_since(); all_scores() memo 15 min; rank(), hub()
  data/
    http.py                   get_json(): retry/backoff on 408/429/5xx/timeouts; Open-Meteo throttle (1 req/s)
    cache.py                  SQLite (data/app.db): http_cache (stale-on-error), chat_messages, score_history, alert_events
    open_meteo.py             ERA5 daily history per hub/date range (TTL 30d finished periods, 1d recent)
    openfema.py               disaster declarations by county FIPS; weather_events() dedupe + non-weather filter
    nri.py                    reads data/nri_snapshot.json (FEMA NRI, *_ALR_NPCTL used for scoring)
    nws.py                    active NWS alerts at hub point (TTL 5 min)
  alerts/job.py               recompute scores, compare with score_history, POST webhook if Δ≥2 or tier change; CLI
web/index.html                chat UI (vanilla JS): answer, confidence badge, side panel (reasoning, assumptions, tool trace), voice input
scripts/load_nri.py           manual refresh of data/nri_snapshot.json from FEMA ArcGIS
data/nri_snapshot.json        committed NRI extract (13 counties, version Dec 2025); app.db is gitignored
evals/cases.yaml              25 eval cases, each with tags (core, smoke, hallucination, partial_request, …) + check types
evals/run.py                  runner: select_cases (tag filters), evaluate (checks), ungrounded_numbers (hallucination check)
tests/                        offline pytest: test_engine, test_agent_loop (fake Gemini), test_tools_and_data, test_alerts, test_eval_checks
render.yaml, Dockerfile        deployment: Render blueprint (GEMINI_API_KEY set in dashboard) / portable image
docs/                         OVERVIEW.md (1-page submission summary), ARCHITECTURE.md, DECISIONS.md (D1–D6), session/ (AI session log, kept local)
submission/                   gitignored: overview PDF, session zip, email text for the submission
```

## Where to change what
| Task | Files |
|---|---|
| Add/move a hub | `config/hubs.yaml` → `python -m scripts.load_nri` (NRI row for new county). Enums update automatically |
| Change weights, caps, tiers, thresholds | `config/scoring.yaml` only → `tests/test_engine.py` (tier boundaries) |
| New hazard category | `config/scoring.yaml` (categories) + `app/config.py` (HAZARDS) + `app/schemas.py` (Hazard literals) + `scripts/load_nri.py` (NRI codes) + `app/agent/fallback.py` (HAZARD_WORDS) + `app/agent/prompts.py` text |
| New observed metric | `app/scoring/engine.py` (period_stats) + `config/scoring.yaml` (metric_thresholds, category observed) + `get_weather_stats` in `tools.py` |
| New tool for the LLM | `app/agent/tools.py` (args model + function + TOOLS entry) + mention in `prompts.py` rule 2 + eval case + `fallback.py` if it should work without LLM |
| Change answer JSON shape | `app/schemas.py` (AgentAnswer) + `web/index.html` (showDetails) + `evals/run.py` if checks read it + `tests/test_agent_loop.py` answer_json |
| LLM behaviour/wording | `app/agent/prompts.py`; validation/retry logic in `app/agent/loop.py` |
| Model list, fallback, retries, API version | `config/llm.yaml`; client in `app/agent/llm.py`; fallback loop in `loop.py::run_turn` |
| New data source | new `app/data/<source>.py` using `http.get_json` + `cache.cached` → used from `service.py` or a tool |
| Upstream API errors / rate limits | `app/data/http.py` (retry, throttle), TTLs in each `app/data/*.py` |
| API endpoint | `app/main.py` |
| UI | `web/index.html` (single file, no build) |
| Alerts | `app/alerts/job.py` (THRESHOLD), env `ALERT_WEBHOOK_URL`, `ALERT_INTERVAL_MINUTES` |
| Eval case / check type / tag | `evals/cases.yaml` (case + tags) / `evals/run.py::evaluate` (check) + `tests/test_eval_checks.py` |

## Bug triage
- Wrong number or ranking → `engine.py` / `scoring.yaml` (never the LLM: it can't compute). Reproduce with `GET /scores/{hub_id}`.
- Missing or stale data → `app/data/<source>.py`, `cache.py` TTLs; `data_gaps` / `notes` in hub score.
- Agent picked the wrong tool or wording → `prompts.py`, tool descriptions in `tools.py`.
- Answer invalid, hubs stripped, or `degraded=true` → `loop.py`; `warnings` in the response say which layer failed.
- Gemini 404 on a model → check `api_version` in `config/llm.yaml` (aliases exist only on v1beta).

## Commands
```bash
source .venv/bin/activate                 # venv lives in project root (rebuild: python3 -m venv .venv && pip install -r requirements.txt)
uvicorn app.main:app --port 8000          # app at http://localhost:8000 (.claude/launch.json: "weather-risk-agent")
pytest -q                                 # offline, <1 s. Run after every change
python -m evals.run --only <id> --sleep 5 # one eval case vs Gemini (free tier: ~15 RPM, so keep --sleep)
python -m evals.run --tags smoke          # by tag (any-of); --all-tags, --exclude-tags, --list-tags
                                          # after a prompt change: --tags smoke partial_request out_of_scope, then full run
python -m evals.run --no-llm --sleep 0    # eval harness without LLM (fast sanity check)
python -m app.alerts.job                  # alert check (first run = baseline)
```

## Conventions
- Scores are deterministic and computed only in `scoring/`. The LLM only selects tools and explains.
- Tunables go in `config/`, not code. Record any new design decision in `docs/DECISIONS.md`.
- Tools never raise to the LLM: `tools.execute` returns `ToolCall(ok=False, error=...)`.
- `.env` holds `GEMINI_API_KEY`. Never print or commit it.
- Keep docs in sync: when files or responsibilities change, update this map.
