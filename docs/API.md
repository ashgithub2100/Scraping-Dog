# CivicPulse API (for the frontend team)

Base URL: `http://localhost:8000` (backend). Interactive docs: `/docs`. Machine-readable contract: `/openapi.json`.
All times are ISO-8601 in IST (`+05:30`). CORS origins come from `CORS_ORIGINS` in `backend/.env`.

## Live data only

There is no demo mode. A separate process, the **collector** (`python -m app.collector`), runs real
scans on an interval: Scrapingdog search and scrape, Gemini extraction, verification. The API serves
what those scans stored. A `mode` query parameter from older code is ignored.

- `now` is the real time. Show `meta.last_updated_at` as "Updated HH:MM".
- The browser never starts scans. Scans spend credits and need the `X-Admin-Token` header, which must
  never be in browser code.
- To show scan activity, read `meta.latest_scan`. If its `status` is `"running"`, open its stream
  (`/api/scans/{id}/stream`).

## The page flow

1. `GET /api/meta` gives `last_updated_at`, `latest_scan`, `scan_interval_minutes` and the real `now`.
2. `GET /api/incidents` gives the map pins. On click, call `GET /api/incidents/{id}` for the
   Evidence Chain.
3. If `latest_scan.status == "running"`, open `new EventSource("/api/scans/{id}/stream")` and render
   each event until the `end` event, then refetch 1 and 2.
4. Poll `GET /api/meta` every 1-2 minutes. When `latest_scan.id` changes, attach to the new scan
   (step 3).

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | keys present, LLM model chain, running scan, `last_updated_at` |
| GET | `/api/meta` | `mode` ("live"), real `now`, `last_updated_at`, `latest_scan`, `scan_interval_minutes`, categories, city |
| GET | `/api/localities` | the Jaipur locality list (id, name_en, name_hi, lat, lng, zone, `source`). `source: "google_maps"` = placed by a Google Maps lookup: show it as approximate |
| POST | `/api/scans` | **admin only** manual scan (header `X-Admin-Token`). 202, 409 if one is running (attach to its stream), 401 without the token |
| GET | `/api/scans?limit=` | recent scans |
| GET | `/api/scans/{id}` | one scan with its summary and counters |
| GET | `/api/scans/{id}/stream?after=` | live agent feed over Server-Sent Events (also for scans the collector runs) |
| GET | `/api/scans/{id}/events?after=` | the same events as JSON, for polling |
| GET | `/api/incidents?scope=open\|closed\|all&category=&kind=&status=&lifecycle=&when=now\|tomorrow\|all&include_unconfirmed=` | incident list. `scope` picks open (not resolved), closed (resolved) or all; `when=tomorrow` feeds the "Tomorrow" map tab. The old `include_resolved=true` still works |
| GET | `/api/incidents/{id}` | full Evidence Chain |
| GET | `/api/unconfirmed` | reports whose locality could not be placed on the map |
| GET | `/api/heatmap?window=24h\|7d\|30d&include_unconfirmed=` | weighted points (each with `verification_status`, `open`, `approximate`) plus a "needs attention" ranking with `open` / `total` counts per area. Verified and partly verified only, unless `include_unconfirmed=true` |
| GET | `/api/risk-signals` | Early Warning signals (always label them "signal, not prediction"). `kind`: `surge` (one area), `recurrence` (one area, 30 days), `citywide_surge` (`locality_id: "citywide"`, name "All of Jaipur") |
| POST | `/api/ask` | `{"question": "...", "latest_news": true}`: an answer built only from stored incidents, with citations, plus `latest_coverage` (Scrapingdog Google News results for the question, labeled unverified; 5 credits, at most `ASK_NEWS_PER_DAY` a day, counted against the daily cap). Rate-limited per IP |

The Evidence Chain's `timeline` entries include `area_status` (each area: `affected` / `restored` at that
moment), so the frontend can show how an incident's area changed from first detection to resolution.

### POST /api/scans (admin only)

