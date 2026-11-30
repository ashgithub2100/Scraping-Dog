# Instructions for GPT: remove demo mode, show live data

> **Status, 30 Nov 2026: done.** The frontend in `frontend/` now follows every step below (live
> freshness, scan feed from the collector, no demo requests, honest empty states). It also has the
> Open / Closed / All report list, the evolution tracker, and the Civic heatmap, Ask CivicPulse and
> Early warning boards. Use this file as the rules to keep when changing the frontend.

For: whoever edits `frontend/` (ChatGPT). From: backend. Date: 30 Nov 2026.
The backend is now **live-only**. Follow these steps in order, then open a PR (or push to `main`).

## What changed on the backend (already on `main`)

- **No demo mode.** A separate **collector** process (`python -m app.collector`) runs a real scan
  every 180 minutes: Scrapingdog search and scrape, Gemini extraction, verification. The API serves
  what it stored.
- **`mode` is ignored.** Any `?mode=...` query parameter or body field is ignored. `meta.badge`,
  `meta.clock_frozen` and `meta.scenario` no longer exist.
- **The browser cannot start scans.** `POST /api/scans` now needs the `X-Admin-Token` header and
  returns **401** without it. That token must never be in browser code.
- **New `/api/meta` fields:**
  - `last_updated_at`: when the last scan finished, or `null` if none has run yet
  - `latest_scan`: `{id, status, started_at, finished_at, credits_used, ...}`, or `null`
  - `scan_interval_minutes`
  - `now`: the real time
- Full contract: [`docs/API.md`](API.md). Screen-to-field mapping:
  [`docs/FRONTEND_BRIEF.md`](FRONTEND_BRIEF.md). Its demo-specific parts are superseded by this
  file.

## Step 1: stop asking for demo data (`frontend/app.js`)

1. In the fetch helper (around line 57), remove the `"mode=demo"` suffix:
   ```js
   const r = await fetch(path, {cache: "no-store"});
   ```
2. Search `app.js` for `demo` and `mode`. No request may send `mode` any more.

## Step 2: replace the demo badge with "last updated"

1. Delete every use of `meta.badge` (around lines 88–89) and the `#badge` element in `index.html`.
2. Show freshness instead, with the time in IST taken from the API string:
   - `meta.last_updated_at` set: **"Live · Updated 14:32"** (add the date when it isn't today)
   - `meta.last_updated_at` is `null`: **"Live · Waiting for the first scan"**
3. Remove any "Demo data" text or tag. This is live data now.

## Step 3: replace "Run scan" with live scan activity

The browser must not POST to `/api/scans` (it would get a 401, and scans cost credits).

1. Delete `runScan()` and the `$("play").onclick = runScan` line. Remove the "Run scan" button, or
   turn it into a **"Refresh"** button that just refetches `/api/meta` and `/api/incidents`.
2. Delete the line-251 check that rejects streams whose `mode` isn't `demo`.
3. Add scan activity, driven by the collector:
   ```js
   let watching = null;
   async function checkScan() {
     const meta = await (await fetch("/api/meta", {cache: "no-store"})).json();
     renderFreshness(meta);                       // step 2
     const scan = meta.latest_scan;
     if (scan && scan.status === "running" && watching !== scan.id) {
       watching = scan.id;
       const es = new EventSource(`/api/scans/${scan.id}/stream`);
       // render "<agent>.<step>" events exactly as the existing feed does
       es.addEventListener("end", () => { es.close(); watching = null; loadIncidents(); });
     }
   }
   checkScan();
   setInterval(checkScan, 90_000);                // poll every 90 s; scans run every few hours
   ```
   While a scan runs, show "Scanning Jaipur sources now…" with the live feed. Otherwise show
   "Next scan in about N min", computed from `scan_interval_minutes` and
   `latest_scan.started_at`.

## Step 4: honest empty states

- No incidents: "No current disruptions found in Jaipur sources. Last checked HH:MM." Never "Run a
  demo scan".
- No scan yet (`last_updated_at` is null): "Collecting data. The first live scan is running or
  starting soon."
- No guidance or instructions: "No confirmed instructions yet. We only show guidance a source
  states." (unchanged)

## Step 5: no static fallbacks

`jaipur-reports.js`, `archive.js` and `export_bulletin.py` are already deleted. Keep it that way:
no board may fall back to hard-coded or exported incidents, and the page reads only the API.

## Step 6: wording

- Replace "demo", "sample" and "replay" in the UI with live wording: "Live", "Updated", "Sources".
- Keep "Needs confirmation", "Partly verified", "signal, not prediction" and the other label rules
  from `FRONTEND_BRIEF.md`.
- Times: always display the API's IST time strings. Never use the browser's clock to decide whether
  something is "today" or "ongoing". Use `meta.now`.

## Step 6b: new kinds of sources and places

The collector now also uses Scrapingdog's Google News, X Post and Google Maps APIs:
- **X posts:** sources can be X posts (`domain` is `x.com`, `url` is the post). Show them as
  "Post on X", with the quote and the link.
- **Approximate places:** areas that were placed by a Google Maps lookup have `source: "google_maps"`
  in `/api/localities`. On the map, mark them "approximate location" (a dashed outline or a "≈"),
  never as precise as the hand-built list.

## Step 7: check it

Run the backend and open the page:
```
backend/.venv/Scripts/python.exe -m uvicorn app.main:app --port 8000 --app-dir backend
```
Open http://localhost:8000/bulletin/. To create data, run one scan in a second terminal. It takes a
few minutes and spends about 100–250 Scrapingdog credits:
```
cd backend
.venv/Scripts/python.exe -m app.collector --once
```

Done when:
- [ ] No request contains `mode=` and nothing references `badge`, demo or replay.
- [ ] Nothing POSTs to `/api/scans` from the browser.
- [ ] Freshness shows "Updated HH:MM", or "Waiting for the first scan" on an empty database.
- [ ] While the collector runs a scan, the page shows its live feed and refreshes at the end.
- [ ] The boards render only API data, with no static fallback.
- [ ] Empty states read honestly, and there are no console errors.
