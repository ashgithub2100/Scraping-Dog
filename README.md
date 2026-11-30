# CivicPulse AI

**Live, evidence-backed civic incident intelligence for cities across India.** Pick a state and city at the top of any board (71 cities across all 36 states and union territories, `backend/app/config/cities.yaml`; Jaipur also has a hand-built area list, other cities place areas with Google Maps).** CivicPulse watches the web for
**power cuts, water supply disruptions and road closures**. It verifies each one against independent
sources and tells residents what is affected and what to do. Every claim on screen links back to the
source sentence it came from.

All data comes from the live web through **Scrapingdog**. Gemini reads the pages. Scores are
computed in code, not by the AI.

## What you can do with it

| Board | What it shows |
|---|---|
| **Resident bulletin** | Open and closed reports as cards (Open / Closed / All, searchable). For each report: what's affected in your area, the sources and their exact quotes, and guidance a source states |
| **Jaipur Area Board** | Every affected area of a report on a satellite map, each with its own status (affected or restored). Areas placed by Google Maps are marked approximate |
| **Evidence Desk** | Every source, both score breakdowns, the agent trail and freshness |
| **Incident evolution** (in every report) | How a report developed from first detection to closure: stages, dated steps, and which areas were added or restored at each step |
| **Civic heatmap** | Where verified reports concentrate across Jaipur (24 h / 7 days / 30 days, optionally with unconfirmed reports), and a "needs attention" ranking of areas |
| **Ask CivicPulse** | "Is there any electricity disruption near my area?" (English or Hindi). The answer comes only from stored, checked reports, with links. Latest Google News coverage from Scrapingdog is shown separately and labeled unverified |
| **Early warning** | Report surges in an area, recurring disruptions, and citywide surges, each labeled a risk signal, not a prediction |

---

## How it works

```
                collector (every 4 h)  or  POST /api/scans (admin)
                              │
                              ▼
 ┌──────────────── Orchestrator (one scan at a time, credit + LLM budgets) ───────────────┐
 │                                                                                         │
 │  1. Discovery     Scrapingdog: Google Search · Google News · X posts · Web Scraping    │
 │                   → rank (Jaipur first, no social pages) → Gemini extracts incidents    │
 │                   → place areas (locality list, then Google Maps for unknown names)     │
 │  2. Grouping      one shared matcher merges reports of the same incident               │
 │  3. Verification  cross-check searches → Gemini judges each source's stance            │
 │                   → verification score V computed in code                              │
 │  4. Recommendation  severity score P, cited instructions, fixed precautions            │
 │  5. Housekeeping  lifecycle, restorations per area, expiry, early-warning signals      │
 └─────────────────────────────────────────────────────────────────────────────────────────┘
                              │  SQLite (live)                ▲ agent events (SSE)
                              ▼                               │
                     FastAPI  /api/*   ──────────────►  frontend (/bulletin/)
```

- **Verification score:** `V = 0.35·S + 0.25·C + 0.20·T + 0.20·L`, built from source strength,
  independent corroboration, time relevance and location agreement.
- **Severity score:** `P = 0.30·I + 0.25·D + 0.20·E + 0.15·G + 0.10·R`, built from impact, duration,
  essential service, geographic spread and recurrence.
- **Weights:** every weight and threshold lives in `backend/app/config/scoring.yaml`, and source
  credibility in `sources.yaml`.
- **Independence:** one origin counts once. Copies of an article and outlets repeating the same
  official notice are not treated as independent confirmation.
- **Honest time handling:**
  - Pages are dated from their own metadata, because Google often labels years-old articles as
    "hours ago".
  - A forecast ("restored by noon") is never stored as an end time.
  - Old pages expire instead of showing as live.

## Scrapingdog APIs used

All fetching goes through Scrapingdog. The only other external service is Gemini.

| API | Used for |
|---|---|
| Google Search `/google` | discovery and cross-check searches (Hindi and English), incl. `site:x.com` to find posts |
| Google Goto `/google_goto` | turns Google redirect links into real article URLs (0 credits) |
| Web Scraping `/scrape` | page text and the page's own publish date |
| Google News v2 `/google_news/v2` | recent articles with real dates and direct links, in scans and for Ask CivicPulse's "latest coverage" (`ASK_NEWS_PER_DAY`, default 40) |
| X Post `/x/post` | full text and time of X posts found by search |
| Google Maps `/google_maps` | places area names the locality list doesn't know. A result is kept only inside Jaipur and when it is that area; each name is cached, so it costs credits once. These places are marked approximate |

Gemini uses `gemini-3.8-flash`, falling back to `gemini-3.5-flash-lite` and then
`gemini-3.1-flash-lite` when a model is busy or retired.

## Run it (Windows, PowerShell)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # set SCRAPINGDOG_API_KEY and GEMINI_API_KEY
```

Run two processes:

```powershell
# 1. API + frontend
.venv\Scripts\python -m uvicorn app.main:app --port 8000