Request: `{"categories": ["water_disruption","electricity_outage","road_closure"]}` (optional). Header: `X-Admin-Token`.

```json
// 202
{"scan_id": 7, "stream_url": "/api/scans/7/stream", "events_url": "/api/scans/7/events"}
// 409: a scan is already running (possibly in the collector); open its stream instead
{"detail": "A scan is already running; attach to its stream.", "scan_id": 7, "stream_url": "/api/scans/7/stream"}
// 401: no valid X-Admin-Token
{"detail": "Scans need the X-Admin-Token header (set ADMIN_TOKEN in .env). The collector (python -m app.collector) runs scans automatically."}
```

### Live feed (SSE)

Each message has `event: <agent>.<step>`, `id: <seq>`, and `data:` holding the JSON below. The stream ends with `event: end` and data `{"scan_id":1,"status":"completed"}`. To reconnect, pass `?after=<last seq>`.

```json
{"id": 48, "scan_id": 1, "seq": 48, "ts": "2026-11-30T09:30:00+05:30", "agent": "orchestrator",
 "step": "incident_created", "incident_id": "CIV-20261130-005",
 "payload": {"incident_id": "CIV-20261130-005", "url": "https://dainik-sandesh.example/jaipur/malviya-nagar-pani-nahi",
             "category": "water_disruption", "localities": ["Malviya Nagar"]}}
```

Event names and payload keys:

| event | payload keys |
|---|---|
| `orchestrator.scan_started` | mode ("live"), categories, clock_now |
| `discovery.queries` | category, queries[] |
| `discovery.search_done` / `discovery.search_failed` | query, language, results / error |
| `discovery.page_fetched` / `discovery.fetch_failed` | url, domain, chars, content_type / error |
| `discovery.candidate` | url, category, kind, localities[], unresolved[], event_start, status_claim, syndicated_of |
| `discovery.extract_skipped` | url, error |
| `discovery.done` | candidates, pages |
| `orchestrator.incident_created` / `_attached` / `_confirmed_notice` / `_unconfirmed` / `_restoration_attached` / `_restoration_unmatched` | incident_id (null when unmatched), url, category, localities[] |
| `discovery.invalid_items_dropped` / `verification.invalid_items_dropped` | url or incident_id, errors[] (AI output that failed the schema) |
| `discovery.quote_not_found` / `verification.quote_not_found` | url, quote (AI quote not present in the page; blanked) |
| `verification.start` | incident_id, stage, locality, category |
| `verification.search_done` / `verification.no_new_sources` | incident_id, query, results |
| `verification.stance` | incident_id, url, domain, source_class, stance, status_claim, quote |
| `verification.stance_skipped` | incident_id, error |
| `verification.scored` | incident_id, V, status, lifecycle, factors{S,C,T,L}, explanation, P, severity, restored_areas[], check_succeeded |
| `recommendation.start` / `recommendation.saved` | incident_id / instructions, precautions, lifecycle |
| `recommendation.instruction_dropped` | incident_id, reason, action |
| `risk.signal` | kind, category, locality_id, detail |
| `orchestrator.budget_reached` / `deadline_reached` / `scan_failed` | stage, detail / seconds / error |
| `orchestrator.scan_finished` | status (completed\|partial\|failed), credits, llm_calls, counters |

### Incident (list item)

