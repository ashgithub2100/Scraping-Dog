"""HTTP API for the external frontend. See docs/API.md for examples of every response."""
from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from datetime import timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select
from sse_starlette.sse import EventSourceResponse

from app.agents import orchestrator
from app.agents.common import CATEGORIES
from app.api import serialize as ser
from app.config import get_settings
from app.db.models import AgentEvent, Incident, IncidentLocality, RiskSignal, Scan
from app.db.session import get_engine
from app.scoring.lifecycle import ACTIVE, RESOLVED
from app.services import ask as ask_service
from app.services.clock import Clock, from_db
from app.services.transport import CassetteStore, LiveTransport, ReplayTransport

router = APIRouter(prefix="/api")
ReadMode = Optional[Literal["demo", "live"]]


def resolve_mode(mode: str | None) -> str:
    m = mode or get_settings().civicpulse_mode
    return "demo" if m == "demo" else "live"


def read_clock(mode: str) -> Clock:
    if mode == "demo":
        return Clock(CassetteStore(get_settings().demo_scenario).recorded_at)
    return Clock()


# ------------------------------------------------------------------ meta

@router.get("/health")
def health() -> dict:
    s = get_settings()
    store = CassetteStore(s.demo_scenario)
    return {
        "ok": True, "default_mode": s.civicpulse_mode,
        "scrapingdog_key_present": bool(s.scrapingdog_api_key), "gemini_key_present": bool(s.gemini_api_key),
        "admin_token_set": bool(s.admin_token), "llm_model": s.gemini_model,
        "demo": {"scenario": s.demo_scenario, "cassette_entries": len(store.entries),
                 "recorded_at": store.recorded_at, "synthetic": store.meta.get("synthetic")},
        "running_scan": orchestrator.current_scan(),
    }


@router.get("/meta")
def meta(mode: ReadMode = None) -> dict:
    m = resolve_mode(mode)
    s = get_settings()
    store = CassetteStore(s.demo_scenario)
    clock = read_clock(m)
    badge = None
    if m == "demo":
        when = clock.now().strftime('%d %b %Y, %I:%M %p')
        if store.meta.get("synthetic"):
            badge = f"Replaying synthetic demo data as of {when}"
        elif store.meta.get("labels") == "hand":
            badge = f"Replaying real {s.city} pages (incidents labeled by hand) as of {when}"
        else:
            badge = f"Replaying recorded real data captured {when}"
    return {"mode": m, "now": clock.now().isoformat(), "clock_frozen": clock.frozen, "badge": badge,
            "scenario": store.meta if m == "demo" else None, "categories": list(CATEGORIES), "city": s.city}


@router.get("/localities")
def localities() -> list[dict]:
    from app.services.gazetteer import get_gazetteer
    return [l.as_dict() for l in get_gazetteer().all()]


# ------------------------------------------------------------------ scans

class ScanRequest(BaseModel):
    mode: Literal["demo", "live", "record"] | None = None
    categories: list[Literal["water_disruption", "electricity_outage", "road_closure"]] | None = None


@router.post("/scans", status_code=202)
async def create_scan(body: ScanRequest, x_admin_token: str | None = Header(default=None)) -> JSONResponse:
    s = get_settings()
    mode = body.mode or s.civicpulse_mode
    if mode in ("live", "record"):  # review R5: live scans spend credits
        if not s.admin_token or x_admin_token != s.admin_token:
            raise HTTPException(401, "Live and record scans need the X-Admin-Token header (set ADMIN_TOKEN in .env).")
    try:
        scan_id, db_mode = await orchestrator.start_scan(mode, body.categories)
    except orchestrator.ScanBusy as busy:
        return JSONResponse(status_code=409, content={
            "detail": "A scan is already running; attach to its stream.", "scan_id": busy.scan_id, "mode": busy.mode,
            "stream_url": f"/api/scans/{busy.scan_id}/stream?mode={busy.mode}"})
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return JSONResponse(status_code=202, content={
        "scan_id": scan_id, "mode": db_mode, "stream_url": f"/api/scans/{scan_id}/stream?mode={db_mode}",
        "events_url": f"/api/scans/{scan_id}/events?mode={db_mode}"})


