"""HTTP API for the frontend. LIVE data only: every read serves the live database that the
collector (python -m app.collector) fills with real Scrapingdog + Gemini scans. A `mode` query
parameter sent by older frontends is ignored. See docs/API.md for examples of every response."""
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
from app.services.city import all_cities, current
from app.services.clock import Clock, from_db
from app.services.transport import LiveTransport

router = APIRouter(prefix="/api")
DB = "live"


def last_scans(s: Session) -> dict:
    latest = s.exec(select(Scan).where(Scan.city == current().slug).order_by(Scan.started_at.desc(), Scan.id.desc())).first()
    done = s.exec(select(Scan).where(Scan.city == current().slug, Scan.status.in_(["completed", "partial"]))
                  .order_by(Scan.started_at.desc(), Scan.id.desc())).first()
    return {"latest_scan": ser.scan_json(latest) if latest else None,
            "last_updated_at": ser.iso(done.finished_at) if done else None}


# ------------------------------------------------------------------ meta

@router.get("/health")
def health() -> dict:
    from app.services.llm import model_chain
    s = get_settings()
    with Session(get_engine(DB)) as db:
        scans = last_scans(db)
    return {
        "ok": True, "mode": "live",
        "scrapingdog_key_present": bool(s.scrapingdog_api_key), "gemini_key_present": bool(s.gemini_api_key),
        "admin_token_set": bool(s.admin_token), "llm_models": model_chain(),
        "running_scan": orchestrator.current_scan() or orchestrator.running_scan_elsewhere(DB),
        **scans,
    }


@router.get("/meta")
def meta() -> dict:
    """`now` is the real time; `last_updated_at` is when the last scan finished (show "Updated HH:MM")."""
    s = get_settings()
    with Session(get_engine(DB)) as db:
        scans = last_scans(db)
    c = current()
    return {"mode": "live", "now": ser.iso(Clock().now()), "categories": list(CATEGORIES), "city": c.name,
            "city_slug": c.slug, "state": c.state, "center": {"lat": c.lat, "lng": c.lng},
            "scan_interval_minutes": s.scheduler_interval_minutes,
            "manual_scan_enabled": bool(s.admin_token and s.scrapingdog_api_key and s.gemini_api_key),
            **scans}


@router.get("/localities")
def localities() -> list[dict]:
    from app.services.gazetteer import get_gazetteer
    return [l.as_dict() for l in get_gazetteer().all()]


@router.get("/cities")
def cities() -> dict:
    """Every covered city, grouped by state, with open / total report counts and the last scan time."""
    from sqlalchemy import case, func
    with Session(get_engine(DB)) as s:
        counts = {c: (int(o or 0), int(t or 0)) for c, o, t in s.exec(
            select(Incident.city, func.sum(case((Incident.lifecycle != RESOLVED, 1), else_=0)), func.count())
            .group_by(Incident.city)).all()}
        ranked = select(Scan.id, func.row_number().over(
            partition_by=Scan.city, order_by=(Scan.started_at.desc(), Scan.id.desc())
        ).label("rank"))
        latest = ranked.subquery()
        finished = ranked.where(Scan.status.in_(["completed", "partial"])).subquery()
        latest_by_city = {scan.city: scan for scan in s.exec(
            select(Scan).join(latest, Scan.id == latest.c.id).where(latest.c.rank == 1))}
        latest_finished_by_city = {scan.city: scan for scan in s.exec(
            select(Scan).join(finished, Scan.id == finished.c.id).where(finished.c.rank == 1))}
    states: dict[str, list[dict]] = defaultdict(list)
    for c in all_cities().values():
        o, t = counts.get(c.slug, (0, 0))
        latest = latest_by_city.get(c.slug)
        finished = latest_finished_by_city.get(c.slug)
        states[c.state].append({**c.as_dict(), "open": o, "total": t,
                                "last_scan_at": ser.iso(finished.finished_at) if finished else None,
                                "last_scan_status": latest.status if latest else None})
    return {"default": "jaipur",
            "states": [{"state": st, "cities": sorted(rows, key=lambda r: r["name"])} for st, rows in sorted(states.items())]}


# ------------------------------------------------------------------ scans

class ScanRequest(BaseModel):
    categories: list[Literal["water_disruption", "electricity_outage", "road_closure"]] | None = None


@router.post("/scans", status_code=202)
async def create_scan(body: ScanRequest, x_admin_token: str | None = Header(default=None)) -> JSONResponse:
    """Manual live scan, admin only (it spends credits). Normally the collector runs scans by itself."""
    s = get_settings()
    if not s.admin_token or x_admin_token != s.admin_token:  # review R5: live scans spend credits
        raise HTTPException(401, "Scans need the X-Admin-Token header (set ADMIN_TOKEN in .env). "
                                 "The collector (python -m app.collector) runs scans automatically.")
    try:
        scan_id, db_mode = await orchestrator.start_scan("live", body.categories, city=current().slug)
    except orchestrator.ScanBusy as busy:
        return JSONResponse(status_code=409, content={
            "detail": "A scan is already running; attach to its stream.", "scan_id": busy.scan_id,
            "stream_url": f"/api/scans/{busy.scan_id}/stream"})
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return JSONResponse(status_code=202, content={
        "scan_id": scan_id, "stream_url": f"/api/scans/{scan_id}/stream",
        "events_url": f"/api/scans/{scan_id}/events"})


@router.get("/scans")
def list_scans(limit: int = Query(20, le=100)) -> list[dict]:
    with Session(get_engine(DB)) as s:
        rows = s.exec(select(Scan).where(Scan.city == current().slug).order_by(Scan.started_at.desc(), Scan.id.desc()).limit(limit)).all()
        return [ser.scan_json(r) for r in rows]