```json
{
 "id": "CIV-20261130-004", "category": "electricity_outage", "kind": "reported",
 "title": "Power out in Vaishali Nagar since 6 am due to a feeder fault; about 3000 homes affected.",
 "description": "…",
 "locality": {"id": "vaishali-nagar", "name": "Vaishali Nagar", "lat": 26.9116, "lng": 75.7432},
 "localities": [{"id": "vaishali-nagar", "role": "primary", "name_en": "Vaishali Nagar", "name_hi": "वैशाली नगर", "lat": 26.9116, "lng": 75.7432}],
 "status_claim": "ongoing",
 "event_start": "2026-11-30T06:00:00+05:30", "event_end": null, "expected_end": "2026-11-30T12:00:00+05:30",
 "first_detected_at": "2026-11-30T09:30:00+05:30", "last_updated_at": "2026-11-30T09:30:00+05:30",
 "verification": {"score": 82.25, "status": "verified"},
 "severity": {"score": 63.0, "band": "medium"},
 "lifecycle": "ACTIONABLE",
 "flags": {"needs_review": false, "stale": false, "contradictory": false, "confirmed_by_notice": false,
           "requires_human_review": false, "location_unconfirmed": false, "partially_restored": false,
           "restoration_overdue": false},
 "resolution_reason": null,
 "checks": {"last_attempt_at": "2026-11-30T09:30:00+05:30", "last_success_at": "2026-11-30T09:30:00+05:30", "last_error": null}
}
```

- **Times.** `event_start` is the onset the sources state, and it can be null when a page only says "since morning". `event_end` is an end that happened or the end of an announced window. `expected_end` is a forecast ("restoration expected by noon"), so show it as "expected by", never as "ended". When the forecast passes with no confirmed restoration, `flags.restoration_overdue` becomes true and the status stays the last confirmed one. On a source, `status_at` is when its claim took effect (e.g. "restored at 9:25"), and `event_time` is the onset it states.
- **Per-area status.** Each `localities[]` item has `status` (`affected` or `restored`), plus `status_at` and `status_source_url` once restored. Draw restored areas differently. An incident resolves only when every area is restored. Until then `flags.partially_restored` is true and `status_claim` is `"partially_restored"`.
- **Freshness.** `checks.last_success_at` is the last check that actually retrieved evidence. `checks.last_attempt_at` is the last try. When they differ, show both, along with `last_error`. A failed refresh never erases older evidence.

- `verification.status`: `verified | partially_verified | needs_investigation | unverified | conflicting`
- `lifecycle`: `NEW | VERIFYING | MONITORING | VERIFIED | ACTIONABLE | RESOLVED`
- `kind=planned` marks an announced shutdown. Put it on the Tomorrow tab when `event_start` is tomorrow.
- `flags.confirmed_by_notice`: a news report matched an announced shutdown.
- Suggested pin style: color by `category`, size by `severity.score`, outline by `verification.status`.

### Incident detail (Evidence Chain)

This is the list item plus `impact` and an `evidence_chain` object:

```json
"evidence_chain": {
 "sources": [
  {"id": 5, "url": "https://dainik-sandesh.example/…", "domain": "dainik-sandesh.example", "source_class": "local_news",
   "weight": 0.7, "title": "मालवीय नगर में सुबह से पानी नहीं आया", "published_at": "2026-11-30T08:00:00+05:30",
   "event_time": "2026-11-30T06:30:00+05:30", "status_at": null, "language": "hi", "locality_id": "malviya-nagar", "stance": "origin",
   "quote": "मालवीय नगर सेक्टर 3 से 7 में सुबह 6:30 बजे से पानी नहीं आया।", "status_claim": "ongoing",
   "independent": true, "syndicated_of": null},
  {"id": 14, "url": "https://water-utility.example/…", "source_class": "utility", "weight": 0.95,
   "stance": "contradicts", "status_claim": "denied", "quote": "Water supply in Malviya Nagar is normal.", "…": "…"}
 ],
 "verification_factors": [
  {"factor": "S", "value": 85.0, "weight": 0.35, "contribution": 29.75,
   "explanation": "Strongest supporting source: rajasthan-herald.example (established_news, weight 0.85)"},
  {"factor": "C", "value": 80.0, "weight": 0.25, "contribution": 20.0, "explanation": "3 independent publisher(s) support the claim -> 2 corroborating beyond the first"}
 ],
 "severity_factors": [{"factor": "I", "value": 40.0, "weight": 0.3, "contribution": 12.0, "explanation": "No reported number of people affected (default)"}],
 "explanation": ["…S…", "…C…", "…T…", "…L…", "A newer high-credibility source contradicts the reports; held for review"],
 "recommendations": [{"audience": "commuters", "action": "Use JLN Marg instead of the closed Tonk Road stretch near Durgapura flyover until 6 pm",
                      "reason": "…", "type": "instruction", "source_url": "https://traffic-police.example/…"}],
 "timeline": [{"ts": "…", "lifecycle": "NEW", "verification_status": "unverified", "verification_score": null,
               "severity_score": null, "affected_locality_ids": ["malviya-nagar"], "trigger": "detected", "scan_id": 1}],
 "agent_events": ["same shape as the live feed"]
}
```

