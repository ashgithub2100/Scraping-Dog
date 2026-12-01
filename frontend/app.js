"use strict";

// ---------------------------------------------------------------- setup
const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const views = {
  bulletin: "Resident bulletin", neighborhood: "Area Board", operations: "Evidence Desk",
  heatmap: "Civic heatmap", ask: "Ask CivicPulse", warning: "Early warning"
};
const subtitles = {
  bulletin: "What is affected near you, and what the sources say to do.",
  neighborhood: "Every affected area of a report, on the map.",
  operations: "Every source, score and step behind a report.",
  heatmap: "Where verified reports concentrate across the city.",
  ask: "Ask about power, water or roads. Answers use stored evidence only.",
  warning: "Rising and recurring disruptions. Risk signals, not predictions."
};
const incidentViews = new Set(["bulletin", "neighborhood", "operations"]);
const view = Object.hasOwn(views, params.get("view")) ? params.get("view") : "bulletin";
const category = {water_disruption: "Water supply", electricity_outage: "Power", road_closure: "Road / traffic"};
const icon = {water_disruption: "💧", electricity_outage: "⚡", road_closure: "🚧"};
const verification = {verified: "Verified", partially_verified: "Partly verified", needs_investigation: "Needs confirmation", conflicting: "Conflicting reports", unverified: "Unverified"};
const resolution = {resolution_evidence: "Restored (confirmed)", schedule_ended: "Scheduled window ended", expired_unverified: "Expired (no recent reports)"};
const lifecycle = {NEW: "New", VERIFYING: "Checking sources", MONITORING: "Monitoring", VERIFIED: "Verified", ACTIONABLE: "Action advised", RESOLVED: "Closed"};
const flagLabels = {partially_restored: "Partly restored", restoration_overdue: "Past expected restoration", contradictory: "Conflicting reports", needs_review: "Conflicting reports", stale: "No recent update", confirmed_by_notice: "Confirmed by a report", location_unconfirmed: "Location unconfirmed"};
const formatter = new Intl.DateTimeFormat("en-IN", {dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata"});
const timeOnly = new Intl.DateTimeFormat("en-IN", {timeStyle: "short", timeZone: "Asia/Kolkata"});
const stamp = value => value && Number.isFinite(Date.parse(value)) ? formatter.format(new Date(value)) + " IST" : "Time not reported";
const ESRI = ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
  {maxZoom: 19, attribution: 'Imagery &copy; <a href="https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9">Esri and its imagery providers</a>'}];
const JAIPUR = [26.9124, 75.7873];

let meta = null, areas = [], detail = null, sources = [], revision = 0, incidents = [];
let scope = ["open", "closed", "all"].includes(params.get("scope")) ? params.get("scope") : "open";
const savedCity = (() => { try { return localStorage.getItem("civicpulse-city"); } catch { return null; } })();
let citySlug = params.get("city") || savedCity || "jaipur";
let cityList = null;
let initialId = params.get("incident");

document.body.dataset.concept = view;
document.title = views[view] + " · CivicPulse";
$("title").textContent = views[view];
$("subtitle").textContent = subtitles[view];
document.querySelector('[data-view="' + view + '"]').setAttribute("aria-current", "page");
$("incident-layout").hidden = !incidentViews.has(view);
$("tool").hidden = incidentViews.has(view);

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function link(url, text) {
  if (!url || !URL.canParse(url) || !["https:", "http:"].includes(new URL(url).protocol)) return element("span", "Source link unavailable");
  const a = element("a", text);
  a.href = url; a.rel = "noopener"; a.target = "_blank";
  return a;
}
function incidentLink(id, text) {
  const a = element("a", text || id);
  a.href = "?" + new URLSearchParams({view: "bulletin", incident: id, scope: "all", city: citySlug});
  return a;
}
function chip(text, state) {
  const c = element("span", text, "chip");
  if (state) c.dataset.state = state;
  return c;
}
function panel(title, subtitle, open = false, host = $("board")) {
  const box = element("details", null, "card");
  box.open = open;
  const summary = element("summary");
  summary.append(element("strong", title), element("span", subtitle));
  box.append(summary);
  host.append(box);
  return box;
}
function table(headers, rows) {
  if (!rows.length) return element("p", "No records available.");
  const wrap = element("div", null, "table-wrap");
  const t = element("table");
  const head = t.createTHead().insertRow();
  headers.forEach(h => head.append(element("th", h)));
  const body = t.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) tr.insertCell().append(value instanceof Node ? value : String(value ?? "—"));
  }
  wrap.append(t);
  return wrap;
}
function withCity(path) { return path + (path.includes("?") ? "&" : "?") + "city=" + encodeURIComponent(citySlug); }
async function get(path) {
  const r = await fetch(withCity(path), {cache: "no-store"});
  if (!r.ok) throw Error("Request failed (" + r.status + ")");
  return r.json();
}
function stateOf(i) {
  if (i.lifecycle === "RESOLVED") return "closed";
  if (i.verification.status === "conflicting") return "conflict";
  if (["verified", "partially_verified"].includes(i.verification.status)) return "confirmed";
  return "pending";
}