@router.get("/scans/{scan_id}")
def get_scan(scan_id: int) -> dict:
    with Session(get_engine(DB)) as s:
        scan = s.get(Scan, scan_id)
        if not scan or scan.city != current().slug:
            raise HTTPException(404, "scan not found")
        return ser.scan_json(scan)


@router.get("/scans/{scan_id}/events")
def scan_events(scan_id: int, after: int = 0) -> dict:
    """Polling alternative to the SSE stream: events with seq > after."""
    with Session(get_engine(DB)) as s:
        scan = s.get(Scan, scan_id)
        if not scan or scan.city != current().slug:
            raise HTTPException(404, "scan not found")
        rows = s.exec(select(AgentEvent).where(AgentEvent.scan_id == scan_id, AgentEvent.seq > after)
                      .order_by(AgentEvent.seq)).all()
        return {"scan": ser.scan_json(scan), "events": [ser.event_json(e) for e in rows]}


@router.get("/scans/{scan_id}/stream")
async def scan_stream(scan_id: int, request: Request, after: int = 0):
    """Server-Sent Events. Each message: event=<agent>.<step>, data=<event JSON>. Ends with event=end.
    Works for scans the collector runs too (it reads the shared database)."""
    engine = get_engine(DB)
    with Session(engine) as s:
        scan = s.get(Scan, scan_id)
        if not scan or scan.city != current().slug:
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
                if scan is None or scan.city != current().slug:
                    return
                finished = scan.status != "running"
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
    category: Optional[str] = None,
    kind: Optional[Literal["reported", "planned"]] = None,
    status: Optional[str] = Query(None, description="verification status"),
    lifecycle: Optional[str] = None,
    when: Literal["now", "tomorrow", "all"] = "all",
    include_resolved: bool = False,
    include_unconfirmed: bool = False,
    scope: Optional[Literal["open", "closed", "all"]] = Query(
        None, description="open = not resolved, closed = resolved, all = both (overrides include_resolved)"),
) -> dict:
    now = Clock().now()
    with Session(get_engine(DB)) as s:
        stmt = select(Incident).where(Incident.city == current().slug)
        if scope == "open" or (scope is None and not include_resolved):
            stmt = stmt.where(Incident.lifecycle != RESOLVED)
        elif scope == "closed":
            stmt = stmt.where(Incident.lifecycle == RESOLVED)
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
def get_incident(incident_id: str) -> dict:
    with Session(get_engine(DB)) as s:
        inc = s.get(Incident, incident_id)
        if not inc:
            raise HTTPException(404, "incident not found")
        return ser.incident_detail(s, inc)


@router.get("/unconfirmed")
def unconfirmed() -> dict:
    with Session(get_engine(DB)) as s:
        rows = s.exec(select(Incident).where(Incident.city == current().slug, Incident.locality_id.is_(None),
                                            Incident.lifecycle != RESOLVED)
                      .order_by(Incident.id)).all()
        return {"count": len(rows), "incidents": [ser.incident_summary(s, i) for i in rows]}


@router.get("/heatmap")
def heatmap(window: Literal["24h", "7d", "30d"] = "7d", include_unconfirmed: bool = False) -> dict:
    """Points weighted by severity x verification confidence. Verified / partially verified only, unless
    include_unconfirmed (adds needs_investigation and unverified; their low scores keep them faint)."""
    statuses = ["verified", "partially_verified"] + (["needs_investigation", "unverified"] if include_unconfirmed else [])
    now = Clock().now()
    span = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}[window]
    from app.services.gazetteer import get_gazetteer
    gz = get_gazetteer()
    with Session(get_engine(DB)) as s:
        rows = s.exec(select(Incident).where(Incident.city == current().slug, Incident.verification_status.in_(statuses),
                                             Incident.locality_id.is_not(None))).all()
        points, ranking = [], defaultdict(float)
        counts: dict = defaultdict(lambda: {"open": 0, "total": 0})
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
                                   "locality_id": lid, "category": inc.category,
                                   "verification_status": inc.verification_status,
                                   "open": inc.lifecycle != RESOLVED, "approximate": loc.source != "list"})
                    ranking[lid] += w
                    counts[lid]["total"] += 1
                    counts[lid]["open"] += int(inc.lifecycle != RESOLVED)
        top = sorted(ranking.items(), key=lambda kv: -kv[1])[:10]
        return {"as_of": now.isoformat(), "window": window, "include_unconfirmed": include_unconfirmed,
                "points": points,
                "needs_attention": [{"locality_id": k, "name": gz.get(k).name_en if gz.get(k) else k,
                                     "score": round(v, 3), **counts[k]} for k, v in top]}


@router.get("/risk-signals")
def risk_signals() -> dict:
    with Session(get_engine(DB)) as s:
        rows = s.exec(select(RiskSignal).where(RiskSignal.active == True, RiskSignal.city == current().slug)  # noqa: E712
                      .order_by(RiskSignal.id)).all()
        return {"label": "Risk signals are not predictions", "signals": [ser.risk_json(r) for r in rows]}


# ------------------------------------------------------------------ ask

class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    latest_news: bool = True  # also look up fresh Google News coverage via Scrapingdog (5 credits)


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
    clock = Clock()
    filters = await ask_service.llm_parse(body.question, LiveTransport(), clock) or ask_service.rule_parse(body.question)
    with Session(get_engine(DB)) as s:
        found = ask_service.find_incidents(s, filters, clock.now())
        answer = ask_service.compose_answer(s, found, filters, clock.now())
        coverage = await ask_service.latest_coverage(s, body.question, filters, clock) if body.latest_news else None
    return {"question": body.question, "filters": filters, **answer, "as_of": clock.now().isoformat(),
            "latest_coverage": coverage}
