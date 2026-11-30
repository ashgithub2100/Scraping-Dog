# CivicPulse AI (backend)

Multi-agent civic incident intelligence for Jaipur. It **discovers** water, electricity and road disruptions on the live web through Scrapingdog. It **verifies** them against independent sources, scoring the evidence in code. Then it **recommends** what affected people should do. Every decision is traceable through the Evidence Chain.

The three boards read incidents from the same-origin demo API. Select **Run scan** to replay the configured scenario, watch the agent feed, and load the resulting incidents. Switch boards to explore affected areas and evidence for the selected incident. Use **Include resolved incidents** for past advisories. See [the API contract](docs/API.md).

## Run (Windows, PowerShell)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000/ for the Resident Bulletin. The diagnostics page is at http://localhost:8000/debug and API documentation is at http://localhost:8000/docs.

Demo mode needs no API keys. Live mode needs `SCRAPINGDOG_API_KEY`, `GEMINI_API_KEY` and `ADMIN_TOKEN` in `.env`. Run the server with a single worker: the app allows only one scan at a time.

## Pipeline

```
POST /api/scans -> lock -> Orchestrator -> Discovery -> Verification -> Recommendation -> Risk signals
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

## Demo mode

Demo scans replay recorded calls through the real pipeline, with the clock frozen at capture time. `DEMO_SCENARIO` in `backend/.env` picks the scenario. `python -m app.demo.build <scenario>` re-records one. The demo database is rebuilt before each demo scan from `app/data/demo_seed.<scenario>.json`, or from `demo_seed.json` if that file doesn't exist.

**`jaipur-real-20261012` (default) uses real data.** It replays 8 real Jaipur pages that Scrapingdog retrieved on 30 Nov 2026 (Dainik Bhaskar, Jaipur Times, Amar Ujala, Patrika, Live Hindustan, Times of India), as of Monday 12 Oct 2026, 11:00 IST. The text is trimmed to the relevant paragraphs, and the dates come from each page's own metadata. The incident fields were labeled by hand from the page text. The demo produces:
- **Discom maintenance shutdown** (Vaishali Nagar, Kanakpura, Gandhi Path, 10 am–6 pm in two shifts): one incident from two outlets. It stays "needs investigation" because both repeat the same discom notice and nobody yet reports the power actually off.
- **Amer and walled-city traffic diversion:** one incident merged from 4 outlets (Bhaskar, Amar Ujala, Patrika, Live Hindustan). It is resolved, because its announced window ended the night before.
- **Discoms' 6 Oct pre-Diwali shutdown list** (Times of India, 11 areas): resolved, because its window is over.
- **2023 "power cut today" article that Google still ranks:** dated from its metadata and expired, so it never shows as live.

There is no real history, so this scenario has no early-warning signals.

**`jaipur-synthetic` is a fictional scenario** that exercises every feature. Its outlets are fictional `.example` domains, so no real outlet is shown saying anything it didn't publish, and its history is the synthetic `demo_seed.json` (30 days). To use it, set `DEMO_SCENARIO=jaipur-synthetic`. It produces:
- **Vaishali Nagar power cut:** verified, with a syndicated copy detected.
- **Malviya Nagar water disruption:** conflicting, because a newer utility notice denies it.
- **Tonk Road closure:** verified, with a JLN Marg diversion instruction.
- **Jagatpura and Sitapura shutdown:** confirmed by a news report, then Sitapura restored early while Jagatpura stays off (partial restoration, tracked per area).
- **Mansarovar area shutdown (tomorrow):** verified for its schedule from the utility notice, and shows on the Tomorrow tab.
- **Unconfirmed list:** 2 reports whose locality couldn't be placed on the map.
- **Risk signals:** a surge (Malviya Nagar) and a recurrence (Vaishali Nagar).

## Key day (when the Scrapingdog key arrives)

1. Put the keys in `.env`, then call `GET /api/health` to confirm both keys are present.
2. Run one live scan with the admin token. Check `SCRAPINGDOG_SEARCH_URL` (`/google` vs `/googleAPI`), find the recency parameter, and see whether JVVNL/PHED pages need dynamic rendering.
3. Adjust the budgets in `scoring.yaml` to your plan's credits.
4. Run a `record` scan to capture a real scenario under `fixtures/cassettes/real-<date>/`. To replay it, set `DEMO_SCENARIO` to that folder name.
5. After any prompt edit, run `python -m app.cassettes verify` to list recordings made with the older prompt.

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

The first command needs `GEMINI_API_KEY` and saves its predictions to `evals/results/`. The second rescores a saved run without any API calls. Run the eval after every prompt edit, then `python -m app.demo.build` to refresh the demo recordings.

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
- a golden test that replays the full demo and checks every incident's outcome