// ---------------------------------------------------------------- freshness + live scan feed
function renderFreshness() {
  if (!meta) return;
  $("freshness").textContent = meta.last_updated_at ? "Live · Updated " + stamp(meta.last_updated_at) : "Live · Waiting for the first scan";
  const scan = meta.latest_scan;
  if (scan?.status === "running") { $("scan-status").textContent = "Scanning " + meta.city + " sources now…"; return; }
  const started = Date.parse(scan?.started_at), now = Date.parse(meta.now);
  if (Number.isFinite(started) && Number.isFinite(now)) {
    const left = Math.round((started + meta.scan_interval_minutes * 60000 - now) / 60000);
    $("scan-status").textContent = left > 0 ? "Next scan in about " + (left >= 90 ? Math.round(left / 60) + " h" : left + " min") : "Next scan due now";
  } else $("scan-status").textContent = "";
}
const feedSteps = {
  discovery: ["queries", "search_done", "news_done", "search_failed", "page_fetched", "fetch_failed", "extract_skipped", "candidate", "place_found", "place_not_found", "done"],
  verification: ["start", "search_done", "no_new_sources", "stance", "scored"],
  recommendation: ["saved"],
  orchestrator: ["scan_started", "incident_created", "incident_attached", "budget_reached", "deadline_reached", "scan_finished", "scan_failed"],
  risk: ["signal"]
};
const feedText = {
  "discovery.search_done": p => "Google search · " + p.query + " · " + p.results + " results",
  "discovery.news_done": p => "Google News · " + p.query + " · " + p.results + " articles",
  "discovery.page_fetched": p => "Read " + p.domain,
  "discovery.candidate": p => "Found " + (category[p.category] || p.category) + " · " + (p.localities.join(", ") || p.unresolved.join(", ") || "area unknown"),
  "discovery.place_found": p => "Placed on map via Google Maps · " + p.name,
  "orchestrator.incident_created": () => "New report",
  "orchestrator.incident_attached": () => "Added a source to a report",
  "verification.scored": p => "Scored · " + (verification[p.status] || p.status || "") + " " + (p.score ?? ""),
  "orchestrator.scan_finished": p => "Scan finished · " + p.status + " · " + p.credits + " credits"
};
let watching = null, feedStream = null, scanResultsKey = null;
async function renderScanResults(scan, city) {
  const box = $("scan-results");
  if (!scan || !["completed", "partial"].includes(scan.status)) { box.hidden = true; return; }
  const key = city + ":" + scan.id;
  box.hidden = false;
  if (scanResultsKey === key) return;
  scanResultsKey = key;
  $("scan-results-summary").textContent = (scan.status === "partial" ? "Partial scan" : "Scan complete") + " · " + stamp(scan.finished_at);
  $("scan-metrics").textContent = "Loading scan summary…";
  $("scan-candidates").replaceChildren();
  try {
    const result = await get("/api/scans/" + scan.id + "/events");
    if (scanResultsKey !== key || citySlug !== city) return;
    const counters = scan.summary?.counters || {};
    const candidates = result.events.filter(e => e.agent === "discovery" && e.step === "candidate");
    const stats = [
      `${counters.searches || 0} searches`, `${counters.scrapes || 0} pages read`,
      `${candidates.length} source leads`, `${scan.credits_used || 0} Scrapingdog credits`
    ];
    if (counters.fetch_failed) stats.push(`${counters.fetch_failed} fetch failures`);
    $("scan-metrics").textContent = stats.join(" · ");
    for (const event of candidates) {
      const item = element("li");
      const payload = event.payload || {};
      const areas = [...(payload.localities || []), ...(payload.unresolved || [])];
      const heading = `${category[payload.category] || payload.category || "Civic issue"} · ${payload.kind || "reported"}`;
      item.append(element("strong", heading));
      if (areas.length) item.append(element("span", "Areas mentioned: " + [...new Set(areas)].join(", ")));
      if (payload.event_start) item.append(element("span", "Event time: " + stamp(payload.event_start)));
      item.append(link(payload.url, "Open source"));
      $("scan-candidates").append(item);
    }
    if (!candidates.length) $("scan-candidates").append(element("li", "No source leads were extracted in this scan."));
  } catch {
    if (scanResultsKey === key) $("scan-metrics").textContent = "Scan details are temporarily unavailable.";
  }
}
function watchScan(id) {
  watching = id;
  $("events").replaceChildren(); $("feed").hidden = false;
  feedStream?.close();
  const stream = feedStream = new EventSource(withCity("/api/scans/" + id + "/stream"));
  let last = 0;
  const line = name => event => {
    const e = JSON.parse(event.data);
    if (e.seq <= last) return;
    last = e.seq;
    const text = feedText[name] ? feedText[name](e.payload || {}) : name.replace(".", " · ").replaceAll("_", " ");
    $("events").prepend(element("li", timeOnly.format(new Date(e.ts)) + " · " + text));
    $("feed-summary").textContent = text;
  };
  for (const [agent, steps] of Object.entries(feedSteps)) for (const step of steps) stream.addEventListener(agent + "." + step, line(agent + "." + step));
  stream.addEventListener("end", () => { stream.close(); watching = null; $("feed-summary").textContent = "Scan finished. Showing the new results."; load(); });
}
async function checkScan() {
  try { meta = await get("/api/meta"); } catch { return; }
  renderFreshness();
  const scan = meta.latest_scan;
  if (scan?.status === "running" && watching !== scan.id) watchScan(scan.id);
}