- `stance`: `origin | supports | contradicts | unrelated | fetch_failed`. Show `fetch_failed` sources greyed out. A `contradicts` source with `status_claim: "restored"` is a restoration update for the areas in its `area_ids`, not a dispute.
- `independent: false` marks a syndicated copy, which doesn't count toward corroboration.
- Each source also has:
  - `origin`: the source the claim actually comes from. Sources relaying the same authority share one origin, e.g. `authority:electricity_outage`, and count once. Other outlets look like `outlet:<domain>`.
  - `claim_source`: `first_party | authority | own_reporting | other_outlet`.
  - `area_ids`: every area the source's statement covers.
  - `quote_verified`: false if the AI's quote wasn't found in the page. Such quotes are blanked.
- A planned incident whose notice comes from the authority itself is verified for its **schedule**. `flags.confirmed_by_notice` says whether a separate report confirmed that the outage actually happened.
- Recommendation `type`: `instruction` items always carry a `source_url`. `precaution` items are general advice with no source.
- Score formulas (weights live in `backend/app/config/scoring.yaml`):
  - V = 0.35S + 0.25C + 0.20T + 0.20L
  - P = 0.30I + 0.25D + 0.20E + 0.15G + 0.10R

### Heatmap

```json
{"as_of": "2026-11-30T09:30:00+05:30", "window": "24h",
 "points": [{"lat": 26.9116, "lng": 75.7432, "weight": 0.518, "incident_id": "CIV-20261130-004", "locality_id": "vaishali-nagar", "category": "electricity_outage"}],
 "needs_attention": [{"locality_id": "vaishali-nagar", "name": "Vaishali Nagar", "score": 0.518}]}
```

Each point's weight is (severity / 100) × (verification / 100). Only verified and partially verified incidents are included.

### Risk signals

```json
{"label": "Risk signals are not predictions",
 "signals": [{"id": 1, "kind": "surge", "category": "water_disruption", "locality_id": "malviya-nagar", "locality_name": "Malviya Nagar",
              "lat": 26.853, "lng": 75.805, "value": 3.0, "baseline": 0.0,
              "detail": "3 independent reports in the last 3h vs 0.00 expected from the previous 7 days. Risk signal, not a prediction.",
              "incident_ids": ["CIV-20261130-005"], "detected_at": "2026-11-30T09:30:00+05:30", "label": "signal, not prediction"}]}
```

`kind` is `surge` or `recurrence`.

### Ask

```json
// POST /api/ask {"question": "Is there any electricity disruption near Vaishali Nagar?"}
{"question": "…", "filters": {"category": "electricity_outage", "locality_ids": ["vaishali-nagar"], "when": "now", "parser": "rules"},
 "answer": "As of 30 Nov 2026, 09:30 AM, 1 matching report(s) for electricity outage in Vaishali Nagar:\nCIV-20261130-004: Power out in Vaishali Nagar since 6 am … (verified, verification 82.25).",
 "citations": [{"incident_id": "CIV-20261130-004", "source_url": "https://rajasthan-herald.example/…"}],
 "as_of": "2026-11-30T09:30:00+05:30"}
```

- With no match, `answer` starts with "No verified reports found" and `citations` is empty.
- Hindi questions work (for example "कल मानसरोवर में बिजली कटौती?").
- Too many questions from one IP returns 429.
