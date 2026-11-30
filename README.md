# CivicPulse AI (backend)

Multi-agent civic incident intelligence for Jaipur. It **discovers** water, electricity and road disruptions on the live web through Scrapingdog. It **verifies** them against independent sources, scoring the evidence in code. Then it **recommends** what affected people should do. Every decision is traceable through the Evidence Chain.

It runs on **live data only**. A collector process scans real sources on an interval through Scrapingdog and Gemini, and the API serves what it stored. The three boards (Resident Bulletin, Area Board, Evidence Desk) read that API. See [the API contract](docs/API.md) and, for the frontend, [GPT_LIVE_INSTRUCTIONS.md](docs/GPT_LIVE_INSTRUCTIONS.md).

## Run (Windows, PowerShell)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # then set SCRAPINGDOG_API_KEY and GEMINI_API_KEY
```

You need two processes: the API server, and the collector that keeps fetching data.

```powershell
# terminal 1: API + frontend
.venv\Scripts\python -m uvicorn app.main:app --port 8000
# terminal 2: live collector, one scan every SCHEDULER_INTERVAL_MINUTES (default 180)
.venv\Scripts\python -m app.collector
```

Open http://localhost:8000/ for the Resident Bulletin, http://localhost:8000/debug for diagnostics, and http://localhost:8000/docs for the API.

### The collector

- `python -m app.collector --once` runs one scan and exits. Use it with Windows Task Scheduler or cron instead of a long-running process.
- `--interval 240` changes the pace. Intervals under 30 minutes are refused.
- `--categories electricity_outage,water_disruption` scans a subset of categories.
- Run **one** collector. It holds `backend/collector.lock`, and a second copy exits; a crashed collector's lock is taken over automatically. Every scan also checks the database, so it never overlaps a scan started from the API.
- **Budget:** each scan is capped at about 250 Scrapingdog credits and the day at 1,500 (`backend/app/config/scoring.yaml`). Every 3 hours fits a 50,000-credit monthly plan. When the daily cap is hit, scans stop spending until the next day.
- **Fetching:** all of it goes through the Scrapingdog API (Google Search, Web Scraping, google_goto). The only other external call is Gemini, which tries `GEMINI_MODEL` and then `GEMINI_FALLBACK_MODELS` when a model is overloaded or retired.
- **Manual scan:** set `ADMIN_TOKEN` in `.env` and `POST /api/scans` with the header `X-Admin-Token`. Browsers never get this token.

## Pipeline

```
collector / POST /api/scans -> lock -> Orchestrator -> Discovery -> Verification -> Recommendation -> Risk signals
                    |          |              |  search > rank > scrape > AI extract > gazetteer > matcher
                    |          |              +-- Transport (live | record | replay) + Clock + credit budget
                    |          +-- agent_events -> SSE /api/scans/{id}/stream
                    +-- 409 + scan_id if a scan is running
```

- **Discovery** (`app/agents/discovery.py`): runs Hindi and English queries, ranks the results, scrapes the top pages (HTML via trafilatura, PDF via pdfplumber), has Gemini extract incidents, resolves localities with the hand-built list, and flags syndicated copies.
- **Verification** (`app/agents/verification.py`, `app/scoring/verification.py`): runs cross-check searches, then one batched AI stance call per claim. `V = 0.35S + 0.25C + 0.20T + 0.20L` is computed in code. A newer denial from a source weighted 0.85 or more blocks "verified".
- **Recommendation** (`app/agents/recommendation.py`, `app/scoring/severity.py`): `P = 0.30I + 0.25D + 0.20E + 0.15G + 0.10R`. Precautions come from a fixed library. AI-written instructions must cite evidence, and a guard drops any phone number, time or URL that isn't in the source.
- **Orchestrator** (`app/agents/orchestrator.py`): the only writer of incident state. It groups candidates with the shared matcher (`app/scoring/matching.py`), runs the state machine (`app/scoring/lifecycle.py`), revisits older incidents, sets the stale and expiry flags, and runs the risk detectors (`app/scoring/risk.py`).

All weights and thresholds live in `backend/app/config/scoring.yaml`, and source credibility in `sources.yaml`. Scraped text is treated as untrusted data. The AI is told never to follow instructions found inside it, and its output is only ever parsed as JSON.

## Recorded scenarios (tests only)

There is no demo mode in the product. Recorded scans still exist **only as test fixtures**: the tests replay them through the real pipeline, so every scoring and lifecycle rule is checked without spending credits.
- `fixtures/scenarios/jaipur-synthetic.yaml` uses fictional `.example` outlets and exercises every feature.
- `fixtures/scenarios/jaipur-real-20261012.yaml` holds 8 real Jaipur pages fetched with Scrapingdog, labeled by hand.

`python -m app.demo.build <scenario>` re-records one, and `python -m app.cassettes verify` lists recordings made with an older prompt.

## Prompt eval

`backend/evals/cases.yaml` holds 13 labeled pages and 6 stance cases, all from fictional outlets:
- 7 Hindi and 6 English pages, including one undated page whose date must stay unknown
- 2 notices with text pulled from PDFs
- 2 archived stories reposted today
- an incident in another city, which must be ignored
- a hidden prompt-injection line, which must be ignored

The runner uses the production prompt builders and the production Gemini client. It reports accuracy for each field (category, locality, event time, status, planned, detection, stance), and every metric must reach 80%.

```powershell
cd backend
.venv\Scripts\python -m evals.run
.venv\Scripts\python -m evals.run --from evals\results\run-<time>.json
```

The first command needs `GEMINI_API_KEY` and saves its predictions to `evals/results/`. The second rescores a saved run without any API calls. Run the eval after every prompt edit, then `python -m app.demo.build` to refresh the test recordings.

## Tests

```powershell
cd backend
.venv\Scripts\python -m pytest -q
```

The suite covers:
- scoring and the shared matcher
- the state machine
- record/replay key stability
- retry and degrade
- budgets
- the instruction guard
- the risk detectors
- the API contract (OpenAPI paths snapshot)
- golden tests that replay both recorded scenarios and check every incident's outcome
- the collector lock and the Gemini model fallback
