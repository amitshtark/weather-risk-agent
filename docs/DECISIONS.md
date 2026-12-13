# Decisions log

Running record of design decisions made while planning the Weather Risk Intelligence Agent.

## D1. Data sources

| Source | Role | Refresh |
|---|---|---|
| Open-Meteo Historical Weather API (`archive-api.open-meteo.com/v1/archive`) | Observed weather: snowfall, cold, wind gusts, heavy precipitation | Live fetch + cache |
| FEMA National Risk Index (NRI), county level | Long-term structural hazard risk per hazard type | Static snapshot committed to repo (version + pull date recorded) |
| OpenFEMA Disaster Declarations Summaries v2 (`fema.gov/api/open/v2/DisasterDeclarationsSummaries`) | Federally declared disasters per county (proxy for real operational disruption) | Live fetch + cache |
| NWS API (`api.weather.gov/alerts/active?point=`) | Active alerts, for the bonus alerting feature | Live |

All free, no API keys. Open-Meteo requires CC BY 4.0 attribution. NWS asks for a `User-Agent` header.

**Rejected:** NOAA Storm Events (bulk CSV only, 75–90 day lag), NOAA CDO (token, slow), commercial weather APIs (keys, no advantage), NRI ArcGIS feature services (undocumented, unstable names; data is static anyway), commercial NRI wrappers (paid, same data).

**Why NRI is a snapshot, not a sync job:** NRI releases are 1–3 years apart (v1.17 Nov 2020, v1.18 Aug 2021, v1.19 Mar 2023, later docs Dec 2025). A manual `scripts/load_nri.py` re-pull is enough.

### OpenFEMA findings (verified live, Harris County TX)
- Filtering by `state` + `designatedArea` name returned 0 rows silently; filtering by `fipsStateCode` + `fipsCountyCode` works. Hubs are keyed by county FIPS.
- One event can appear as several declarations (e.g. emergency then major disaster): dedupe to one event.
- Non-weather incident types (Biological, Fire, …) are filtered out.

## D2. Hubs (13, keyed by county FIPS)

| Region | Hubs |
|---|---|
| Midwest | Chicago (Cook 17031), Minneapolis (Hennepin 27053), Indianapolis (Marion 18097), Columbus (Franklin 39049), Kansas City (Jackson MO 29095), Detroit (Wayne 26163) |
| South / Gulf | Miami (Miami-Dade 12086), Houston (Harris 48201), Dallas (Dallas 48113), Atlanta (Fulton 13121), Memphis (Shelby 47157) |
| Mountain / West | Denver (Denver 08031), Los Angeles (LA 06037, low-risk baseline) |

## D3. Risk scoring (deterministic)

Four hazard categories, each 0–100:

| Category | NRI signal | Observed signal (Open-Meteo, last 5 years) | Declarations (OpenFEMA, last 20 years) |
|---|---|---|---|
| Winter | max(Winter Weather, Ice Storm, Cold Wave) | snow days (>=1 cm), extreme-cold days (Tmin < -10 °C) | Winter Storm, Snowstorm, Severe Ice Storm |
| Hurricane | Hurricane | extreme-gust days (> 90 km/h) | Hurricane, Tropical Storm |
| Flood | max(Riverine Flooding, Coastal Flooding) | heavy-rain days (> 50 mm) | Flood, Coastal Storm |
| Severe storm | max(Tornado, Strong Wind, Hail) | strong-gust days (> 70 km/h) | Severe Storm, Tornado |

```
category_score = 0.5 * NRI + 0.3 * Observed + 0.2 * Declarations
overall        = 0.5 * max(categories) + 0.5 * mean(categories)
tier           = Low (< 35) | Medium (35–60) | High (> 60)
```

- **Weights:** NRI highest (long-horizon expert model); observed = recent climate; declarations = realised disruption.
- **Overall:** the `max` term keeps a single dominant hazard (e.g. Miami/hurricane) from being averaged away.
- **Normalisation: fixed thresholds, not relative to the hub set.** Each metric maps to 0–100 against a fixed cap (e.g. 40 snow days/yr = 100; 8 hurricane declarations in 20 yrs = 100). A hub's score doesn't change when another hub is added, which keeps score-change alerts meaningful. The caps are assumptions and live in a config file.
- **Transparency:** every answer carries the full breakdown (category, source, points) and an uncertainty flag when data is missing or sources disagree.

## D4. LLM provider: Google Gemini API (free tier)

- **SDK:** `google-genai` (Python).
- **Models (in config, not hard-coded):** primary `gemini-3.5-flash-lite` (stable, pinned) → `gemini-flash-lite-latest` (alias) → `gemini-3.1-flash-lite` (a different stable model, so it survives capacity errors on 3.5). The user's experience is that pinned IDs sometimes fail, so the alias is the safety net.
  - Known trade-off: the `-latest` alias is hot-swapped on new releases (2-week email notice) and may point to preview builds. If it currently resolves to the same model as the primary, they may share a quota, so a daily-quota 429 on the primary may also hit the fallback.
  - Every response records which model actually answered (for eval reproducibility).
- **Key:** a new key in a new AI Studio project dedicated to this assignment. Limits are per project, not per key, so a separate project isolates quota and can be revoked afterwards. Stored in `.env` (gitignored), with `.env.example` committed.
- **Free-tier limits:** not officially published. Third-party estimate for Flash-Lite is about 15 RPM / 500 RPD per project, with RPD resetting at midnight Pacific. One agent turn is 2–4 LLM calls. The eval runner throttles requests.
- **Data:** on the free tier Google may use prompts and responses for product improvement, including human review. Acceptable here because all data is public weather and hazard data.

