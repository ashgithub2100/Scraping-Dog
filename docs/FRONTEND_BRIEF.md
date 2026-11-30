# Brief: wire the Resident Bulletin to the CivicPulse API

> **Update, 30 Nov 2026: the backend is live-only.** Demo mode, `?mode=demo`, `meta.badge`, the
> frozen clock and "Run scan" from the browser are gone. Follow
> [`GPT_LIVE_INSTRUCTIONS.md`](GPT_LIVE_INSTRUCTIONS.md) first. The field mapping below still applies.

For: whoever is building `frontend/` (ChatGPT). From: backend. Date: 30 Nov 2026.
Full contract: [`docs/API.md`](API.md). Field names below were checked against real responses.

## The problem

`frontend/` looks good, but it is a static mockup. All content is the hard-coded `updates` array at
the top of `frontend/app.js`: a made-up Malviya Nagar water story with "Sample ... notice" sources.
It makes no `/api` requests. So judges see neither the real demo nor the pipeline.

**Goal:** keep the design, and replace the hard-coded `updates` with data from the API. Every
status, excerpt, source and instruction on screen must come from a response. Nothing on screen
may be invented.

## Ground rules

- **Same origin.** The backend serves the frontend at `/bulletin/`. Use relative URLs (`/api/...`),
  so no CORS or base URL is needed.
- **Vanilla JS.** Keep plain `fetch` and `EventSource`, with no build step and no framework.
- **Demo mode.** Use `?mode=demo` on every call for the hackathon. Never put the admin token in
  browser code. Live scans need it, and they are not started from this page.
- **Badge.** Delete the hard-coded `<span class="demo">Demo data</span>` text and show
  `meta.badge` instead. The badge is mandatory in demo mode because the clock is frozen.
- **Never fabricate a fallback.** If a field is null or a list is empty, show an honest empty
  state (wording below), never sample text.

## Data flow

```
on load:   GET /api/meta?mode=demo                      -> badge, now (frozen clock)
           GET /api/incidents?mode=demo                 -> incident list (current only)
           GET /api/incidents/{id}?mode=demo            -> detail for the selected incident
"Run scan" button (was "Replay this incident"):
           POST /api/scans {"mode":"demo"}              -> 202 {scan_id, stream_url} | 409 {stream_url}
           new EventSource(stream_url)                  -> live agent feed until event "end"
           on "end": refetch /api/incidents and the selected detail
Area Board: GET /api/localities                         -> all Jaipur areas (lat/lng/zone)
```

- On a 409, a scan is already running: open the `stream_url` from the 409 body.
- Each demo scan rebuilds the demo database. Refetch after `end`, and don't cache incident ids
  across scans.
- To show past items too: `GET /api/incidents?mode=demo&when=all&include_resolved=true`.

## Map the mockup to real fields

### Header / intro

| Mockup | Source |
|---|---|
| "Demo data" tag | `meta.badge`. Today it reads: "Replaying real Jaipur pages (incidents labeled by hand) as of 12 Oct 2026, 11:00 AM" |
| "Notice 3 of 3 · 12:20 IST" | Position in the selected incident's notices (see Notices below), plus that source's `published_at` time |
| "Replay this incident" | Rename to "Run scan". It starts a demo scan and streams the agent feed (show the feed in a panel; see Live feed) |

### Incident picker (new, small)

The mockup assumes one incident; the API returns a list. Add a compact list or tabs from
`incidents[]`, each showing `title`, the category label and the status label. Select the first
by default.

### "Your sector" + big status (Resident bulletin)

| Mockup | Source |
|---|---|
| Sector pills | `detail.localities[]` → `name_en` (or `name_hi`). These are real areas, not "Sector 2/3" |
| Big status text | Derived per area (rules below) |
| "Restoration time is unknown." | `expected_end` → "Expected back by HH:MM" (always "expected", never "ended"); else planned `event_end` → "Scheduled to end HH:MM"; else "Restoration time not reported" |
| "Read 12:20 notice" | Link to `localities[i].status_source_url` when the area is restored, else to the newest source |

Status for one area:

```
if incident.lifecycle == "RESOLVED"                 -> "Resolved"   (reason label below)
else if area.status == "restored"                   -> "Restored"   (+ area.status_at)
else if incident.kind == "planned" and now < event_start -> "Scheduled"
else if incident.kind == "planned"                  -> "Planned shutdown in effect"
else                                                -> "Disrupted"
```

`now` is `meta.now`, never the browser clock: the demo clock is frozen at 12 Oct 2026.

### Incident overview

| Mockup | Source |
|---|---|
| Category line ("Water supply") | `category`: `water_disruption` → "Water supply", `electricity_outage` → "Power", `road_closure` → "Road / traffic" |
| Headline | `title` |
| Summary line | `description` |
| Verification line | `verification.status` + `verification.score` (labels below) |
| Severity | `severity.band` (`low` / `medium` / `high`) and `severity.score` |
| Flags (chips) | `flags.*`: `partially_restored` → "Partly restored"; `restoration_overdue` → "Past expected restoration"; `contradictory` / `needs_review` → "Conflicting reports"; `stale` → "No recent update"; `confirmed_by_notice` → "Confirmed by a report" |

Verification labels. Never call anything "verified" unless the API says `verified`.