# 2. collector: one live scan every SCHEDULER_INTERVAL_MINUTES (default 240)
.venv\Scripts\python -m app.collector
```

| URL | What |
|---|---|
| http://localhost:8000/ | Resident Bulletin, Area Board, Evidence Desk |
| http://localhost:8000/debug | backend diagnostics |
| http://localhost:8000/docs | interactive API docs |

### Collector options

- By default it scans **every city** each cycle (stalest first), with **one parallel worker per Scrapingdog key** (`SCRAPINGDOG_API_KEY`, `_2`, `_3`, `_4`; each key has its own credits and a 5-request concurrency limit). `--cities jaipur,delhi` limits the cities; `--parallel 2` limits the workers.
- `DAILY_CREDIT_CAP` (default 6500 in `.env`) caps credits per day across all cities and keys; when it is reached, workers stop until the next cycle. A full pass over all cities costs about 10–15k credits, so with 4 keys (200k a month) every city is refreshed about every two days.
- `--once` runs one cycle and exits. Use it with Windows Task Scheduler or cron.
- `--interval 360` changes the pace. Intervals under 30 minutes are refused.
- `--categories electricity_outage,water_disruption` scans a subset of categories.
- Run **one** collector. It holds `backend/collector.lock`, and a second copy exits. A crashed
  collector's lock is taken over automatically.
- Scans never overlap, including a manual one started through the API.

### Budget

- **Per scan:** at most 330 Scrapingdog credits (discovery 200, corroboration 100, revisit 30) and
  50 Gemini calls.
- **Per day:** at most 1,600 credits, about 48,000 a month for a 50,000-credit plan.
- **When the daily cap is hit:** scans stop spending until the next day.
- **In practice:** real scans have used 130–170 credits and take 10–15 minutes. Each search waits for
  Scrapingdog to release its result links.

## Configuration (`backend/.env`)

| Variable | Default | Meaning |
|---|---|---|
| `SCRAPINGDOG_API_KEY` | | required |
| `GEMINI_API_KEY` | | required |
| `GEMINI_MODEL` / `GEMINI_FALLBACK_MODELS` | `gemini-3.8-flash` / `gemini-3.5-flash-lite,gemini-3.1-flash-lite` | model chain |
| `SCRAPINGDOG_RECENCY_PARAM` / `_VALUE` | `tbs` / `qdr:m` | web search limited to the past month |
| `SCRAPINGDOG_NEWS_ENABLED` | `true` | Google News discovery |
| `SCRAPINGDOG_X_ENABLED` | `true` | read X posts |
| `MAPS_LOOKUPS_PER_SCAN` | `6` | Google Maps place lookups per scan (`0` = off) |
| `SCHEDULER_INTERVAL_MINUTES` | `240` | collector pace |
| `SCAN_DEADLINE_S` | `900` | a scan stops after this many seconds |
| `ADMIN_TOKEN` | | only for manual scans (`POST /api/scans`, header `X-Admin-Token`). Never put it in browser code |

Never commit `.env`. The databases, `collector.lock` and `backend/data/` (the cached Maps places)
are git-ignored too.

## API

The frontend uses these endpoints. The full contract with examples is in
[`docs/API.md`](docs/API.md).

| Endpoint | Returns |
|---|---|
| `GET /api/meta` | real `now`, `last_updated_at`, `latest_scan`, scan interval |
| `GET /api/incidents?when=now\|tomorrow\|all` | incidents for the map and lists |
| `GET /api/incidents/{id}` | full Evidence Chain: sources, quotes, score breakdowns, history, agent trail |
| `GET /api/scans/{id}/stream` | live agent feed over SSE (also for scans the collector runs) |
| `GET /api/localities` | Jaipur areas, with `source: "google_maps"` when placed by a Maps lookup |
| `GET /api/heatmap`, `/api/risk-signals`, `/api/unconfirmed` | map weights, early-warning signals, unplaced reports |
| `POST /api/ask` | answers questions using stored incidents only, with citations |

Frontend work: follow [`docs/GPT_LIVE_INSTRUCTIONS.md`](docs/GPT_LIVE_INSTRUCTIONS.md), then
[`docs/FRONTEND_BRIEF.md`](docs/FRONTEND_BRIEF.md) for the screen-to-field mapping.

## Repository layout

```
backend/
  app/
    agents/      discovery, verification, recommendation, orchestrator
    scoring/     verification, severity, matching, lifecycle, risk (pure functions)
    services/    scrapingdog, llm (Gemini), gazetteer, clock, budget, retry, validation, ask
    api/         routes + serializers
    config/      scoring.yaml, sources.yaml, queries.yaml
    data/        hand-built Jaipur locality list
    collector.py continuous live collector
    prompts.py   versioned prompts
  evals/         prompt eval set (13 pages, 8 stance cases)
  fixtures/      recorded scenarios: test-only (synthetic + 8 real Jaipur pages)
  tests/         95 tests
frontend/        Resident Bulletin, Area Board, Evidence Desk (served at /bulletin/)
docs/            API contract, frontend brief, GPT instructions, design doc
```

## Tests and evals

```powershell
cd backend
.venv\Scripts\python -m pytest -q          # 95 tests, no network, no credits
.venv\Scripts\python -m evals.run          # prompt accuracy on labeled pages (needs GEMINI_API_KEY)
```

The tests replay **recorded scenarios** through the real pipeline, so every scoring and lifecycle
rule is checked without spending credits. Recorded scenarios are test fixtures only; the product
serves live data. Two scenarios exist:
- a synthetic one with fictional `.example` outlets
- one built from 8 real Jaipur pages fetched with Scrapingdog

After editing a prompt, run the eval, then `python -m app.demo.build <scenario>` to refresh the
recordings.

## Security notes

- **API key:** Scrapingdog request URLs carry the API key, so HTTP request logging is silenced in
  both processes. Raw API payloads, which can embed the key, are never stored: only parsed fields are
  kept.
- **Untrusted pages:** scraped text is treated as data. The AI is told never to follow instructions
  inside it, and its output is only parsed as JSON and validated.
- **No invented instructions:** AI-written instructions must cite a source. A guard drops any phone
  number, time or URL that isn't in that source.
