"use strict";

const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const views = {bulletin: "Resident bulletin", neighborhood: "Jaipur Area Board", operations: "Evidence Desk"};
const view = Object.hasOwn(views, params.get("view")) ? params.get("view") : "bulletin";
const category = {water_disruption: "Water supply", electricity_outage: "Power", road_closure: "Road / traffic"};
const verification = {verified: "Verified", partially_verified: "Partly verified", needs_investigation: "Needs confirmation", conflicting: "Conflicting reports", unverified: "Unverified"};
const resolution = {resolution_evidence: "Restored (confirmed)", schedule_ended: "Scheduled window ended", expired_unverified: "Expired (no recent reports)"};
const flagLabels = {partially_restored: "Partly restored", restoration_overdue: "Past expected restoration", contradictory: "Conflicting reports", needs_review: "Conflicting reports", stale: "No recent update", confirmed_by_notice: "Confirmed by a report"};
const formatter = new Intl.DateTimeFormat("en-IN", {dateStyle:"medium", timeStyle:"short", timeZone:"Asia/Kolkata"});
const stamp = value => value && Number.isFinite(Date.parse(value)) ? formatter.format(new Date(value)) + " IST" : "Time not reported";
let meta, areas = [], detail, sources = [], revision = 0, stream;
let initialId = params.get("incident");
$("past").checked = params.get("past") === "1";
document.body.dataset.concept = view;
document.title = views[view] + " · CivicPulse";
$("title").textContent = views[view];
document.querySelector('[data-view="' + view + '"]').setAttribute("aria-current", "page");

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function link(url, text) {
  if (!url || !URL.canParse(url) || !["https:", "http:"].includes(new URL(url).protocol)) return element("span", "Source link unavailable");
  const a = element("a", text);
  a.href = url;
  return a;
}
function panel(title, subtitle, open = false) {
  const box = element("details", null, "card");
  box.open = open;
  const summary = element("summary");
  summary.append(element("strong", title), element("span", subtitle));
  box.append(summary);
  $("board").append(box);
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
async function get(path) {
  const r = await fetch(path + (path.includes("?") ? "&" : "?") + "mode=demo", {cache:"no-store"});
  if (!r.ok) throw Error("Request failed (" + r.status + ")");
  return r.json();
}
function clearBoard() {
  removeAreaMap();
  detail = null;
  $("story-position").textContent = "";
  $("board").replaceChildren();
}
function navigation() {
  document.querySelectorAll("[data-view]").forEach(a => {
    const query = new URLSearchParams({view:a.dataset.view});
    if (detail) query.set("incident", detail.id);
    if ($("past").checked) query.set("past", "1");
    a.href = "?" + query;
  });
}
async function refresh() {
  const request = ++revision;
  clearBoard();
  $("incident").replaceChildren();
  $("incident").disabled = true;
  $("message").textContent = "Loading incidents…";
  try {
    const [metadata, list, locations] = await Promise.all([
      get("/api/meta"), get("/api/incidents" + ($("past").checked ? "?when=all&include_resolved=true" : "")),
      view === "neighborhood" ? get("/api/localities") : Promise.resolve([])
    ]);
    if (request !== revision) return;
    meta = metadata; areas = locations;
    $("badge").textContent = meta.badge;
    $("badge").hidden = !meta.badge;
    $("city").textContent = meta.city;
    for (const i of list.incidents) $("incident").add(new Option([i.title, category[i.category], verification[i.verification.status]].filter(Boolean).join(" · "), i.id));
    if (list.incidents.some(i => i.id === initialId)) $("incident").value = initialId;
    initialId = null;
    $("incident").disabled = !list.incidents.length;
    if (list.incidents.length) await selectIncident();
    else { $("message").textContent = "No incidents in this view. Run a demo scan to check."; navigation(); }
  } catch (error) { if (request === revision) $("message").textContent = error.message; }
}
async function selectIncident() {
  const request = ++revision;
  clearBoard();
  $("message").textContent = "Loading incident…";
  try {
    const result = await get("/api/incidents/" + encodeURIComponent($("incident").value));
    if (request !== revision) return;
    detail = result;
    sources = [...detail.evidence_chain.sources].sort((a,b) => (Date.parse(a.published_at) || 0) - (Date.parse(b.published_at) || 0));
    $("message").textContent = "";
    navigation();
    render();
  } catch (error) { if (request === revision) $("message").textContent = error.message; }
}
function areaStatus(area) {
  if (detail.lifecycle === "RESOLVED") return ["Resolved", resolution[detail.resolution_reason]].filter(Boolean).join(" · ");
  if (area.status === "restored") return "Restored" + (area.status_at ? " · " + stamp(area.status_at) : "");
  if (detail.kind === "planned") return Date.parse(meta.now) < Date.parse(detail.event_start) ? "Scheduled" : "Planned shutdown in effect";
  return "Disrupted";
}
let areaMap, mapObserver;
function removeAreaMap() {
  mapObserver?.disconnect();
  areaMap?.remove();
  areaMap = null;
}
function renderAreas() {
  const local = detail.localities;
  const box = panel(view === "neighborhood" ? "Affected areas" : "Your area", local.map(a=>a.name_en).join(" · ") || "Area not reported", true);
  if (!local.length) return;
  const group = element("div", null, "area-buttons");
  const output = element("div", null, "area-output");
  const markers = new Map();
  output.setAttribute("aria-live","polite");
  const choices = local.map(a => {
    const b = element("button", a.name_en);
    b.onclick = () => choose(a);
    group.append(b);
    return b;
  });
  function choose(area) {
    choices.forEach((b,i) => b.setAttribute("aria-pressed", String(local[i] === area)));
    markers.forEach((marker,id) => marker.getElement()?.classList.toggle("selected-pin", id === area.id));
    const selected = markers.get(area.id);
    if (selected && !areaMap.getBounds().contains(selected.getLatLng())) areaMap.panTo(selected.getLatLng(), {animate:false});
    const end = detail.expected_end ? "Expected back by " + stamp(detail.expected_end) :
      detail.kind === "planned" && detail.event_end ? "Scheduled to end " + stamp(detail.event_end) : "Restoration time not reported";
    const url = area.status === "restored" ? area.status_source_url : sources.at(-1)?.url;
    output.replaceChildren(element("h3", areaStatus(area)), element("p", end), link(url,"Read notice"));
  }
  if (view === "neighborhood") {
    const points = local.map(a => {
      const coord = Number.isFinite(a.lat) && Number.isFinite(a.lng) ? a : areas.find(loc=>loc.id===a.id);
      return {area:a, coord};
    }).filter(p=>Number.isFinite(p.coord?.lat) && Number.isFinite(p.coord?.lng));
    if (points.length) {
      const canvas = element("div", null, "area-map");
      canvas.setAttribute("aria-label","Satellite map of affected areas");
      const warning = element("p", "Some map imagery could not load. Area controls are available below.");
      warning.hidden = true;
      box.append(canvas, warning);
      areaMap = L.map(canvas, {scrollWheelZoom:false, zoomAnimation:false, fadeAnimation:false, markerZoomAnimation:false});
      const tiles = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
        maxZoom:19, attribution:'Imagery &copy; <a href="https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9">Esri and its imagery providers</a>'
      });
      tiles.on("tileerror", () => { warning.hidden = false; });
      tiles.on("loading", () => { warning.hidden = true; });
      tiles.addTo(areaMap);
      const bounds = L.latLngBounds(points.map(({coord}) => [coord.lat, coord.lng]));
      areaMap.fitBounds(bounds, {padding:[35,35],maxZoom:14});
      for (const {area,coord} of points) {
        const icon = L.divIcon({className:"area-pin",iconSize:[22,22],iconAnchor:[11,11]});
        const marker = L.marker([coord.lat,coord.lng], {icon,title:area.name_en,alt:area.name_en}).addTo(areaMap);
        marker.getElement().setAttribute("aria-label",area.name_en);
        marker.bindTooltip(element("span",area.name_en));
        marker.on("click",()=>choose(area));
        markers.set(area.id,marker);
      }
      mapObserver = new ResizeObserver(() => { if (canvas.clientWidth) areaMap?.invalidateSize({pan:false}); });
      mapObserver.observe(canvas);
    } else box.append(element("p","No map coordinates reported."));
    choices.forEach((b,i) => b.textContent += " · " + areaStatus(local[i]));
  }
  box.append(group, output);
  choose(local.find(a=>a.id===detail.locality?.id) || local[0]);
}
function quote(source) {
  const q = element("blockquote", source.quote || "No excerpt available.");
  if (source.language) q.lang = source.language;
  return q;
}
function stance(s) { return ({supports:"Supports",origin:"Supports",contradicts:"Contradicts"})[s.stance] || s.stance || "Stance not reported"; }
function attribution(s) { return !s.independent || s.syndicated_of ? "Copy of another article" : ""; }
function notices() {
  const box = panel("Notices", sources.length + " sources", true);
  if (!sources.length) {box.append(element("p","No source notices available."));return;}
  let index = sources.length - 1;
  const previous = element("button","Previous"), next = element("button","Next"), position = element("span");
  const controls = element("div",null,"notice-controls"), content = element("div");
  function show() {
    const s = sources[index];
    position.textContent = "Notice " + (index+1) + " of " + sources.length + " · " + stamp(s.published_at);
    $("story-position").textContent = position.textContent;
    previous.disabled = index === 0; next.disabled = index === sources.length-1;
    content.replaceChildren(element("h3",s.title || "Untitled notice"), element("p",[s.domain,s.source_class,s.weight,stance(s),attribution(s)].filter(v=>v!=="" && v!=null).join(" · ")),quote(s),link(s.url,"Original source"));
  }
  previous.onclick = () => {index--;show();}; next.onclick = () => {index++;show();};
  controls.append(previous,position,next); box.append(controls,content); show();
}
function render() {
  const chain = detail.evidence_chain;
  if (view !== "operations") renderAreas();
  const status = verification[detail.verification.status] || "Verification not reported";
  const info = panel("Incident overview", detail.title, true);
  info.append(element("p",category[detail.category],"label"),element("h2",detail.title),element("p",detail.description),
    element("p",status + " · " + (detail.verification.score ?? "Score unavailable")),
    element("p","Severity · " + (detail.severity.band || "Unreported") + " · " + (detail.severity.score ?? "Score unavailable")));
  if (detail.verification.status === "needs_investigation" && chain.explanation?.[1]) info.append(element("p",chain.explanation[1]));
  if (resolution[detail.resolution_reason]) info.append(element("p",resolution[detail.resolution_reason]));
  const flags = new Set(Object.keys(flagLabels).filter(k=>detail.flags[k]).map(k=>flagLabels[k]));
  for (const label of flags) info.append(element("span",label,"flag"));
  notices();
  const recs = chain.recommendations;
  const guidance = panel("Guidance", recs.length ? recs.length + " recommendations" : "No confirmed instructions yet. We only show guidance a source states.");
  for (const r of recs) {
    guidance.append(element("h3",r.action), element("p", [r.type==="precaution"?"General advice":"Instruction",r.audience,r.reason].filter(Boolean).join(" · ")));
    if (r.type === "instruction") guidance.append(link(r.source_url,"Source"));
  }
  if (view !== "operations") return;
  panel("Sources",sources.length + " records").append(table(["Outlet","Class / weight","Stance","Origin","Published","Excerpt","Link"],sources.map(s=>[s.domain,[s.source_class,s.weight].join(" / "),stance(s),[s.origin,attribution(s)].filter(Boolean).join(" · "),stamp(s.published_at),quote(s),link(s.url,s.title || "Read source")])));
  for (const [title, factors] of [["Verification factors",chain.verification_factors],["Severity factors",chain.severity_factors]]) {
    panel(title,"Score contributions").append(table(["Factor","Value","Weight","Contribution","Explanation"],factors.map(f=>[f.factor,f.value,f.weight,f.contribution,f.explanation])));
  }
  panel("History", chain.timeline.length + " updates").append(table(["Time","Lifecycle","Verification","Trigger"],chain.timeline.map(t=>[stamp(t.ts),t.lifecycle,verification[t.verification_status] || t.verification_status,t.trigger])));
  panel("Agent trail",chain.agent_events.length + " events").append(table(["Agent","Step","Payload"],chain.agent_events.map(e=>[e.agent,e.step,JSON.stringify(e.payload)])));
  panel("Freshness", detail.checks.last_success_at ? "Last checked " + stamp(detail.checks.last_success_at) : "No successful check recorded").append(element("p",detail.checks.last_error || "No check error reported."));
}
const feedSteps = {
  discovery: ["queries","search_done","search_failed","page_fetched","fetch_failed","extract_skipped","quote_not_found","candidate","invalid_items_dropped","done"],
  verification: ["start","search_done","search_failed","no_new_sources","quote_not_found","stance","stance_skipped","invalid_items_dropped","scored"],
  recommendation: ["start","instruction_dropped","instructions_skipped","saved"],
  orchestrator: ["scan_started","incident_created","incident_attached","budget_reached","deadline_reached","scan_finished","scan_failed"],
  risk: ["signal"]
};
async function runScan() {
  $("play").disabled = true;
  $("scan-status").textContent = "Starting demo scan…";
  try {
    const response = await fetch("/api/scans?mode=demo", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({mode:"demo"})});
    if (!response.ok && response.status !== 409) throw Error("Scan request failed (" + response.status + ")");
    const scan = await response.json();
    const url = new URL(scan.stream_url, location.origin);
    if (url.origin !== location.origin || url.searchParams.get("mode") !== "demo") throw Error("Another scan is active outside demo mode.");
    $("events").replaceChildren(); $("feed").hidden = false; $("feed").open = true;
    $("scan-status").textContent = response.status === 409 ? "Joined running scan" : "Scan running";
    stream = new EventSource(url);
    let last = 0;
    function line(event) {
      const e = JSON.parse(event.data);
      if (e.seq <= last) return;
      last = e.seq;
      $("events").append(element("li",[stamp(e.ts), e.agent, e.step, e.incident_id].filter(Boolean).join(" · ")));
    }
    for (const [agent, steps] of Object.entries(feedSteps)) for (const step of steps) stream.addEventListener(agent+"."+step,line);
    stream.onopen = () => { $("scan-status").textContent = "Scan feed connected"; };
    stream.onerror = () => {
      if (stream.readyState === EventSource.CLOSED) { $("scan-status").textContent = "Scan feed closed. Run scan to reconnect."; $("play").disabled = false; }
      else $("scan-status").textContent = "Reconnecting to scan feed…";
    };
    stream.addEventListener("end", async event => {
      stream.close();
      $("scan-status").textContent = "Scan " + JSON.parse(event.data).status;
      initialId = null;
      await refresh();
      $("play").disabled = false;
    });
  } catch (error) { $("scan-status").textContent = error.message; $("play").disabled = false; }
}
$("incident").onchange = selectIncident;
$("past").onchange = refresh;
$("play").onclick = runScan;
refresh();