| `verification.status` | Show |
|---|---|
| `verified` | "Verified" |
| `partially_verified` | "Partly verified" |
| `needs_investigation` | "Needs confirmation", with the one-line reason from `evidence_chain.explanation[1]` |
| `conflicting` | "Conflicting reports" |
| `unverified` | "Unverified" |

Resolution labels (`resolution_reason`): `resolution_evidence` → "Restored (confirmed)",
`schedule_ended` → "Scheduled window ended", `expired_unverified` → "Expired (no recent reports)".

### Notices (the 1-of-N stepper) and source/excerpt

Use `evidence_chain.sources[]` sorted by `published_at`. Each step is one source:

- title: `title`
- outlet: `domain`, plus a class chip from `source_class` and `weight`
- time: `published_at`
- excerpt: `quote`. It is verbatim from the page; keep the original Hindi, and add the
  `language` attribute `hi` when `language == "hi"`.
- link: `url`
- stance chip: `stance` (`origin` / `supports` → "Supports", `contradicts` → "Contradicts")
- if `independent` is false or `syndicated_of` is set, show "Copy of another article"; it does
  not count as independent

### Guidance

From `evidence_chain.recommendations[]`:

- `type == "instruction"`: show `action`, for `audience` (residents / commuters / businesses),
  with `reason` and a "Source" link to `source_url`. Every instruction cites its source.
- `type == "precaution"`: show it as general advice, without a source link.
- Empty list (normal for an incident that isn't ACTIONABLE yet): show "No confirmed instructions
  yet. We only show guidance a source states." **Do not** fall back to written advice.

### Evidence Desk (`?view=operations`)

- **Sources table:** `sources[]`, with columns domain, class/weight, stance, origin, published,
  quote and link.
- **Why this score:** `evidence_chain.verification_factors[]`. Each row has `factor` (S, C, T, L),
  `value`, `weight`, `contribution` and `explanation`; show the explanation text as is. The
  severity breakdown is `severity_factors[]` (I, D, E, G, R).
- **History:** `evidence_chain.timeline[]` (`ts`, `lifecycle`, `verification_status`, `trigger`).
- **Agent trail:** `evidence_chain.agent_events[]` (`agent`, `step`, `payload`).
- **Freshness:** `checks.last_success_at` / `checks.last_error`. Show "Last checked HH:MM", or the
  error text.

### Jaipur Area Board (`?view=neighborhood`)

Replace the two fixed sector tiles with tiles for the selected incident's `localities[]` (one per
area, with its status from the rules above). For the map, plot `lat`/`lng`. `GET /api/localities`
gives every known area if you want the full board. `locality` (singular) is the primary area for
the pin.

### Live feed (while a scan runs)

`EventSource(stream_url)`. Every message has `event: <agent>.<step>`, and its `data` holds
`{seq, ts, agent, step, incident_id, payload}`. Render one line per event, such as
`discovery · candidate · Vaishali Nagar`. Close the stream on the event `end`, then refetch. Useful
steps: `discovery.page_fetched`, `discovery.candidate`, `orchestrator.incident_created`,
`orchestrator.incident_attached`, `verification.search_done`, `verification.scored`,
`recommendation.saved`.

## What the real demo returns (so the page looks right with it)

The default scenario is `jaipur-real-20261012`: real pages, frozen at 12 Oct 2026 11:00 IST.

- `GET /api/incidents?mode=demo` returns **1** current incident: `CIV-20261012-003`, power,
  `kind: planned`, `lifecycle: MONITORING`, verification `needs_investigation` 56.5. Its areas
  are Vaishali Nagar, Kanakpura and Gandhi Path (all `affected`), and it runs 10:00 to 18:00.
  It has 2 sources (Dainik Bhaskar and Jaipur Times, both in Hindi) and **no recommendations**.
- `when=all&include_resolved=true` adds 3 resolved incidents (all `schedule_ended`):
  - an Amer / walled-city traffic diversion, one incident with 4 outlets (Bhaskar, Amar Ujala,
    Patrika, Live Hindustan), `partially_verified`
  - the discoms' 6 Oct shutdown list (Times of India, 11 areas)
  - a 2023 power-cut article that Google still ranks today
- So the page must look complete with **one** incident, Hindi excerpts, an empty guidance list
  and a "Needs confirmation" status. Don't design only for the 5-incident synthetic demo
  (`DEMO_SCENARIO=jaipur-synthetic`), but do test both.

## Done when

- [ ] No hard-coded incident text is left in `app.js`; the `updates` array is gone.
- [ ] The badge shows `meta.badge`.
- [ ] "Run scan" streams the feed and refreshes the page afterwards, and a 409 attaches to the
  running scan.
- [ ] Resident bulletin, Area Board and Evidence Desk all render the selected incident from the
  API.
- [ ] Empty states read honestly: no instructions, no restoration time, no incidents.
- [ ] The page works with both scenarios: the real one (1 incident, Hindi) and the synthetic one
  (5 incidents, partial restoration, conflicting).
- [ ] No console errors. All times come from the API (IST), and `now` comes from `meta.now`.

Run it: `backend/.venv/Scripts/python.exe -m uvicorn app.main:app --port 8000 --app-dir backend`,
then open `http://localhost:8000/bulletin/`.
