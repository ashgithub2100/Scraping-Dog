"""DB rows -> JSON for the external frontend. Times are ISO-8601 in IST (+05:30)."""
from __future__ import annotations

from sqlmodel import Session, select

from app.db.models import (
    AgentEvent, Incident, IncidentLocality, IncidentSnapshot, Recommendation, RiskSignal, Scan, ScoreFactor, Source,
)
from app.services.clock import iso
from app.services.gazetteer import get_gazetteer


def localities_of(s: Session, incident_id: str) -> list[dict]:
    gz = get_gazetteer()
    rows = s.exec(select(IncidentLocality).where(IncidentLocality.incident_id == incident_id)
                  .order_by(IncidentLocality.id)).all()
    out = []
    for r in rows:
        loc = gz.get(r.locality_id)
        out.append({"id": r.locality_id, "role": r.role, "name_en": loc.name_en if loc else r.locality_id,
                    "name_hi": loc.name_hi if loc else None, "lat": loc.lat if loc else None,
                    "lng": loc.lng if loc else None, "status": r.status, "status_at": iso(r.status_at),
                    "status_source_url": r.status_source_url})
    return out


def incident_summary(s: Session, inc: Incident) -> dict:
    return {
        "id": inc.id, "category": inc.category, "kind": inc.kind, "title": inc.title, "description": inc.description,
        "locality": {"id": inc.locality_id, "name": inc.locality_raw, "lat": inc.lat, "lng": inc.lng},
        "localities": localities_of(s, inc.id),
        "status_claim": inc.status_claim,
        "event_start": iso(inc.event_start), "event_end": iso(inc.event_end),
        "expected_end": iso(inc.expected_end),
        "first_detected_at": iso(inc.first_detected_at), "last_updated_at": iso(inc.last_updated_at),
        "verification": {"score": inc.verification_score, "status": inc.verification_status},
        "severity": {"score": inc.severity_score, "band": inc.severity_band},
        "lifecycle": inc.lifecycle,
        "flags": {"needs_review": inc.needs_review, "stale": inc.stale, "contradictory": inc.contradictory,
                  "confirmed_by_notice": inc.confirmed_by_notice, "requires_human_review": inc.requires_human_review,
                  "location_unconfirmed": inc.locality_id is None, "partially_restored": inc.partially_restored,
                  "restoration_overdue": inc.restoration_overdue},
        "resolution_reason": inc.resolution_reason,
        "checks": {"last_attempt_at": iso(inc.last_check_attempt_at),
                   "last_success_at": iso(inc.last_check_success_at),
                   "last_error": inc.last_check_error},
    }


def source_json(src: Source) -> dict:
    return {
        "id": src.id, "url": src.url, "domain": src.domain, "source_class": src.source_class, "weight": src.weight,
        "title": src.title, "published_at": iso(src.published_at), "event_time": iso(src.event_time),
        "status_at": iso(src.status_at),
        "language": src.language, "locality_id": src.locality_id, "area_ids": src.area_ids or [],
        "stance": src.stance, "quote": src.quote, "quote_verified": src.quote_verified,
        "claim_source": src.claim_source, "origin": src.origin_key,
        "status_claim": src.status_claim, "independent": src.syndicated_of is None,
        "syndicated_of": src.syndicated_of if src.syndicated_of and src.syndicated_of > 0 else None,
    }


def factor_json(f: ScoreFactor) -> dict:
    return {"factor": f.factor, "value": f.value, "weight": f.weight, "contribution": round(f.value * f.weight, 2),
            "explanation": f.explanation}


def incident_detail(s: Session, inc: Incident) -> dict:
    data = incident_summary(s, inc)
    sources = s.exec(select(Source).where(Source.incident_id == inc.id).order_by(Source.published_at, Source.id)).all()
    factors = s.exec(select(ScoreFactor).where(ScoreFactor.incident_id == inc.id).order_by(ScoreFactor.id)).all()
    recs = s.exec(select(Recommendation).where(Recommendation.incident_id == inc.id).order_by(Recommendation.id)).all()
    snaps = s.exec(select(IncidentSnapshot).where(IncidentSnapshot.incident_id == inc.id)
                   .order_by(IncidentSnapshot.id)).all()
    events = s.exec(select(AgentEvent).where(AgentEvent.incident_id == inc.id).order_by(AgentEvent.scan_id,
                                                                                         AgentEvent.seq)).all()
    data["evidence_chain"] = {
        "sources": [source_json(x) for x in sources],
        "verification_factors": [factor_json(f) for f in factors if f.kind == "V"],
        "severity_factors": [factor_json(f) for f in factors if f.kind == "P"],
        "explanation": inc.explanation,
        "recommendations": [{"audience": r.audience, "action": r.action, "reason": r.reason, "type": r.type,
                             "source_url": r.source_url} for r in recs],
        "timeline": [{"ts": iso(x.ts), "lifecycle": x.lifecycle, "verification_status": x.verification_status,
                      "verification_score": x.verification_score, "severity_score": x.severity_score,
                      "affected_locality_ids": x.affected_locality_ids, "trigger": x.trigger, "scan_id": x.scan_id,
                      "area_status": x.area_status or {a: "affected" for a in (x.affected_locality_ids or [])},
                      "status_claim": x.status_claim}
                     for x in snaps],
        "agent_events": [event_json(e) for e in events],
    }
    data["impact"] = inc.impact
    return data


def event_json(e: AgentEvent) -> dict:
    return {"id": e.id, "scan_id": e.scan_id, "seq": e.seq, "ts": iso(e.ts), "agent": e.agent, "step": e.step,
            "incident_id": e.incident_id, "payload": e.payload}


def scan_json(scan: Scan) -> dict:
    return {"id": scan.id, "mode": scan.mode, "scenario": scan.scenario, "categories": scan.categories,
            "status": scan.status, "started_at": iso(scan.started_at), "finished_at": iso(scan.finished_at),
            "clock_now": iso(scan.clock_now), "credits_used": scan.credits_used, "llm_calls": scan.llm_calls,
            "summary": scan.summary}


def risk_json(r: RiskSignal) -> dict:
    loc = get_gazetteer().get(r.locality_id)
    name = "All of Jaipur" if r.locality_id == "citywide" else (loc.name_en if loc else r.locality_id)
    return {"id": r.id, "kind": r.kind, "category": r.category, "locality_id": r.locality_id,
            "locality_name": name, "lat": loc.lat if loc else None,
            "lng": loc.lng if loc else None, "value": r.value, "baseline": r.baseline, "detail": r.detail,
            "incident_ids": r.incident_ids, "detected_at": iso(r.detected_at), "label": "signal, not prediction"}