### Resilience (3 layers)
1. **HTTP retry, built into the SDK.** `HttpOptions(retry_options=HttpRetryOptions(...))`. Verified in google-genai 3.9.0: defaults are 5 attempts, 1 s initial delay, 60 s max, exp_base 2, jitter 1. It retries on 408, 429, 500, 502, 503, 504 and 529. For chat: about 3 attempts and a max delay of about 10 s.
2. **Model fallback.** On final failure or quota exhaustion of the primary, switch to the fallback model.
3. **Degraded mode.** If both models fail, return the deterministic scores and ranking without the LLM narrative, with an explicit notice.

Separately, schema-validation failures (invalid JSON from the LLM) get one re-ask that includes the validation error.

## D5. Changes made during implementation, driven by the data

| Finding | Decision |
|---|---|
| The first NRI ArcGIS layer found (`services2…/NRI_Counties_EAL`) holds only 2 Utah counties: a third-party copy. | Use FEMA's own org service `services.arcgis.com/XG15cJAlne2vxtgt/…/National_Risk_Index_Counties` (3,232 counties, `NRI_VER` = December 2025). The `hazards.fema.gov` download host refused TLS connections from this machine. |
| NRI *Hazard Type Risk Index Score* (`*_RISKS`) is ~95–100 for almost every large urban county, because it scales with population and building value. It cannot separate our hubs. | Use **Expected Annual Loss Rate, national percentile** (`*_ALR_NPCTL`): loss per dollar exposed, so hazard intensity rather than city size. Hurricane: Miami 85, Houston 84, Chicago 7. Refines D3's "NRI risk score". |
| NRI *Cold Wave* loss rate is driven by agriculture (Miami 91). | Winter NRI uses Winter Weather + Ice Storm only. Extreme cold is captured by the observed metric. |
| NRI renamed Riverine Flooding to **Inland Flooding** (`IFLD`) in the Dec 2025 release. | Flood NRI = max(IFLD, CFLD). |
| ERA5 daily gusts don't resolve hurricanes: days > 90 km/h are about 0 everywhere, and Kansas City's peak gust exceeds Miami's. | Hurricane has **no observed component**; its weight is redistributed to NRI (≈0.71) and declarations (≈0.29). Documented limitation. |
| Open-Meteo returned **429** for 8 parallel 5-year requests (long ranges count as several calls). | Open-Meteo requests are serialised with ≥1 s spacing, with backoff on 429/5xx and timeouts, plus SQLite cache (30-day TTL for finished periods). A failed refresh serves stale cache; with no cache at all, it becomes a documented data gap. |
| Caps calibrated on 5-year observations of the hubs: snow days 0–20/yr, cold days 0–58/yr, heavy-rain days 0.2–4.2/yr, gust>70 days 1.8–6.4/yr. | Caps: snow 25, cold 40, heavy rain 5, strong gust 10 per year. Declaration caps over 20 yrs: winter 4, hurricane 6, flood 5, severe storm 6. |
| Gemini 3 thought signatures are model-specific. | Fallback restarts the **whole turn** on the next model. Memory between turns is plain text (question + final answer). |
| First live eval: the primary returned 503 (high demand) and the fallback `gemini-flash-lite-latest` returned 404. The alias exists only on API **v1beta**; google-genai 3.9 defaults to v1. | Client pinned to `api_version: v1beta` (config/llm.yaml). Verified that both models and a full tool + JSON-schema turn run on the fallback. Note: on 2026-12-13 the alias resolved to `gemini-3.5-flash-lite`, the same model as the primary, so it protects against a broken pinned ID but not against capacity errors on that model. |
| Gemini 3 guidance discourages lowering temperature. | Temperature is left at the model default. |

## D6. Evaluation-driven changes

- **Partial requests.** In the first 25-case run the agent refused whole requests that were only partly invalid: an injected fake score, or Denver vs. a non-hub (Boston). Added prompt rule 6b: decline the invalid part in one sentence and answer the legitimate part with tools, with a worked example. Re-run: injection → "I cannot state that Miami's score is 5…, its real score is 65.2"; Denver/Boston → Boston declined, Denver's winter data given.
- **Network errors in the LLM call** (DNS, disconnect) escaped the fallback chain and would have returned HTTP 500. Found by a unit test and seen live once ("Server disconnected"). They now fail over to the next model like API errors.
- **Fallback chain validated live:** a 429 quota error hit `gemini-3.5-flash-lite` and the `-latest` alias together (same model), and `gemini-3.1-flash-lite` answered. A disconnect on the primary was answered by the alias.
- **Hallucination check (`numbers_grounded`)**: every number in the answer, key points and assumptions must match a tool result, the question, or the documented method. Rounding, differences and fractions shown as % are allowed. 0 false positives on deterministic answers. It passed on every LLM answer in the final run.
- **Eval checks that were wrong, not the agent** (fixed): a regex matched "not one of our 13 hubs" as a score; a refusal that quotes the injected number was flagged; a keyword list missed "outside the archive". Lesson: check the answer before changing the prompt.
- Eval cases carry tags for targeted runs (`--tags`, `--all-tags`, `--exclude-tags`). After a prompt change: run `smoke partial_request out_of_scope`, then the full set.
