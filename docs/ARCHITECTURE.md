# Architecture

## 1. System architecture

```
 Browser (web/index.html)                         Webhook receiver (optional)
   chat · voice input · reasoning panel                   ▲  POST hub_risk_changed
        │  POST /chat {message, session_id}                │
        ▼                                                  │
 ┌──────────────────────────── FastAPI (app/main.py) ─────────────────────────────┐
 │ /chat  /hubs  /scores  /scores/{id}  /alerts  /alerts/run  /health             │
 │        │                                                     │                 │
 │        ▼                                                     ▼                 │
 │  Agent turn (app/agent/loop.py)                   Alert job (app/alerts/job.py)│
 │   1. tool loop  ──function calls (JSON schema)──▶ Tools (app/agent/tools.py)   │
 │   2. final answer ──structured output (AgentAnswer schema)                     │
 │   3. validate: schema + hubs must be backed by tool results                    │
 │   fallback: model A → model B → deterministic mode (app/agent/fallback.py)     │
 │        │                                                     │                 │
 │        ▼                                                     ▼                 │
 │  Scoring service (app/scoring/service.py) ──▶ Scoring engine (pure functions) │
 │        │                                                                       │
 │        ▼                                                                       │
 │  Data layer (app/data/*)  ── retry/backoff, per-host throttling ──┐            │
 └────────┼───────────────────────────────────────────────────────────┼───────────┘
          ▼                                                           ▼
   SQLite (data/app.db)                        Open-Meteo · OpenFEMA · NWS (live)
   cache · score history · chat · alerts       FEMA NRI (committed snapshot)
          ▲
   Gemini API (google-genai, v1beta): 3.5-flash-lite → flash-lite-latest → 3.1-flash-lite
```

### Components and how they talk

| Component | Responsibility | Talks to |
|---|---|---|
| **Chat UI** (`web/index.html`) | Single static page: chat, sample questions, voice input (Web Speech API), a side panel with reasoning, assumptions, confidence and every tool call with its raw result. | `POST /chat` only. |
| **API** (`app/main.py`) | FastAPI. `/chat` is the agent; `/scores*` expose the deterministic engine directly; `/alerts/run` is the webhook-triggerable alert check. | Agent, scoring service, alert job. |
| **Agent loop** (`app/agent/loop.py`) | One turn = (1) Gemini function-calling loop where the model picks tools and arguments, (2) a separate structured-output call that must match `AgentAnswer`, (3) validation: the JSON must parse into the pydantic model, and every hub in `hubs_referenced` must appear in tool results. One re-ask on failure. | Gemini, tools, SQLite (chat history). |
| **Tools** (`app/agent/tools.py`) | 7 tools, each with a pydantic argument model whose JSON schema is sent to Gemini (`hub_id` is an enum, so the model cannot invent hubs). Implementations are deterministic. Errors return to the model as data instead of crashing the turn. | Scoring service, data layer. |
| **Scoring engine** (`app/scoring/engine.py`) | Pure functions. Per hazard: 0.5·NRI + 0.3·observed + 0.2·declarations, weights redistributed when a component is missing. Overall = 0.5·max + 0.5·mean. Fixed caps from `config/scoring.yaml`. Full breakdown in every result. | Nothing (no I/O). Unit-tested. |
| **Scoring service** (`app/scoring/service.py`) | Fetches inputs per hub (parallel), runs the engine, memoises for 15 min. Upstream failures become `data_gaps` instead of errors. | Data layer. |
| **Data layer** (`app/data/`) | One module per source; shared HTTP retry/backoff; Open-Meteo throttling; SQLite response cache that serves stale data if a refresh fails. | Open-Meteo, OpenFEMA, NWS, NRI snapshot. |
| **LLM client** (`app/agent/llm.py`) | google-genai client with SDK-level HTTP retry (`HttpRetryOptions`: 3 attempts, max 10 s, on 408/429/5xx). | Gemini API. |
| **Deterministic mode** (`app/agent/fallback.py`) | If no model works (or no key is set), keyword routing calls the same tools and returns the numbers without narrative. `degraded=true` in the response. | Tools. |
| **Alert job** (`app/alerts/job.py`) | Recomputes scores and compares with the last snapshot in `score_history`. Alerts if Δoverall ≥ 2 or the tier changes, POSTing JSON to `ALERT_WEBHOOK_URL`. Triggered by interval, `POST /alerts/run`, or CLI. | Scoring service, SQLite, webhook. |
| **Evals** (`evals/`) | 25 tagged cases (core, follow-ups, out-of-scope, hallucination traps, prompt injection, edge cases). Deterministic checks: tool selection/args, hubs, scope flag, and a numbers-grounding check (every number must trace to tool results, the question or the documented method). Filter with `--tags`. | Agent in-process or via HTTP. |

### The three JSON contracts

1. **LLM → code, tool calls:** function declarations generated from pydantic models (`tools.py`): enums for hubs, hazards and regions, plus numeric bounds.
2. **LLM → code, final answer:** `AgentAnswer` (`schemas.py`): `answer, hubs_referenced[], key_points[], assumptions[], confidence, confidence_reason, out_of_scope, follow_up_suggestions[]`. Sent as `response_json_schema`, then validated again with pydantic.
3. **API → UI:** `ChatResponse` = `AgentAnswer` + `tool_trace` (built by code, not the LLM) + `model_used` + `degraded` + `warnings`.

### Why the LLM can't fake numbers
- Scores and statistics are computed only in Python. The prompt forbids estimating them.
- The tool trace the user sees is recorded by the code.
- Answers citing hubs without tool data are re-asked, then stripped, with a warning.
- The evals check that the numbers in the answer equal the numbers in tool results.

## 2. Repository structure

```
config/          hubs.yaml (13 hubs) · scoring.yaml (weights, caps, thresholds) · llm.yaml (models, retry)
data/            nri_snapshot.json (committed FEMA NRI extract) · app.db (SQLite, gitignored)
app/
  main.py        FastAPI app
  config.py      config + env loading
  schemas.py     pydantic contracts (AgentAnswer, ChatRequest/Response, ToolCall)
  agent/         loop.py · tools.py · llm.py · prompts.py · fallback.py
  data/          open_meteo.py · openfema.py · nri.py · nws.py · cache.py · http.py
  scoring/       engine.py (pure) · service.py (orchestration)
  alerts/        job.py
web/index.html   chat UI
scripts/         load_nri.py (manual NRI refresh)
evals/           cases.yaml · run.py · reports/
tests/           engine + alert unit tests (offline)
docs/            ARCHITECTURE.md · DECISIONS.md · session/ (AI-agent session log)
```

The scoring and data layers know nothing about the LLM, so they can be tested and served (`/scores`) on their own.

## 3. Data storage choice: SQLite

| Need | Why SQLite fits |
|---|---|
| Cache upstream responses (13 hubs × a few sources) | Tiny volume. Survives restarts, so a demo doesn't depend on upstream APIs being up. |
| Score history for change alerts | Append-only table, one indexed query per hub. |
| Conversation memory | `chat_messages` by session. |
| Alert log | `alert_events` with delivery status. |
| Run anywhere | Standard library, single file, zero setup. Good for an interview demo. |

The FEMA NRI extract is a committed JSON file, not a database row. It's reference data with a version (Dec 2025) that changes every 1–3 years, so it belongs in version control and is refreshed with `python -m scripts.load_nri`.

**What would change at scale:** Postgres (with PostGIS if hubs become polygons) for multi-instance deployments, Redis for the HTTP cache, and a real scheduler/queue for alerts. The data-layer functions are the only code that touches storage.