@router.get("/scans")
def list_scans(mode: ReadMode = None, limit: int = Query(20, le=100)) -> list[dict]:
    with Session(get_engine(resolve_mode(mode))) as s:
        rows = s.exec(select(Scan).order_by(Scan.id.desc()).limit(limit)).all()
        return [ser.scan_json(r) for r in rows]


@router.get("/scans/{scan_id}")
def get_scan(scan_id: int, mode: ReadMode = None) -> dict:
    with Session(get_engine(resolve_mode(mode))) as s:
        scan = s.get(Scan, scan_id)
        if not scan:
            raise HTTPException(404, "scan not found")
        return ser.scan_json(scan)


@router.get("/scans/{scan_id}/events")
def scan_events(scan_id: int, mode: ReadMode = None, after: int = 0) -> dict:
    """Polling alternative to the SSE stream: events with seq > after."""
    with Session(get_engine(resolve_mode(mode))) as s:
        scan = s.get(Scan, scan_id)
        if not scan:
            raise HTTPException(404, "scan not found")
        rows = s.exec(select(AgentEvent).where(AgentEvent.scan_id == scan_id, AgentEvent.seq > after)
                      .order_by(AgentEvent.seq)).all()
        return {"scan": ser.scan_json(scan), "events": [ser.event_json(e) for e in rows]}


@router.get("/scans/{scan_id}/stream")
async def scan_stream(scan_id: int, request: Request, mode: ReadMode = None, after: int = 0):
    """Server-Sent Events. Each message: event=<agent>.<step>, data=<event JSON>. Ends with event=end."""
    db_mode = resolve_mode(mode)
    engine = get_engine(db_mode)
    with Session(engine) as s:
        if not s.get(Scan, scan_id):
            raise HTTPException(404, "scan not found")

    async def gen():
        last = after
        idle = 0
        while True:
            if await request.is_disconnected():
                return
            with Session(engine) as s:
                rows = s.exec(select(AgentEvent).where(AgentEvent.scan_id == scan_id, AgentEvent.seq > last)
                              .order_by(AgentEvent.seq)).all()
                scan = s.get(Scan, scan_id)
                finished = scan is None or scan.status != "running"
            for e in rows:
                last = e.seq
                yield {"event": f"{e.agent}.{e.step}", "id": str(e.seq),
                       "data": json.dumps(ser.event_json(e), ensure_ascii=False)}
            if finished and not rows:
                yield {"event": "end", "data": json.dumps({"scan_id": scan_id, "status": scan.status if scan else None})}
                return
            idle = 0 if rows else idle + 1
            await asyncio.sleep(0.3)

    return EventSourceResponse(gen(), ping=15)


# ------------------------------------------------------------------ incidents

@router.get("/incidents")
def list_incidents(
    mode: ReadMode = None,
    category: Optional[str] = None,
    kind: Optional[Literal["reported", "planned"]] = None,
    status: Optional[str] = Query(None, description="verification status"),
    lifecycle: Optional[str] = None,
    when: Literal["now", "tomorrow", "all"] = "all",
    include_resolved: bool = False,
    include_unconfirmed: bool = False,
) -> dict:
    m = resolve_mode(mode)
    now = read_clock(m).now()
    with Session(get_engine(m)) as s:
        stmt = select(Incident)
        if not include_resolved:
            stmt = stmt.where(Incident.lifecycle != RESOLVED)
        if not include_unconfirmed:
            stmt = stmt.where(Incident.locality_id.is_not(None))
        if category:
            stmt = stmt.where(Incident.category == category)
        if kind:
            stmt = stmt.where(Incident.kind == kind)
        if status:
            stmt = stmt.where(Incident.verification_status == status)
        if lifecycle:
            stmt = stmt.where(Incident.lifecycle == lifecycle)
        rows = s.exec(stmt.order_by(Incident.severity_score.desc(), Incident.id)).all()
        tomorrow = (now + timedelta(days=1)).date()
        if when == "tomorrow":
            rows = [i for i in rows if i.event_start and from_db(i.event_start).date() == tomorrow]
        elif when == "now":
            rows = [i for i in rows if not (i.event_start and from_db(i.event_start) > now and i.kind == "planned")]
        return {"as_of": now.isoformat(), "count": len(rows), "incidents": [ser.incident_summary(s, i) for i in rows]}


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, mode: ReadMode = None) -> dict:
    with Session(get_engine(resolve_mode(mode))) as s:
        inc = s.get(Incident, incident_id)
        if not inc:
            raise HTTPException(404, "incident not found")
        return ser.incident_detail(s, inc)