// ---------------------------------------------------------------- reports (open / closed list)
function renderCounts() {
  const open = incidents.filter(i => i.lifecycle !== "RESOLVED").length;
  $("count-open").textContent = open; $("count-closed").textContent = incidents.length - open; $("count-all").textContent = incidents.length;
  document.querySelectorAll("[data-scope]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.scope === scope)));
}
function visibleReports() {
  const q = $("report-search").value.trim().toLowerCase();
  return incidents.filter(i => scope === "all" || (scope === "open") === (i.lifecycle !== "RESOLVED"))
    .filter(i => !q || [i.title, category[i.category], i.locality?.name, ...(i.localities || []).map(a => a.name_en + " " + a.name_hi)].join(" ").toLowerCase().includes(q))
    .sort((a, b) => (a.lifecycle === "RESOLVED") - (b.lifecycle === "RESOLVED") || (b.severity.score ?? 0) - (a.severity.score ?? 0)
      || Date.parse(b.last_updated_at) - Date.parse(a.last_updated_at));
}
function reportCard(i) {
  const li = element("li");
  const b = element("button", null, "report");
  b.type = "button";
  b.dataset.state = stateOf(i);
  b.setAttribute("aria-pressed", String(detail?.id === i.id));
  const head = element("span", null, "report-head");
  head.append(element("span", icon[i.category] || "•", "report-icon"), element("span", category[i.category] || i.category, "report-cat"),
    chip(lifecycle[i.lifecycle] || i.lifecycle, stateOf(i)));
  const names = (i.localities || []).map(a => a.name_en);
  const where = names.length ? names.slice(0, 3).join(", ") + (names.length > 3 ? " +" + (names.length - 3) : "") : "Location unconfirmed";
  const foot = element("span", null, "report-foot");
  foot.append(element("span", (verification[i.verification.status] || "Unverified") + (i.verification.score != null ? " · " + Math.round(i.verification.score) : "")),
    element("span", "Updated " + stamp(i.last_updated_at)));
  b.append(head, element("span", i.title, "report-title"), element("span", "📍 " + where, "report-where"), foot);
  if (i.lifecycle === "RESOLVED" && resolution[i.resolution_reason]) b.append(element("span", resolution[i.resolution_reason], "report-note"));
  b.onclick = () => selectIncident(i.id);
  li.append(b);
  return li;
}
function renderList() {
  renderCounts();
  const list = visibleReports();
  $("report-list").replaceChildren(...list.map(reportCard));
  if (!list.length) $("report-list").append(element("li", scope === "closed" ? "No closed reports yet." : incidents.length ? "No reports match." : "No reports yet. The first live scan fills this list.", "report-empty"));
  return list;
}
async function load() {
  const request = ++revision;
  try {
    meta = await get("/api/meta");
    renderFreshness();
    void renderScanResults(meta.latest_scan, citySlug);
    if (meta.latest_scan?.status === "running" && watching !== meta.latest_scan.id) watchScan(meta.latest_scan.id);
    if (!incidentViews.has(view)) return tools[view]();
    const [list, locs] = await Promise.all([
      get("/api/incidents?scope=all&when=all&include_unconfirmed=true"),
      view === "neighborhood" ? get("/api/localities") : Promise.resolve([])
    ]);
    if (request !== revision) return;
    incidents = list.incidents; areas = locs;
    const shown = renderList();
    const want = incidents.find(i => i.id === (initialId || detail?.id));
    initialId = null;
    if (want && !shown.includes(want)) { scope = "all"; renderList(); }
    if (want || shown[0]) await selectIncident((want || shown[0]).id);
    else { clearBoard(); $("message").textContent = meta.last_updated_at ? `No incident reports are currently stored for ${meta.city}. Last scanned ${stamp(meta.last_updated_at)}. Latest source leads, if any, are listed above for review.` : `No incident reports are stored for ${meta.city} yet. The first live scan is running or starting soon.`; }
  } catch (error) { if (request === revision) $("message").textContent = error.message; }
}
function clearBoard() {
  removeAreaMap();
  detail = null;
  $("story-position").textContent = "";
  $("board").replaceChildren();
}
async function selectIncident(id) {
  const request = ++revision;
  $("message").textContent = "Loading report…";
  try {
    const result = await get("/api/incidents/" + encodeURIComponent(id));
    if (request !== revision) return;
    clearBoard();
    detail = result;
    sources = [...detail.evidence_chain.sources].sort((a, b) => (Date.parse(a.published_at) || 0) - (Date.parse(b.published_at) || 0));
    $("message").textContent = "";
    document.querySelectorAll(".report").forEach(b => b.setAttribute("aria-pressed", "false"));
    renderList();
    navigation();
    render();
  } catch (error) { if (request === revision) $("message").textContent = error.message; }
}
function navigation() {
  document.querySelectorAll("[data-view]").forEach(a => {
    const query = new URLSearchParams({view: a.dataset.view, city: citySlug});
    if (detail && incidentViews.has(a.dataset.view)) { query.set("incident", detail.id); query.set("scope", scope); }
    a.href = "?" + query;
  });
  const keep = incidentViews.has(view) ? {view, scope, city: citySlug, ...(detail ? {incident: detail.id} : {})}
    : {...Object.fromEntries(params), view, city: citySlug};
  history.replaceState(null, "", "?" + new URLSearchParams(keep));
}

// ---------------------------------------------------------------- incident board
function areaStatus(area) {
  if (detail.lifecycle === "RESOLVED") return ["Resolved", resolution[detail.resolution_reason]].filter(Boolean).join(" · ");
  if (area.status === "restored") return "Restored" + (area.status_at ? " · " + stamp(area.status_at) : "");
  if (detail.kind === "planned") {
    const now = Date.parse(meta.now), what = detail.category === "road_closure" ? "closure" : "shutdown";
    if (now < Date.parse(detail.event_start)) return "Scheduled " + what;
    if (detail.event_end && now > Date.parse(detail.event_end)) return "Scheduled " + what + " window has ended";
    return "Planned " + what + " in effect";
  }
  return detail.category === "road_closure" ? "Road affected" : "Disrupted";
}
let areaMap, mapObserver;
function removeAreaMap() {
  mapObserver?.disconnect();
  areaMap?.remove();
  areaMap = null;
}
function satellite(canvas, label) {
  canvas.setAttribute("aria-label", label);
  const map = L.map(canvas, {scrollWheelZoom: false, zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false});
  L.tileLayer(...ESRI).addTo(map);
  return map;
}
function renderAreas() {
  const local = detail.localities;
  const box = panel(view === "neighborhood" ? "Affected areas" : "Your area", local.map(a => a.name_en).join(" · ") || "Area not reported", true);
  if (!local.length) return;
  const group = element("div", null, "area-buttons");
  const output = element("div", null, "area-output");
  const markers = new Map();
  output.setAttribute("aria-live", "polite");
  const choices = local.map(a => {
    const b = element("button", a.name_en);
    b.type = "button";
    b.onclick = () => choose(a);
    group.append(b);
    return b;
  });
  function choose(area) {
    choices.forEach((b, i) => b.setAttribute("aria-pressed", String(local[i] === area)));
    markers.forEach((marker, id) => marker.getElement()?.classList.toggle("selected-pin", id === area.id));
    const selected = markers.get(area.id);
    if (selected && !areaMap.getBounds().contains(selected.getLatLng())) areaMap.panTo(selected.getLatLng(), {animate: false});
    const end = detail.expected_end ? "Expected back by " + stamp(detail.expected_end) :
      detail.kind === "planned" && detail.event_end ? "Scheduled to end " + stamp(detail.event_end) : "Restoration time not reported";
    const url = area.status === "restored" ? area.status_source_url : sources.at(-1)?.url;
    output.replaceChildren(element("h3", areaStatus(area)), element("p", end), link(url, "Read notice"));
  }
  if (view === "neighborhood") {
    const points = local.map(a => {
      const known = areas.find(loc => loc.id === a.id);
      const coord = Number.isFinite(a.lat) && Number.isFinite(a.lng) ? a : known;
      return {area: a, coord, approximate: known?.source === "google_maps"};
    }).filter(p => Number.isFinite(p.coord?.lat) && Number.isFinite(p.coord?.lng));
    if (points.length) {
      const canvas = element("div", null, "area-map");
      box.append(canvas);
      areaMap = satellite(canvas, "Satellite map of affected areas");
      areaMap.fitBounds(L.latLngBounds(points.map(({coord}) => [coord.lat, coord.lng])), {padding: [35, 35], maxZoom: 14});
      for (const {area, coord, approximate} of points) {
        const pin = L.divIcon({className: "area-pin" + (approximate ? " approx-pin" : "") + (area.status === "restored" ? " restored-pin" : ""), iconSize: [22, 22], iconAnchor: [11, 11]});
        const marker = L.marker([coord.lat, coord.lng], {icon: pin, title: area.name_en, alt: area.name_en}).addTo(areaMap);
        marker.bindTooltip(element("span", area.name_en + (approximate ? " (approximate location)" : "")));
        marker.on("click", () => choose(area));
        markers.set(area.id, marker);
      }
      mapObserver = new ResizeObserver(() => { if (canvas.clientWidth) areaMap?.invalidateSize({pan: false}); });
      mapObserver.observe(canvas);
    } else box.append(element("p", "No map coordinates reported."));
    choices.forEach((b, i) => b.textContent += " · " + areaStatus(local[i]));
  }
  box.append(group, output);
  choose(local.find(a => a.id === detail.locality?.id) || local[0]);
}
function quote(source) {
  const q = element("blockquote", source.quote || "No excerpt available.");
  if (source.language) q.lang = source.language;
  return q;
}
function stance(s) { return ({supports: "Supports", origin: "Supports", contradicts: "Contradicts"})[s.stance] || s.stance || "Stance not reported"; }
function attribution(s) { return !s.independent || s.syndicated_of ? "Copy of another article" : ""; }
function sourceName(s) { return s.domain === "x.com" || s.domain === "twitter.com" ? "Post on X" : s.domain; }
function notices() {
  const box = panel("Notices", sources.length + " sources", true);
  if (!sources.length) { box.append(element("p", "No source notices available.")); return; }
  let index = sources.length - 1;
  const previous = element("button", "Previous"), next = element("button", "Next"), position = element("span");
  const controls = element("div", null, "notice-controls"), content = element("div");
  function show() {
    const s = sources[index];
    position.textContent = "Notice " + (index + 1) + " of " + sources.length + " · " + stamp(s.published_at);
    $("story-position").textContent = position.textContent;
    previous.disabled = index === 0; next.disabled = index === sources.length - 1;
    content.replaceChildren(element("h3", s.title || "Untitled notice"), element("p", [sourceName(s), s.source_class, stance(s), attribution(s)].filter(Boolean).join(" · ")), quote(s), link(s.url, "Original source"));
  }
  previous.onclick = () => { index--; show(); }; next.onclick = () => { index++; show(); };
  controls.append(previous, position, next); box.append(controls, content); show();
}
function humanTrigger(t) {
  const known = {"detected": "First detected", "detected (location unconfirmed)": "First detected (area not yet placed)", "stored": "Saved for checking",
    "another source announces the same schedule": "Another outlet reported the same schedule", "report confirms announced shutdown": "A report confirmed the announced shutdown",
    "restoration report attached": "A restoration report arrived", "announced window ended": "The announced window ended", "no support for 72h": "No new reports for 72 hours"};
  if (known[t]) return known[t];
  const m = /^verification (\w+)/.exec(t || "");
  if (m) return "Sources checked: " + (verification[m[1]] || m[1]).toLowerCase();
  return (t || "Updated").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
}
function evolution() {
  // merge consecutive steps that changed nothing visible
  const steps = [];
  for (const s of detail.evidence_chain.timeline) {
    const prev = steps.at(-1);
    const same = prev && prev.lifecycle === s.lifecycle && prev.verification_status === s.verification_status
      && JSON.stringify(prev.area_status) === JSON.stringify(s.area_status);
    if (same) prev.triggers.push(humanTrigger(s.trigger)); else steps.push({...s, triggers: [humanTrigger(s.trigger)]});
  }
  const box = panel("How this report evolved", steps.length + " stages · first detected " + stamp(detail.first_detected_at), view !== "operations");
  const stages = ["NEW", "VERIFYING", "MONITORING|VERIFIED", "ACTIONABLE", "RESOLVED"];
  const reached = new Set(detail.evidence_chain.timeline.map(s => s.lifecycle));
  const track = element("ol", null, "stage-track");
  for (const st of stages) {
    const keys = st.split("|");
    const li = element("li", keys.map(k => lifecycle[k]).join(" / "));
    li.dataset.reached = String(keys.some(k => reached.has(k)));
    if (keys.includes(detail.lifecycle)) li.dataset.current = "true";
    track.append(li);
  }
  box.append(track);
  const name = id => detail.localities.find(a => a.id === id)?.name_en || id;
  const list = element("ol", null, "evolution");
  let before = {};
  for (const step of steps) {
    const now = step.area_status || {};
    const li = element("li");
    li.dataset.state = step.lifecycle === "RESOLVED" ? "closed" : ["verified", "partially_verified"].includes(step.verification_status) ? "confirmed" : "pending";
    const head = element("div", null, "evo-head");
    head.append(element("time", stamp(step.ts)), chip(lifecycle[step.lifecycle] || step.lifecycle, li.dataset.state),
      element("span", (verification[step.verification_status] || step.verification_status) + (step.verification_score != null ? " · " + Math.round(step.verification_score) : "")));
    li.append(head, element("p", [...new Set(step.triggers)].join(" · ")));
    const changes = [];
    for (const [id, st] of Object.entries(now)) {
      if (!(id in before) && Object.keys(before).length) changes.push(["added", name(id) + " added"]);
      else if (before[id] && before[id] !== st) changes.push([st, name(id) + (st === "restored" ? " restored" : " affected again")]);
    }
    for (const id of Object.keys(before)) if (!(id in now)) changes.push(["removed", name(id) + " no longer listed"]);
    const chips = element("div", null, "evo-areas");
    for (const [id, st] of Object.entries(now)) chips.append(chip(name(id), st));
    if (changes.length) { const c = element("p", null, "evo-change"); changes.forEach(([st, text]) => c.append(chip(text, st))); li.append(c); }
    li.append(chips);
    list.append(li);
    before = now;
  }
  box.append(list);
}
function render() {
  const chain = detail.evidence_chain;
  if (view !== "operations") renderAreas();
  const status = verification[detail.verification.status] || "Verification not reported";
  const info = panel("Report overview", detail.title, true);
  info.append(element("p", (icon[detail.category] || "") + " " + category[detail.category], "label"), element("h2", detail.title), element("p", detail.description),
    element("p", status + " · " + (detail.verification.score ?? "Score unavailable")),
    element("p", "Severity · " + (detail.severity.band || "Unreported") + " · " + (detail.severity.score ?? "Score unavailable")));
  if (detail.verification.status === "needs_investigation" && chain.explanation?.[1]) info.append(element("p", chain.explanation[1]));
  if (resolution[detail.resolution_reason]) info.append(element("p", resolution[detail.resolution_reason]));
  const flags = new Set(Object.keys(flagLabels).filter(k => detail.flags[k]).map(k => flagLabels[k]));
  for (const label of flags) info.append(element("span", label, "flag"));
  evolution();
  notices();
  const recs = chain.recommendations;
  const guidance = panel("Guidance", recs.length ? recs.length + " recommendations" : "No confirmed instructions yet. We only show guidance a source states.");
  for (const r of recs) {
    guidance.append(element("h3", r.action), element("p", [r.type === "precaution" ? "General advice" : "Instruction", r.audience, r.reason].filter(Boolean).join(" · ")));
    if (r.type === "instruction") guidance.append(link(r.source_url, "Source"));
  }
  if (view !== "operations") return;
  panel("Sources", sources.length + " records").append(table(["Outlet", "Class / weight", "Stance", "Origin", "Published", "Excerpt", "Link"], sources.map(s => [sourceName(s), [s.source_class, s.weight].join(" / "), stance(s), [s.origin, attribution(s)].filter(Boolean).join(" · "), stamp(s.published_at), quote(s), link(s.url, s.title || "Read source")])));
  for (const [title, factors] of [["Verification factors", chain.verification_factors], ["Severity factors", chain.severity_factors]]) {
    panel(title, "Score contributions").append(table(["Factor", "Value", "Weight", "Contribution", "Explanation"], factors.map(f => [f.factor, f.value, f.weight, f.contribution, f.explanation])));
  }
  panel("Agent trail", chain.agent_events.length + " events").append(table(["Agent", "Step", "Payload"], chain.agent_events.map(e => [e.agent, e.step, JSON.stringify(e.payload)])));
  panel("Freshness", detail.checks.last_success_at ? "Last checked " + stamp(detail.checks.last_success_at) : "No successful check recorded").append(element("p", detail.checks.last_error || "No check error reported."));
}

// ---------------------------------------------------------------- tools: heatmap, ask, early warning
const catColor = {electricity_outage: "#f5b301", water_disruption: "#2f8fe0", road_closure: "#e2553a"};
const tools = {
  async heatmap() {
    const host = $("tool");
    const win = ["24h", "7d", "30d"].includes(params.get("window")) ? params.get("window") : "7d";
    const loose = params.get("unconfirmed") !== "0";
    const [hm, open] = await Promise.all([
      get("/api/heatmap?window=" + win + "&include_unconfirmed=" + loose),
      get("/api/incidents?scope=open&include_unconfirmed=true")
    ]);
    const counters = meta.latest_scan?.summary?.counters || {};
    const stats = element("div", null, "stats");
    const tile = (n, label) => { const t = element("div", null, "stat"); t.append(element("b", String(n)), element("span", label)); stats.append(t); };
    const placedAreas = new Set(hm.points.map(p => p.locality_id));
    tile(open.count, "open reports");
    tile(open.incidents.filter(i => ["verified", "partially_verified"].includes(i.verification.status)).length, "verified or partly verified");
    tile(placedAreas.size, "areas on this map");
    tile((counters.scrapes ?? 0) + (counters.x_posts ?? 0), "pages read in the last scan");
    const controls = element("div", null, "tool-controls");
    for (const w of ["24h", "7d", "30d"]) {
      const a = element("a", w === "24h" ? "Last 24 h" : w === "7d" ? "Last 7 days" : "Last 30 days", "pill");
      a.href = "?" + new URLSearchParams({view: "heatmap", window: w, unconfirmed: loose ? "1" : "0", city: citySlug});
      if (w === win) a.setAttribute("aria-current", "true");
      controls.append(a);
    }
    const toggle = element("a", loose ? "✓ Including unconfirmed reports" : "Verified reports only", "pill toggle");
    toggle.href = "?" + new URLSearchParams({view: "heatmap", window: win, unconfirmed: loose ? "0" : "1", city: citySlug});
    controls.append(toggle);
    const legend = element("div", null, "legend");
    for (const [c, col] of Object.entries(catColor)) { const s = element("span", icon[c] + " " + category[c]); s.style.setProperty("--dot", col); legend.append(s); }
    legend.append(element("span", "Bigger and brighter = more severe and better confirmed", "legend-note"));
    const layout = element("div", null, "heat-layout");
    const mapBox = element("div", null, "heat-map");
    const side = element("aside", null, "attention");
    side.append(element("h2", "Needs attention"));
    host.replaceChildren(stats, controls, legend, layout);
    layout.append(mapBox, side);
    removeAreaMap();
    areaMap = satellite(mapBox, "Heatmap of reports across Jaipur");
    const byArea = new Map();
    for (const p of hm.points) {
      const g = byArea.get(p.locality_id) || {lat: p.lat, lng: p.lng, weight: 0, points: [], approximate: p.approximate};
      g.weight += p.weight; g.points.push(p); byArea.set(p.locality_id, g);
    }
    const names = Object.fromEntries(hm.needs_attention.map(n => [n.locality_id, n.name]));
    for (const [id, g] of byArea) {
      const top = g.points.slice().sort((a, b) => b.weight - a.weight)[0];
      const strength = Math.min(1, g.weight);
      for (const [r, o] of [[2400, .12], [1400, .22], [700, .45]]) {
        L.circle([g.lat, g.lng], {radius: r * (0.6 + strength), stroke: false, fillColor: catColor[top.category], fillOpacity: o * (0.35 + strength), interactive: false}).addTo(areaMap);
      }
      const dot = L.circleMarker([g.lat, g.lng], {radius: 7, color: "#fff", weight: 2, fillColor: catColor[top.category], fillOpacity: 1, dashArray: g.approximate ? "3 3" : null}).addTo(areaMap);
      const tip = element("div");
      tip.append(element("strong", names[id] || id), element("div", g.points.length + " report(s)" + (g.approximate ? " · approximate location" : "")));
      dot.bindTooltip(tip);
      dot.on("click", () => { location.href = "?" + new URLSearchParams({view: "bulletin", incident: top.incident_id, scope: "all", city: citySlug}); });
    }
    if (byArea.size) areaMap.fitBounds(L.latLngBounds([...byArea.values()].map(g => [g.lat, g.lng])), {padding: [40, 40], maxZoom: 13});
    else areaMap.setView(meta.center ? [meta.center.lat, meta.center.lng] : JAIPUR, 11);
    mapObserver = new ResizeObserver(() => areaMap?.invalidateSize({pan: false}));
    mapObserver.observe(mapBox);
    const max = Math.max(...hm.needs_attention.map(n => n.score), 0.001);
    const ol = element("ol", null, "rank");
    for (const n of hm.needs_attention) {
      const li = element("li");
      const bar = element("span", null, "bar"); bar.style.setProperty("--w", (100 * n.score / max).toFixed(0) + "%");
      li.append(element("strong", n.name), element("span", n.open + " open · " + n.total + " in window"), bar);
      ol.append(li);
    }
    side.append(hm.needs_attention.length ? ol : element("p", loose ? "No reports placed on the map in this window." : "No verified reports in this window. Include unconfirmed reports to see everything the scans found."));
  },

  async ask() {
    const host = $("tool");
    const form = element("form", null, "ask-form");
    const input = element("input"); input.type = "search"; input.required = true; input.minLength = 2; input.maxLength = 500;
    const town = meta?.city || "Jaipur", townHi = cityList?.find(c => c.slug === citySlug)?.name_hi || town;
    input.placeholder = "Is there any electricity disruption in " + town + "?";
    input.setAttribute("aria-label", "Your question");
    const go = element("button", "Ask"); go.type = "submit";
    form.append(input, go);
    const examples = element("div", null, "examples");
    const samples = citySlug === "jaipur"
      ? ["Is there any electricity disruption near Vaishali Nagar?", "Any road closed in the walled city?", "कल मानसरोवर में बिजली कटौती?", "Is water supply affected in Malviya Nagar?"]
      : ["Is there any electricity disruption in " + town + "?", "Any road closed in " + town + " today?", "कल " + townHi + " में बिजली कटौती?", "Is water supply affected in " + town + "?"];
    for (const q of samples) {
      const b = element("button", q, "pill"); b.type = "button";
      b.onclick = () => { input.value = q; form.requestSubmit(); };
      examples.append(b);
    }
    const out = element("div", null, "ask-out");
    out.setAttribute("aria-live", "polite");
    host.replaceChildren(form, examples, element("p", "Answers use only reports CivicPulse has stored and checked. Each question also checks Google News through Scrapingdog for the latest coverage (5 credits); that part is shown separately and is not verified.", "note"), out);
    form.onsubmit = async event => {
      event.preventDefault();
      go.disabled = true; out.replaceChildren(element("p", "Checking stored evidence and the latest news…"));
      try {
        const r = await fetch(withCity("/api/ask"), {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({question: input.value})});
        if (r.status === 429) throw Error("Too many questions. Try again in a minute.");
        if (!r.ok) throw Error("Ask failed (" + r.status + ")");
        const a = await r.json();
        const answer = element("section", null, "card answer");
        const [head, ...lines] = a.answer.split("\n");
        answer.append(element("h2", "From verified evidence"), element("p", head, "answer-head"));
        const cites = new Map(a.citations.map(c => [c.incident_id, c.source_url]));
        const ul = element("ul", null, "answer-lines");
        for (const line of lines) {
          const id = line.split(":")[0];
          const li = element("li");
          if (cites.has(id)) { li.append(incidentLink(id, id), element("span", line.slice(id.length))); if (cites.get(id)) li.append(" ", link(cites.get(id), "source")); }
          else li.textContent = line;
          ul.append(li);
        }
        if (lines.length) answer.append(ul);
        const areaName = id => id.split("-").map(w => w[0].toUpperCase() + w.slice(1)).join(" ").replace(/^Maps /, "");
        const understood = [a.filters.category && category[a.filters.category], ...(a.filters.locality_ids || []).map(areaName), a.filters.when].filter(Boolean).join(" · ");
        answer.append(element("p", "Understood as: " + (understood || "any disruption in Jaipur") + " (" + (a.filters.parser === "llm" ? "Gemini" : "keyword rules") + ")", "note"));
        const news = element("section", null, "card coverage");
        const cov = a.latest_coverage;
        news.append(element("h2", "Latest news coverage"), element("p", cov?.label || "Not verified by CivicPulse.", "note"));
        if (cov?.items?.length) {
          const ol = element("ol", null, "coverage-list");
          for (const n of cov.items) { const li = element("li"); li.append(link(n.url, n.title), element("span", [n.outlet, stamp(n.date)].filter(Boolean).join(" · "))); ol.append(li); }
          news.append(ol);
        } else news.append(element("p", cov?.skipped ? "News lookup skipped: " + cov.skipped + "." : "No recent coverage found."));
        out.replaceChildren(answer, news);
      } catch (error) { out.replaceChildren(element("p", error.message)); }
      go.disabled = false;
    };
    if (params.get("q")) { input.value = params.get("q"); form.requestSubmit(); }
  },

  async warning() {
    const host = $("tool");
    const risk = await get("/api/risk-signals");
    const kinds = {surge: "Report surge in one area", recurrence: "Recurring disruption", citywide_surge: "Citywide surge"};
    const banner = element("p", "⚠ " + risk.label + ". These show unusual patterns in collected reports; they do not say a disruption will happen.", "banner");
    const grid = element("div", null, "signals");
    for (const s of risk.signals) {
      const card = element("article", null, "signal");
      card.dataset.kind = s.kind;
      const head = element("div", null, "signal-head");
      head.append(element("span", icon[s.category] || "•", "report-icon"), element("strong", kinds[s.kind] || s.kind), chip(s.label || "signal, not prediction", "pending"));
      card.append(head, element("h3", (category[s.category] || s.category) + " · " + s.locality_name), element("p", s.detail));
      if (s.baseline != null) {
        const meter = element("div", null, "meter");
        const max = Math.max(s.value, s.baseline, 1);
        const now = element("span", "now " + s.value, "now"); now.style.setProperty("--w", (100 * s.value / max) + "%");
        const usual = element("span", "usual " + s.baseline, "usual"); usual.style.setProperty("--w", (100 * s.baseline / max) + "%");
        meter.append(now, usual);
        card.append(meter);
      }
      const refs = element("p", "Reports: ", "refs");
      s.incident_ids.slice(0, 6).forEach((id, n) => { if (n) refs.append(", "); refs.append(incidentLink(id)); });
      card.append(refs, element("time", "Detected " + stamp(s.detected_at)));
      grid.append(card);
    }
    const how = element("details", null, "card");
    const sum = element("summary"); sum.append(element("strong", "What CivicPulse watches for"), element("span", "Three detectors run after every scan"));
    how.append(sum);
    const ul = element("ul", null, "how");
    for (const t of ["Report surge in one area: 3 or more independent reports in 3 hours, at least 3× the usual rate of the previous 7 days.",
      "Recurring disruption: 3 or more incidents of the same kind in one area within 30 days.",
      "Citywide surge: 4 or more independent reports of one kind across Jaipur in 48 hours, at least 2× the usual rate of the previous 14 days."]) ul.append(element("li", t));
    how.append(ul);
    host.replaceChildren(banner, risk.signals.length ? grid : element("p", "No risk signals right now. The detectors found nothing unusual in the reports collected so far" + (meta.last_updated_at ? " (last scan " + stamp(meta.last_updated_at) + ")." : "."), "empty"), how);
  }
};

// ---------------------------------------------------------------- state / city picker
async function setupCityPicker() {
  let data;
  try { data = await (await fetch("/api/cities", {cache: "no-store"})).json(); } catch { return; }
  cityList = data.states.flatMap(s => s.cities);
  if (!cityList.some(c => c.slug === citySlug)) citySlug = data.default;
  const stateSel = $("state-select"), citySel = $("city-select");
  const label = c => {
    if (c.last_scan_status === "running") return c.name + (c.total ? ` · scanning · ${c.total} reports` : " · scanning");
    if (!c.last_scan_at) return c.name + (c.last_scan_status === "failed" ? " · scan failed" : " · not scanned yet");
    const reports = `${c.total} report${c.total === 1 ? "" : "s"}`;
    const open = c.open ? ` · ${c.open} open` : "";
    const status = c.last_scan_status === "partial" ? " · partial scan" : c.last_scan_status === "failed" ? " · last scan failed" : "";
    return `${c.name} · ${reports}${open}${status}`;
  };
  function fillCities(state) {
    const rows = data.states.find(s => s.state === state)?.cities || [];
    citySel.replaceChildren(...rows.map(c => new Option(label(c), c.slug)));
  }
  stateSel.replaceChildren(...data.states.map(s => {
    const open = s.cities.reduce((n, c) => n + c.open, 0);
    return new Option(s.state + (open ? " (" + open + " open)" : ""), s.state);
  }));
  const here = cityList.find(c => c.slug === citySlug);
  stateSel.value = here.state; fillCities(here.state); citySel.value = citySlug;
  stateSel.onchange = () => { fillCities(stateSel.value); citySel.onchange(); };
  citySel.onchange = () => {
    citySlug = citySel.value;
    try { localStorage.setItem("civicpulse-city", citySlug); } catch { /* private mode */ }
    detail = null; initialId = null; incidents = [];
    feedStream?.close(); feedStream = null; watching = null; $("feed").hidden = true;
    $("report-search").value = "";
    navigation();
    if (view === "ask") tools.ask(); else load();
  };
}

// ---------------------------------------------------------------- wire up
document.querySelectorAll("[data-scope]").forEach(b => b.onclick = () => { scope = b.dataset.scope; const list = renderList(); navigation(); if (list.length && !list.some(i => i.id === detail?.id)) selectIncident(list[0].id); });
$("report-search").oninput = () => renderList();
$("refresh").onclick = async () => {
  const city = citySlug;
  const button = $("refresh");
  if (!meta?.manual_scan_enabled || meta.latest_scan?.status === "running") {
    await load();
    return;
  }
  const token = window.prompt("Enter the admin token to scan this city. Cancel to refresh saved results.");
  if (!token) {
    await load();
    return;
  }
  button.disabled = true;
  try {
    const response = await fetch(withCity("/api/scans"), {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Admin-Token": token},
      body: "{}"
    });
    if (!response.ok && response.status !== 409) {
      const result = await response.json();
      throw new Error(typeof result.detail === "string" ? result.detail : "Could not start the scan.");
    }
    if (citySlug === city) await load();
  } catch (error) {
    if (citySlug === city) $("scan-status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
setupCityPicker().then(() => { navigation(); load(); });
setInterval(checkScan, 90000);
