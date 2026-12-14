# Weather Risk Intelligence Agent: overview

- **Live demo:** https://weather-risk-agent-vhoc.onrender.com (free tier: the first request after idle takes ~1 min)
- **Code:** https://github.com/amitshtark/weather-risk-agent

## What it does
A chat agent for logistics analysts that answers questions about weather-disruption risk at 13 US distribution
hubs: rankings ("Which Midwest hubs are most exposed to winter disruption?"), comparisons ("Miami vs Houston on
hurricane and flood"), statistics ("% of days with snow in Denver last year"), explanations ("Why is Dallas
high-risk?"), disaster history and active alerts. It keeps context for follow-up questions, explains its
reasoning, states assumptions and confidence, and declines what is out of scope. Voice input is supported.

## How it works
`Chat UI → FastAPI (/chat) → agent loop ↔ Gemini → 7 typed tools → deterministic scoring engine → public data → SQLite cache`

- **The LLM never computes numbers.** Gemini only chooses tools and explains results. Every score comes from pure,
  unit-tested functions, so the same inputs always give the same answer.
- **Scoring (per hazard: winter, hurricane, flood, severe storm, 0–100):** 50% FEMA National Risk Index (modelled
  long-term loss), 30% observed weather from Open-Meteo ERA5 (last 5 complete years), 20% OpenFEMA disaster
  declarations (20 years). Overall = 0.5 × worst hazard + 0.5 × mean; tiers low / medium / high. All weights, caps and
  thresholds live in `config/scoring.yaml`.
- **JSON contract between LLM and code:** tool arguments are pydantic models exposed as JSON Schema; the final answer
  is a schema-constrained `AgentAnswer` (answer, key points, assumptions, confidence, hubs referenced, follow-ups).
  The code validates it and checks that every hub mentioned was returned by a tool; on failure it re-asks once.
- **Resilience:** HTTP retry/backoff and throttling; stale-cache fallback when an upstream API fails; a chain of three
  Gemini models; and a deterministic no-LLM mode, so the user always gets an answer.
- **Alerts (bonus):** a scheduled or on-demand job recomputes scores, compares them with the stored baseline and POSTs a
  webhook when a hub moves ≥ 2 points or changes tier (`POST /alerts/run`, `GET /alerts`).

## Quality
- **Evals:** 25 tagged cases (core, follow-up, out-of-scope, hallucination, prompt injection, partial requests,
  non-English…) with deterministic checks, including one that verifies every number in the answer is traceable to tool
  output. Latest run: 25/25 cases after fixing one over-strict check; no-LLM baseline 11/25. Run with `python -m evals.run`.
- **Tests:** 69 offline unit tests (scoring engine, agent loop with a fake LLM, data layer, alerts, eval checks).

## Assumptions and scope
Scores are relative exposure, not probabilities or dollar losses. County-level data represents each hub. ERA5 smooths
local extremes and does not resolve hurricanes (hurricane uses NRI and declarations only). "Last year" = previous
calendar year. Out of scope: forecasts, costs/ROI, cities that are not hubs, non-weather hazards.

## Repository and docs
`README.md` (run, test, deploy), `docs/ARCHITECTURE.md` (components, storage), `docs/DECISIONS.md` (design decisions
and trade-offs), `CLAUDE.md` (file map). Stack: Python 3.11, FastAPI, pydantic, httpx, SQLite, Gemini (google-genai),
vanilla-JS UI. The full AI coding session is attached separately (it contains personal data, so it is not in the public repo).