@router.get("/unconfirmed")
def unconfirmed(mode: ReadMode = None) -> dict:
    with Session(get_engine(resolve_mode(mode))) as s:
        rows = s.exec(select(Incident).where(Incident.locality_id.is_(None), Incident.lifecycle != RESOLVED)
                      .order_by(Incident.id)).all()
        return {"count": len(rows), "incidents": [ser.incident_summary(s, i) for i in rows]}


@router.get("/heatmap")
def heatmap(mode: ReadMode = None, window: Literal["24h", "7d", "30d"] = "7d") -> dict:
    """Points weighted by severity x verification confidence; verified/partially verified only."""
    m = resolve_mode(mode)
    now = read_clock(m).now()
    span = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}[window]
    from app.services.gazetteer import get_gazetteer
    gz = get_gazetteer()
    with Session(get_engine(m)) as s:
        rows = s.exec(select(Incident).where(Incident.verification_status.in_(["verified", "partially_verified"]),
                                             Incident.locality_id.is_not(None))).all()
        points, ranking = [], defaultdict(float)
        for inc in rows:
            at = from_db(inc.event_start or inc.first_detected_at)
            if not at or at < now - span or at > now + timedelta(days=2):
                continue
            w = round(((inc.severity_score or 40) / 100) * ((inc.verification_score or 0) / 100), 3)
            locs = s.exec(select(IncidentLocality.locality_id).where(IncidentLocality.incident_id == inc.id)).all()
            for lid in locs:
                loc = gz.get(lid)
                if loc:
                    points.append({"lat": loc.lat, "lng": loc.lng, "weight": w, "incident_id": inc.id,
                                   "locality_id": lid, "category": inc.category})
                    ranking[lid] += w
        top = sorted(ranking.items(), key=lambda kv: -kv[1])[:10]
        return {"as_of": now.isoformat(), "window": window, "points": points,
                "needs_attention": [{"locality_id": k, "name": gz.get(k).name_en if gz.get(k) else k,
                                     "score": round(v, 3)} for k, v in top]}


@router.get("/risk-signals")
def risk_signals(mode: ReadMode = None) -> dict:
    with Session(get_engine(resolve_mode(mode))) as s:
        rows = s.exec(select(RiskSignal).where(RiskSignal.active == True).order_by(RiskSignal.id)).all()  # noqa: E712
        return {"label": "Risk signals are not predictions", "signals": [ser.risk_json(r) for r in rows]}


# ------------------------------------------------------------------ ask

class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    mode: Literal["demo", "live"] | None = None


_ask_hits: dict[str, deque] = defaultdict(deque)


def _rate_limited(ip: str) -> bool:
    limit = get_settings().ask_rate_limit_per_minute
    q = _ask_hits[ip]
    now = time.monotonic()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


@router.post("/ask")
async def ask(body: AskRequest, request: Request) -> dict:
    ip = request.client.host if request.client else "unknown"
    if _rate_limited(ip):
        raise HTTPException(429, "Too many questions; try again in a minute.")
    m = resolve_mode(body.mode)
    clock = read_clock(m)
    transport = ReplayTransport(CassetteStore(get_settings().demo_scenario)) if m == "demo" else LiveTransport()
    filters = await ask_service.llm_parse(body.question, transport, clock) or ask_service.rule_parse(body.question)
    with Session(get_engine(m)) as s:
        found = ask_service.find_incidents(s, filters, clock.now())
        answer = ask_service.compose_answer(s, found, filters, clock.now())
    return {"question": body.question, "filters": filters, **answer, "as_of": clock.now().isoformat()}
