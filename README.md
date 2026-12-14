# Weather Risk Intelligence Agent

An AI agent that helps logistics analysts decide which US distribution hubs are most exposed to weather
disruption. It answers questions like *"Which Midwest hubs are most exposed to winter disruption?"* or
*"Why is Dallas high-risk?"*. Every number comes from a **deterministic scoring engine** fed by public
data. The LLM (Gemini) only picks tools and explains the results.

- **Live demo:** https://weather-risk-agent-vhoc.onrender.com (free tier: first request after idle takes ~1 min)
- One-page overview: [docs/OVERVIEW.md](docs/OVERVIEW.md)
- Architecture, repo structure, storage: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Every design decision and why: [docs/DECISIONS.md](docs/DECISIONS.md)

## Run it

Requires Python 3.11+.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then set GEMINI_API_KEY (free key from Google AI Studio)
uvicorn app.main:app --port 8000
```

Open http://localhost:8000. The first answer can take up to about a minute while 5 years of weather
history is fetched for 13 hubs (it is cached in `data/app.db` afterwards). Without a key the app still
runs in **deterministic mode**: scores and rankings work, but there's no narrative and no follow-up
understanding.

API docs: http://localhost:8000/docs. Main endpoint:

```bash
curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"message":"Compare Miami and Houston in terms of hurricane and flood exposure."}'
```

## Tests and evaluation

```bash
pytest -q                                  # offline unit tests: scoring engine + alerts
python -m evals.run                        # 25 eval cases against the live agent (needs key, ~12 min)
python -m evals.run --url http://localhost:8000   # same, via the running API
python -m evals.run --tags smoke           # subset by tag (any-of); --all-tags / --exclude-tags / --list-tags
python -m evals.run --no-llm --sleep 0     # baseline: deterministic mode, no LLM
```

Evals (tagged: core, scope, followup, out_of_scope, hallucination, edge, smoke, …) check tool choice and
arguments, hub grounding, that **every number** in the answer is traceable to tool results (hallucination
check), follow-ups, out-of-scope refusals, partial/false-premise requests, prompt injection and non-English input. Reports are written to `evals/reports/`.

Latest results (2026-12-13), 25 cases / 75 checks:

| Mode | Cases | Checks |
|---|---|---|
| Gemini (`gemini-3.5-flash-lite`) | 24/25 → 25/25 after widening one over-strict check* | 74/75 |
| No LLM (deterministic baseline) | 11/25 | 56/75 |

\*`future_year_stats`: the agent answered correctly ("2031 is outside the available weather archive") but used
wording the check didn't list. The numbers-grounding (hallucination) check passed in every case.
The baseline fails on what only the LLM adds: follow-ups, scope and partial-request handling, specialised tools.

## Alerts (bonus)

```bash
python -m app.alerts.job --webhook https://your-webhook-url   # or POST /alerts/run
```

The first run stores a baseline. Later runs POST `hub_risk_changed` when a hub's overall score moves
by 2 or more points or its tier changes. Set `ALERT_INTERVAL_MINUTES` to run it in the background.

## How risk is scored

Per hazard (winter, hurricane, flood, severe storm), 0–100:

| Component | Weight | Source |
|---|---|---|
| Modelled long-term loss | 0.5 | FEMA National Risk Index: expected annual loss **rate**, national percentile (county) |
| Observed recent weather | 0.3 | Open-Meteo ERA5 reanalysis, last 5 complete years: event-day counts vs fixed caps |
| Realised disruption | 0.2 | OpenFEMA disaster declarations in the county, last 20 years (deduplicated) |

Overall = 0.5 × worst hazard + 0.5 × mean. Tiers: low < 35 ≤ medium ≤ 60 < high. All weights, caps and
thresholds live in [config/scoring.yaml](config/scoring.yaml).

## Assumptions, uncertainty and scope

- **13 hubs**, placed at city centres. County-level data (NRI, declarations) is assumed to represent the facility.
- **Relative, not absolute, risk.** Scores rank exposure. They are not probabilities or dollar losses.
- **Caps and weights are judgement calls** calibrated on these hubs' data (see DECISIONS D5). Fixed caps keep a hub's score independent of the other hubs, which is what makes change alerts meaningful.
- **Reanalysis limits:** ERA5 grid cells (~25 km) smooth local extremes. Hurricanes are not resolved, so hurricane uses NRI and declarations only.
- **Declarations** reflect federal thresholds and politics, not only physical severity.
- **NRI** is a model (Dec 2025 release) and FEMA's own disclaimer says it is for planning purposes.
- **"Last year"** = previous calendar year. Snow-day statistics are reported at 3 thresholds (>0, ≥0.1 cm, ≥1 cm).
- **Out of scope:** forecasting, cost/ROI of upgrades, hubs not in the list, non-weather hazards (earthquake, wildfire), supply-chain effects.
- **LLM:** Gemini free tier (about 15 requests/minute). Prompts may be used by Google to improve products; only public data is sent.

## Data sources and attribution

FEMA National Risk Index & OpenFEMA · NOAA National Weather Service (api.weather.gov) ·
Weather data by [Open-Meteo.com](https://open-meteo.com) (CC BY 4.0).

## Deploy

**Render (free):** push the repo to GitHub, then in Render choose *New → Blueprint* and select the repo.
`render.yaml` defines the service; Render asks for `GEMINI_API_KEY` on the first deploy (it is never in git).
Free instances sleep after ~15 min idle: the first request after that takes ~1 min while the server wakes and
re-warms the data cache (the SQLite cache lives on the instance's temporary disk).

**Any container host:** `docker build -t weather-risk-agent . && docker run -p 8000:8000 -e GEMINI_API_KEY=... weather-risk-agent`.
