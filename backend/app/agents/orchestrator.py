"""Orchestrator: runs one scan end to end and is the ONLY writer of incident state (review R4).

One scan at a time (409 + attach for a second request). Steps:
  Discovery -> group candidates into incidents (shared matcher) -> Verification -> Severity +
  Recommendations -> revisit older incidents -> stale/expiry pass -> risk signals -> summary.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlmodel import Session, delete, func, select

from app.agents import discovery, recommendation
from app.agents import verification as verification_agent
from app.agents.common import CATEGORIES, Candidate, Page
from app.config import DATA_DIR, get_settings, scoring_config
from app.db.models import (
    AgentEvent, CreditLedger, Incident, IncidentLocality, IncidentSnapshot, PageCache,
    Recommendation, RiskSignal, Scan, ScoreFactor, Source,
)
from app.db.session import get_engine, reset_database
from app.scoring import lifecycle as lc
from app.scoring.matching import (MatchItem, confirms_notice, match_key, restoration_matches, same_incident,
                                  same_schedule)
from app.scoring.risk import Report, detect_citywide, detect_recurrence, detect_surges
from app.scoring.severity import score_severity
from app.scoring.verification import Evidence, origin_key, score_verification
from app.services.budget import ScanBudget
from app.services.clock import Clock, from_db, parse_dt, to_naive_utc
from app.services.context import ScanContext
from app.services.city import current, get_city, use_city
from app.services.gazetteer import get_gazetteer
from app.services.transport import (
    CassetteStore, LiveTransport, RecordingTransport, ReplayTransport, Transport, sha,
)


class ScanBusy(Exception):
    def __init__(self, scan_id: int, mode: str):
        self.scan_id, self.mode = scan_id, mode
        super().__init__(f"scan {scan_id} ({mode}) is already running")


# One scan at a time PER CITY (different cities may scan in parallel). Jaipur's entries keep the old
# names, so code and tests that use _lock / _current still work.
_lock = asyncio.Lock()
_current: dict[str, Any] = {"scan_id": None, "mode": None, "task": None}
_locks: dict[str, asyncio.Lock] = {"jaipur": _lock}
_currents: dict[str, dict[str, Any]] = {"jaipur": _current}


def _for(city: str) -> tuple[asyncio.Lock, dict[str, Any]]:
    if city not in _locks:
        _locks[city] = asyncio.Lock()
        _currents[city] = {"scan_id": None, "mode": None, "task": None}
    return _locks[city], _currents[city]


def current_scan(city: str | None = None) -> dict[str, Any] | None:
    """The scan running in this process for `city` (any city when None)."""
    for slug, cur in _currents.items():
        if cur["scan_id"] and (city is None or slug == city):
            return {"scan_id": cur["scan_id"], "mode": cur["mode"], "city": slug}
    return None


# ---------------------------------------------------------------- setup helpers

def demo_store(scenario: str | None = None) -> CassetteStore:
    return CassetteStore(scenario or get_settings().demo_scenario)


def seed_demo_db() -> None:
    """History loaded before every demo scan: demo_seed.<scenario>.json when it exists (a real
    scenario carries only real history, often none), else the synthetic demo_seed.json."""
    reset_database("demo")
    own = DATA_DIR / f"demo_seed.{get_settings().demo_scenario}.json"
    data = json.loads((own if own.exists() else DATA_DIR / "demo_seed.json").read_text(encoding="utf-8"))
    gz = get_gazetteer()
    with Session(get_engine("demo")) as s:
        for rec in data["incidents"]:
            loc = gz.get(rec["locality_id"])
            start = parse_dt(rec["event_start"])
            inc = Incident(
                id=rec["id"], category=rec["category"], kind="reported", locality_id=rec["locality_id"],
                locality_raw=loc.name_en if loc else None, lat=loc.lat if loc else None, lng=loc.lng if loc else None,
                title=rec["title"], description=rec["description"],
                event_start=to_naive_utc(start), event_end=to_naive_utc(parse_dt(rec.get("event_end"))),
                first_detected_at=to_naive_utc(start), last_updated_at=to_naive_utc(start),
                verification_score=rec["verification_score"], verification_status=rec["verification_status"],
                severity_score=rec["severity_score"], severity_band=rec["severity_band"],
                lifecycle=rec["lifecycle"], resolution_reason=rec.get("resolution_reason"),
                match_key=f"{rec['category']}:{rec['locality_id']}",
            )
            s.add(inc)
            s.add(IncidentLocality(incident_id=inc.id, locality_id=rec["locality_id"], role="primary"))
        s.commit()


def daily_credits_used(session: Session, day: str) -> int:
    total = session.exec(
        select(func.coalesce(func.sum(CreditLedger.credits), 0)).where(CreditLedger.day == day)
    ).one()
    return int(total or 0)


# ---------------------------------------------------------------- the scan

@dataclass
class ScanPlan:
    mode: str  # live | demo | record | build
    categories: list[str]
    transport: Transport
    clock: Clock
    db_mode: str  # which database: demo | live
    store: CassetteStore | None = None
    scenario: str | None = None
    step_delay_s: float = 0.0
    city: str = "jaipur"


def plan_for(mode: str, categories: list[str] | None = None, *, step_delay_s: float | None = None,
             city: str | None = None) -> ScanPlan:
    plan = _plan_for(mode, categories, step_delay_s=step_delay_s)
    plan.city = get_city(city).slug if mode not in ("demo", "build") else "jaipur"
    return plan


def _plan_for(mode: str, categories: list[str] | None = None, *, step_delay_s: float | None = None) -> ScanPlan:
    settings = get_settings()
    cats = [c for c in (categories or list(CATEGORIES)) if c in CATEGORIES] or list(CATEGORIES)
    delay = settings.demo_step_delay_ms / 1000 if step_delay_s is None else step_delay_s
    if mode == "demo":
        store = demo_store()
        if not store.entries:
            raise RuntimeError(f"No demo cassettes for scenario '{settings.demo_scenario}'. Run: python -m app.demo.build")
        return ScanPlan("demo", cats, ReplayTransport(store), Clock(store.recorded_at), "demo",
                        store=store, scenario=settings.demo_scenario, step_delay_s=delay)
    if mode == "record":
        clock = Clock()
        name = "real-" + clock.now().strftime("%Y%m%d-%H%M")
        store = CassetteStore(name)
        return ScanPlan("record", cats, RecordingTransport(LiveTransport(), store, clock.now().isoformat()),
                        clock, "live", store=store, scenario=name)
    return ScanPlan("live", cats, LiveTransport(), Clock(), "live")


def mark_overdue(s: Session, inc: Incident, now: datetime) -> bool:
    """A forecast restoration time ("expected by noon") that has passed without a confirmed restoration
    flags the incident as overdue. Its status stays the last CONFIRMED one: an estimate expiring is
    not evidence that service came back."""
    if inc.kind != "reported" or inc.expected_end is None or inc.event_end is not None:
        inc.restoration_overdue = False
        return False
    open_areas = s.exec(select(IncidentLocality).where(IncidentLocality.incident_id == inc.id,
                                                       IncidentLocality.status != "restored")).all()
    inc.restoration_overdue = bool(open_areas) and from_db(inc.expected_end) < now
    return inc.restoration_overdue


def daily_credit_cap() -> int:
    """DAILY_CREDIT_CAP in .env overrides budget.daily_credit_cap in scoring.yaml (all cities together)."""
    return get_settings().daily_credit_cap or scoring_config()["budget"]["daily_credit_cap"]


class ScanRunner:
    @property
    def gz(self):
        return get_gazetteer()  # the current city's areas (scans run inside use_city)

    def __init__(self, plan: ScanPlan, scan_id: int):
        self.plan = plan
        self.scan_id = scan_id
        self.engine = get_engine(plan.db_mode)
        self.seq = 0
        self.now = plan.clock.now()
        cfg = scoring_config()
        settings = get_settings()
        with Session(self.engine) as s:
            used = daily_credits_used(s, plan.clock.today_str())
        self.ctx = ScanContext(
            mode=plan.mode, transport=plan.transport, clock=plan.clock,
            budget=ScanBudget(stage_credits=dict(cfg["budget"]["per_scan_credits"]),
                              daily_left=daily_credit_cap() - used,
                              llm_calls_max=cfg["budget"]["llm_calls_per_scan"]),
            scan_id=scan_id, emit=self.emit,
            scrape_sem=asyncio.Semaphore(settings.scrapingdog_concurrency),
            llm_sem=asyncio.Semaphore(settings.llm_concurrency),
            step_delay_s=plan.step_delay_s,
        )
        self.errors: list[str] = []
        self.touched: list[str] = []
        self.unconfirmed: list[str] = []
        self.known_pages: dict[str, Page] = {}
        self.page_cache: dict[str, dict] = {}

    # -- events
    async def emit(self, agent: str, step: str, payload: dict[str, Any], incident_id: str | None = None) -> None:
        self.seq += 1
        with Session(self.engine) as s:
            s.add(AgentEvent(scan_id=self.scan_id, seq=self.seq, ts=to_naive_utc(self.plan.clock.now()),
                             agent=agent, step=step, incident_id=incident_id or payload.get("incident_id"),
                             payload=payload))
            s.commit()
        if self.plan.step_delay_s:
            await asyncio.sleep(self.plan.step_delay_s)

    # -- ids and snapshots
    def _new_incident_id(self, s: Session) -> str:
        prefix = "CIV-" + self.now.strftime("%Y%m%d") + "-"
        n = s.exec(select(func.count()).select_from(Incident).where(Incident.id.startswith(prefix))).one()
        return f"{prefix}{int(n) + 1:03d}"

    def _snapshot(self, s: Session, inc: Incident, trigger: str) -> None:
        rows = s.exec(select(IncidentLocality).where(IncidentLocality.incident_id == inc.id)).all()
        locs = [r.locality_id for r in rows]
        area_status = {r.locality_id: r.status for r in rows}
        s.add(IncidentSnapshot(
            incident_id=inc.id, ts=to_naive_utc(self.now), lifecycle=inc.lifecycle,
            verification_status=inc.verification_status, verification_score=inc.verification_score,
            severity_score=inc.severity_score, affected_locality_ids=sorted(locs),
            status_claim=inc.status_claim, trigger=trigger, scan_id=self.scan_id, area_status=area_status,
        ))

    def _match_item(self, s: Session, inc: Incident) -> MatchItem:
        locs = set(s.exec(select(IncidentLocality.locality_id).where(IncidentLocality.incident_id == inc.id)).all())
        seen = s.exec(select(func.min(Source.published_at)).where(
            Source.incident_id == inc.id, Source.stance.in_(["origin", "supports"]))).one()
        return MatchItem(category=inc.category, locality_ids=locs, event_start=from_db(inc.event_start),
                         event_end=from_db(inc.event_end), kind=inc.kind, notice_url=inc.notice_url,
                         expected_end=from_db(inc.expected_end), observed_at=from_db(seen) if seen else None)

    # -- grouping candidates into incidents
    def _add_source(self, s: Session, inc: Incident, page: Page, *, stance: str, cand: Candidate | None = None,
                    quote: str = "", status_claim: str | None = None, locality_id: str | None = None,
                    event_time: datetime | None = None, area_ids: list[str] | None = None,
                    claim_source: str | None = None, quote_verified: bool = True) -> Source | None:
        exists = s.exec(select(Source).where(Source.incident_id == inc.id, Source.url == page.url)).first()
        if exists:
            return None
        synd_id = None
        if page.syndicated_of:
            orig = s.exec(select(Source).where(Source.incident_id == inc.id, Source.url == page.syndicated_of)).first()
            synd_id = orig.id if orig else None
            if orig is None:
                # copy of an article attached to nothing yet: still not independent
                synd_id = -1
        published = (cand.published_at if cand else None) or parse_dt(page.page_date)
        cs = cand.claim_source if cand else claim_source
        src = Source(
            incident_id=inc.id, url=page.url, domain=page.domain, source_class=page.source_class,
            weight=page.weight, title=page.title, published_at=to_naive_utc(published),
            event_time=to_naive_utc(cand.event_start if cand else event_time),
            status_at=to_naive_utc((cand.status_at or (cand.event_end if cand.status_claim == "restored" else None))
                                   if cand else None),
            language=cand.language if cand else None,
            locality_id=(cand.primary.id if cand and cand.primary else locality_id),
            area_ids=sorted(cand.locality_ids) if cand else sorted(area_ids or ([locality_id] if locality_id else [])),
            claim_source=cs, origin_key=origin_key(inc.category, cs, page.source_class, page.domain),
            quote_verified=cand.quote_verified if cand else quote_verified,
            stance=stance, quote=(cand.quote if cand else quote)[:600],
            status_claim=(cand.status_claim if cand else status_claim), syndicated_of=synd_id,
            content_hash=sha(page.text) if page.text else None, fetched_at=to_naive_utc(self.now),
            scan_id=self.scan_id,
        )
        s.add(src)
        inc.last_updated_at = to_naive_utc(self.now)
        inc.last_scan_id = self.scan_id
        return src

    def _create_incident(self, s: Session, cand: Candidate) -> Incident:
        primary = cand.primary
        inc = Incident(
            id=self._new_incident_id(s), city=current().slug, category=cand.category, kind=cand.kind,
            notice_url=cand.page.url if cand.kind == "planned" else None,
            locality_id=primary.id if primary else None,
            locality_raw=primary.name_en if primary else ", ".join(cand.unresolved_names) or None,
            lat=primary.lat if primary else None, lng=primary.lng if primary else None,
            title=cand.description[:120] or cand.page.title, description=cand.description,
            status_claim=cand.status_claim, event_start=to_naive_utc(cand.event_start),
            event_end=to_naive_utc(cand.event_end), expected_end=to_naive_utc(cand.expected_end),
            first_detected_at=to_naive_utc(self.now),
            last_updated_at=to_naive_utc(self.now), impact=cand.impact or {}, last_scan_id=self.scan_id,
            match_key=match_key(cand.match_item()),
        )
        s.add(inc)
        s.flush()
        for i, loc in enumerate(cand.localities):
            s.add(IncidentLocality(incident_id=inc.id, locality_id=loc.id, role="primary" if i == 0 else "affected"))
        s.flush()
        return inc

    def _add_areas(self, s: Session, inc: Incident, cand: Candidate) -> None:
        have = set(s.exec(select(IncidentLocality.locality_id).where(IncidentLocality.incident_id == inc.id)).all())
        for loc in cand.localities:
            if loc.id not in have:
                s.add(IncidentLocality(incident_id=inc.id, locality_id=loc.id, role="affected"))
                have.add(loc.id)
        s.flush()

    def _merge_fields(self, inc: Incident, cand: Candidate) -> None:
        if inc.event_start is None and cand.event_start:
            inc.event_start = to_naive_utc(cand.event_start)
        if inc.event_end is None and cand.event_end:
            inc.event_end = to_naive_utc(cand.event_end)
        if inc.expected_end is None and cand.expected_end:
            inc.expected_end = to_naive_utc(cand.expected_end)
        if not inc.impact or not any(inc.impact.values()):
            if cand.impact and any(cand.impact.values()):
                inc.impact = cand.impact
        inc.last_scan_id = self.scan_id

    def upsert(self, s: Session, cand: Candidate) -> tuple[str, str]:
        """Returns (incident_id, action) where action is created|attached|confirmed_notice|unconfirmed."""
        if not cand.localities:
            existing = s.exec(select(Source).where(Source.url == cand.page.url)).first()
            if existing:
                owner = s.get(Incident, existing.incident_id)
                # re-reading a page of a closed incident is not new evidence: never re-open it
                return existing.incident_id, ("seen_closed" if owner and owner.lifecycle == lc.RESOLVED else "attached")
            inc = self._create_incident(s, cand)
            self._add_source(s, inc, cand.page, stance="origin", cand=cand)
            self._snapshot(s, inc, "detected (location unconfirmed)")
            return inc.id, "unconfirmed"

        item = cand.match_item()
        active = s.exec(select(Incident).where(Incident.lifecycle.in_(list(lc.ACTIVE)),
                                               Incident.category == cand.category, Incident.city == current().slug,
                                               Incident.locality_id.is_not(None))).all()
        window = scoring_config()["matching"]["window_hours"]

        if cand.status_claim == "restored":
            # A restoration report is evidence about an existing incident, never a new incident and
            # never "support" for the outage. It restores only the areas it names.
            for inc in active:
                if restoration_matches(item, self._match_item(s, inc), window):
                    if self._add_source(s, inc, cand.page, stance="contradicts", cand=cand):
                        self._snapshot(s, inc, "restoration report attached")
                    if inc.id not in self.touched:
                        self.touched.append(inc.id)
                    return inc.id, "restoration_attached"
            return "", "restoration_unmatched"

        if cand.kind == "planned":
            for inc in active:
                if inc.kind == "planned" and inc.notice_url == cand.page.url:
                    self._add_source(s, inc, cand.page, stance="supports", cand=cand)
                    return inc.id, "attached"
            for inc in active:
                if inc.kind == "planned" and same_schedule(item, self._match_item(s, inc)):
                    if self._add_source(s, inc, cand.page, stance="supports", cand=cand):
                        self._add_areas(s, inc, cand)
                        self._snapshot(s, inc, "another source announces the same schedule")
                    return inc.id, "attached"
        else:
            for inc in active:
                if inc.kind == "planned" and confirms_notice(item, self._match_item(s, inc)):
                    if self._add_source(s, inc, cand.page, stance="supports", cand=cand):
                        inc.confirmed_by_notice = True
                        self._snapshot(s, inc, "report confirms announced shutdown")
                    return inc.id, "confirmed_notice"
            if match_key(item) is not None:
                for inc in active:
                    if inc.kind == "reported" and same_incident(self._match_item(s, inc), item, window):
                        self._add_source(s, inc, cand.page, stance="supports", cand=cand)
                        self._merge_fields(inc, cand)
                        return inc.id, "attached"

        inc = self._create_incident(s, cand)
        self._add_source(s, inc, cand.page, stance="origin", cand=cand)
        self._snapshot(s, inc, "detected")
        return inc.id, "created"

    # -- verification + recommendations for one incident
    def _evidence(self, s: Session, inc: Incident) -> list[Evidence]:
        rows = s.exec(select(Source).where(Source.incident_id == inc.id)).all()
        return [Evidence(url=r.url, domain=r.domain, source_class=r.source_class, weight=r.weight, stance=r.stance,
                         published_at=from_db(r.published_at), event_time=from_db(r.event_time),
                         locality_id=r.locality_id, status_claim=r.status_claim,
                         syndicated=r.syndicated_of is not None, origin_key=r.origin_key,
                         claim_source=r.claim_source) for r in rows]

    def _apply_area_restorations(self, s: Session, inc: Incident) -> tuple[bool, bool, bool]:
        """Per-area status from restoration evidence. Returns (all_restored, some_restored, ambiguous).

        A restoration counts only if it is credible (weight >= resolution_min_weight) and newer than the
        latest support for that area. It restores the areas it names; one naming no area applies only
        to a single-area incident (otherwise it is ambiguous and goes to review)."""
        min_w = scoring_config()["lifecycle"]["resolution_min_weight"]
        areas = s.exec(select(IncidentLocality).where(IncidentLocality.incident_id == inc.id)).all()
        rows = s.exec(select(Source).where(Source.incident_id == inc.id)).all()
        support = [r for r in rows if r.stance in ("origin", "supports") and r.published_at]
        restores = sorted((r for r in rows if r.stance == "contradicts" and r.status_claim == "restored"
                           and r.weight >= min_w and r.published_at), key=lambda r: r.published_at)
        ambiguous = False
        area_ids = {a.locality_id for a in areas}
        for r in restores:
            named = set(r.area_ids or []) & area_ids
            if not named:
                if len(area_ids) == 1:
                    named = set(area_ids)
                else:
                    ambiguous = True
                    continue
            for a in areas:
                if a.locality_id not in named:
                    continue
                last_support = max((from_db(x.published_at) for x in support
                                    if a.locality_id in (x.area_ids or []) or not x.area_ids), default=None)
                if last_support is None or from_db(r.published_at) > last_support:
                    if a.status != "restored":
                        a.status, a.status_at, a.status_source_url = "restored", r.status_at or r.published_at, r.url
        restored = [a for a in areas if a.status == "restored"]
        return bool(areas) and len(restored) == len(areas), bool(restored), ambiguous

    def _save_factors(self, s: Session, inc_id: str, kind: str, values: dict[str, float],
                      weights: dict[str, float], explanations: dict[str, str]) -> None:
        s.exec(delete(ScoreFactor).where(ScoreFactor.incident_id == inc_id, ScoreFactor.kind == kind))
        for f, v in values.items():
            s.add(ScoreFactor(incident_id=inc_id, kind=kind, factor=f, value=v, weight=weights[f],
                              explanation=explanations.get(f, ""), computed_at=to_naive_utc(self.now)))

    async def verify(self, inc_id: str, stage: str = "corroboration") -> None:
        with Session(self.engine, expire_on_commit=False) as s:
            inc = s.get(Incident, inc_id)
            if inc is None or inc.locality_id is None or inc.lifecycle == lc.RESOLVED:
                return  # a closed incident is never re-opened by re-verification
            loc = self.gz.get(inc.locality_id)
            change = lc.start_verification(inc.lifecycle)
            if change.lifecycle != inc.lifecycle:
                inc.lifecycle = change.lifecycle
                self._snapshot(s, inc, change.trigger)
            attached = set(s.exec(select(Source.url).where(Source.incident_id == inc.id)).all())
            claim = verification_agent.Claim(
                incident_id=inc.id, category=inc.category, locality_id=inc.locality_id,
                locality_en=loc.name_en if loc else inc.locality_raw or "", locality_hi=loc.name_hi if loc else "",
                event_start=from_db(inc.event_start).isoformat() if inc.event_start else None,
                description=inc.description,
            )
            s.commit()
        await self.emit("verification", "start", {"incident_id": inc_id, "stage": stage,
                                                  "locality": claim.locality_en, "category": claim.category})
        check = await verification_agent.gather_evidence(self.ctx, claim, attached, self.page_cache,
                                                         self.known_pages, stage=stage)
        with Session(self.engine, expire_on_commit=False) as s:
            inc = s.get(Incident, inc_id)
            # freshness: the attempt always counts; success only if a search actually came back
            inc.last_check_attempt_at = to_naive_utc(self.now)
            if check.succeeded:
                inc.last_check_success_at = to_naive_utc(self.now)
                inc.last_check_error = None
            else:
                inc.last_check_error = (check.errors[0] if check.errors else "no search succeeded")[:300]
            for ev in check.evidence:
                if ev.stance == "unrelated":
                    continue
                loc_id = ev.locality_id or (inc.locality_id if ev.stance != "fetch_failed" else None)
                self._add_source(s, inc, ev.page, stance=ev.stance, quote=ev.quote, status_claim=ev.status_claim,
                                 locality_id=loc_id, event_time=parse_dt(ev.event_time),
                                 area_ids=ev.area_ids, claim_source=ev.claim_source,
                                 quote_verified=ev.quote_verified)
            s.flush()
            all_restored, some_restored, ambiguous = self._apply_area_restorations(s, inc)
            s.flush()
            evidence = self._evidence(s, inc)
            result = score_verification(
                evidence=evidence, kind=inc.kind, event_start=from_db(inc.event_start),
                event_end=from_db(inc.event_end), primary_locality=inc.locality_id, now=self.now,
                same_zone=self.gz.same_zone,
            )
            cfgv = scoring_config()["verification"]
            self._save_factors(s, inc.id, "V", {"S": result.S, "C": result.C, "T": result.T, "L": result.L},
                               cfgv["weights"], result.explanations)
            inc.verification_score = result.V
            inc.verification_status = result.status
            inc.contradictory = result.contradictory
            inc.requires_human_review = result.status == "conflicting"
            inc.explanation = [result.explanations.get(k, "") for k in ("S", "C", "T", "L", "decision")]
            change = lc.after_verification(status=result.status, blocking=result.blocking_contradiction,
                                           contradictory=result.contradictory, resolved=all_restored)
            inc.lifecycle = change.lifecycle
            inc.partially_restored = some_restored and not all_restored
            inc.needs_review = change.needs_review or inc.requires_human_review or ambiguous
            if change.resolution_reason:
                inc.resolution_reason = change.resolution_reason
                inc.status_claim = "restored"
            elif inc.partially_restored:
                inc.status_claim = "partially_restored"
            inc.last_updated_at = to_naive_utc(self.now)
            trigger = change.trigger + ("; some areas restored" if inc.partially_restored else "") + \
                ("; restoration names no area (review)" if ambiguous else "")
            self._snapshot(s, inc, trigger)

            # severity for every located incident (map size), separate from V; G counts areas still affected
            n_locs = s.exec(select(func.count()).select_from(IncidentLocality)
                            .where(IncidentLocality.incident_id == inc.id,
                                   IncidentLocality.status != "restored")).one()
            window_lo = self.now - timedelta(hours=scoring_config()["risk"]["surge"]["window_hours"])
            recent = {e.domain for e in evidence if e.stance in ("origin", "supports") and not e.syndicated
                      and e.published_at and window_lo <= e.published_at <= self.now}
            sev = score_severity(category=inc.category, impact=inc.impact or {}, event_start=from_db(inc.event_start),
                                 event_end=from_db(inc.event_end or inc.expected_end), n_localities=int(n_locs),
                                 reports_last_window=len(recent))
            self._save_factors(s, inc.id, "P", {"I": sev.I, "D": sev.D, "E": sev.E, "G": sev.G, "R": sev.R},
                               scoring_config()["severity"]["weights"], sev.explanations)
            inc.severity_score, inc.severity_band = sev.P, sev.band
            s.commit()
            restored_areas = s.exec(select(IncidentLocality.locality_id).where(
                IncidentLocality.incident_id == inc.id, IncidentLocality.status == "restored")).all()
            payload = {"incident_id": inc.id, "V": result.V, "status": result.status, "lifecycle": inc.lifecycle,
                       "factors": {"S": result.S, "C": result.C, "T": result.T, "L": result.L},
                       "explanation": result.explanations.get("decision"), "P": sev.P, "severity": sev.band,
                       "restored_areas": sorted(restored_areas), "check_succeeded": check.succeeded}
        await self.emit("verification", "scored", payload)
        if payload["lifecycle"] == lc.VERIFIED:
            await self.recommend(inc_id)

    async def recommend(self, inc_id: str) -> None:
        with Session(self.engine, expire_on_commit=False) as s:
            inc = s.get(Incident, inc_id)
            rows = s.exec(select(Source).where(Source.incident_id == inc_id,
                                               Source.stance.in_(["origin", "supports"]))).all()
            evidence = []
            for r in rows:
                page = self.known_pages.get(r.url)
                text = page.text if page else self.page_cache.get(r.url, {}).get("text", "")
                if text:
                    evidence.append({"url": r.url, "quote": r.quote, "text": text})
            facts = {"category": inc.category, "locality": inc.locality_raw, "description": inc.description,
                     "event_start": from_db(inc.event_start).isoformat() if inc.event_start else None,
                     "event_end": from_db(inc.event_end).isoformat() if inc.event_end else None,
                     "kind": inc.kind}
            key = f"{inc.category}:{inc.locality_id}"
        await self.emit("recommendation", "start", {"incident_id": inc_id})
        recs = await recommendation.recommend(self.ctx, incident_id=inc_id, key=key, category=facts["category"],
                                              facts=facts, evidence=evidence)
        with Session(self.engine, expire_on_commit=False) as s:
            inc = s.get(Incident, inc_id)
            s.exec(delete(Recommendation).where(Recommendation.incident_id == inc_id))
            for r in recs:
                s.add(Recommendation(incident_id=inc_id, audience=r.audience, action=r.action, reason=r.reason,
                                     type=r.type, source_url=r.source_url))
            change = lc.after_recommendations(inc.lifecycle)
            inc.lifecycle = change.lifecycle
            self._snapshot(s, inc, change.trigger)
            s.commit()
        await self.emit("recommendation", "saved", {
            "incident_id": inc_id, "instructions": sum(1 for r in recs if r.type == "instruction"),
            "precautions": sum(1 for r in recs if r.type == "precaution"), "lifecycle": lc.ACTIONABLE,
        })

    # -- housekeeping passes
    def stale_and_expiry_pass(self) -> None:
        cfg = scoring_config()["lifecycle"]
        with Session(self.engine) as s:
            for inc in s.exec(select(Incident).where(Incident.city == current().slug,
                                                     Incident.lifecycle.in_(list(lc.ACTIVE)))).all():
                srcs = s.exec(select(Source).where(Source.incident_id == inc.id,
                                                   Source.stance.in_(["origin", "supports"]))).all()
                last = max((from_db(x.published_at) for x in srcs if x.published_at), default=None)
                if inc.kind == "planned" and inc.event_end and from_db(inc.event_end) > self.now:
                    inc.stale = False
                else:
                    inc.stale = lc.is_stale(last, self.now, cfg["stale_ttl_hours"].get(inc.category, 24))
                mark_overdue(s, inc, self.now)
                change = (lc.end_if_schedule_over(inc.lifecycle, inc.kind, from_db(inc.event_end), self.now)
                          or lc.expire_if_unsupported(inc.lifecycle, last, self.now, cfg["expire_unverified_hours"]))
                if change:
                    inc.lifecycle, inc.resolution_reason = change.lifecycle, change.resolution_reason
                    self._snapshot(s, inc, change.trigger)
            s.commit()

    def risk_pass(self) -> list[dict]:
        with Session(self.engine) as s:
            rows = s.exec(select(Source, Incident).join(Incident, Source.incident_id == Incident.id)
                          .where(Source.stance.in_(["origin", "supports"]), Source.syndicated_of.is_(None),
                                 Incident.city == current().slug)).all()
            every = [Report(inc.category, inc.locality_id or "", from_db(src.published_at), inc.id)
                     for src, inc in rows if src.published_at]
            reports = [r for r in every if r.locality_id]
            incs = s.exec(select(Incident).where(Incident.locality_id.is_not(None), Incident.city == current().slug)).all()
            history = [(i.id, i.category, i.locality_id, from_db(i.event_start or i.first_detected_at)) for i in incs]
            signals = (detect_surges(reports, self.now) + detect_recurrence(history, self.now)
                       + detect_citywide(every, self.now))
            for old in s.exec(select(RiskSignal).where(RiskSignal.active == True, RiskSignal.city == current().slug)).all():  # noqa: E712
                old.active = False
            out = []
            for sig in signals:
                s.add(RiskSignal(kind=sig.kind, city=current().slug, category=sig.category, locality_id=sig.locality_id, value=sig.value,
                                 baseline=sig.baseline, detail=sig.detail, incident_ids=sig.incident_ids,
                                 detected_at=to_naive_utc(self.now), scan_id=self.scan_id))
                out.append({"kind": sig.kind, "category": sig.category, "locality_id": sig.locality_id,
                            "detail": sig.detail})
            s.commit()
        return out

    # -- main
    async def body(self) -> None:
        await self.emit("orchestrator", "scan_started", {
            "mode": self.plan.mode, "categories": self.plan.categories, "clock_now": self.now.isoformat(),
            "clock_frozen": self.plan.clock.frozen, "scenario": self.plan.scenario,
            "synthetic": bool(self.plan.store and self.plan.store.meta.get("synthetic")),
        })
        with Session(self.engine) as s:
            for row in s.exec(select(PageCache)).all():
                self.page_cache[row.url] = {"text": row.text, "content_type": row.content_type,
                                            "published_at": row.published_at}
        result = await discovery.run(self.ctx, self.plan.categories, self.page_cache)
        self.errors += result.errors
        self.known_pages.update(result.pages)
        with Session(self.engine) as s:
            for url, entry in self.page_cache.items():
                if entry.pop("new", False):
                    s.merge(PageCache(url_hash=sha(url), url=url, text=entry["text"],
                                      content_type=entry.get("content_type", ""),
                                      published_at=entry.get("published_at"), fetched_at=to_naive_utc(self.now)))
            s.commit()
        await self.emit("discovery", "done", {"candidates": len(result.candidates), "pages": len(result.pages)})

        for cand in result.candidates:
            with Session(self.engine, expire_on_commit=False) as s:
                inc_id, action = self.upsert(s, cand)
                s.commit()
            await self.emit("orchestrator", "incident_" + action, {
                "incident_id": inc_id or None, "url": cand.page.url, "category": cand.category,
                "localities": [l.name_en for l in cand.localities] or cand.unresolved_names})
            if action == "unconfirmed":
                self.unconfirmed.append(inc_id)
            elif action == "seen_closed":
                continue
            elif inc_id and inc_id not in self.touched:
                self.touched.append(inc_id)

        for inc_id in self.touched:
            await self.verify(inc_id, stage="corroboration")

        # revisit incidents from earlier scans that this scan did not touch
        with Session(self.engine) as s:
            older = s.exec(select(Incident.id).where(Incident.city == current().slug,
                                                     Incident.lifecycle.in_([lc.MONITORING, lc.VERIFIED, lc.ACTIONABLE]),
                                                     Incident.locality_id.is_not(None),
                                                     Incident.last_scan_id != self.scan_id)).all()
        for inc_id in older:
            await self.verify(inc_id, stage="revisit")

        self.stale_and_expiry_pass()
        signals = self.risk_pass()
        for sig in signals:
            await self.emit("risk", "signal", sig)

    async def run(self) -> str:
        with use_city(self.plan.city):  # everything in this scan is about one city
            return await self._run()

    async def _run(self) -> str:
        settings = get_settings()
        status = "completed"
        try:
            await asyncio.wait_for(self.body(), timeout=settings.scan_deadline_s)
        except asyncio.TimeoutError:
            status = "partial"
            self.errors.append(f"scan deadline of {settings.scan_deadline_s:.0f}s reached")
            await self.emit("orchestrator", "deadline_reached", {"seconds": settings.scan_deadline_s})
            # housekeeping is local and fast: still expire ended schedules and refresh signals
            try:
                self.stale_and_expiry_pass()
                self.risk_pass()
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"housekeeping after deadline: {exc.__class__.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 - report, never crash the server
            status = "failed"
            self.errors.append(f"{exc.__class__.__name__}: {exc}")
            await self.emit("orchestrator", "scan_failed", {"error": str(exc)[:500]})
        c = self.ctx.counters
        if status == "completed" and (self.errors or c["fetch_failed"] or c["llm_skipped"]):
            status = "partial"
        if self.plan.store is not None and self.plan.mode in ("record", "build"):
            meta = {**self.plan.store.meta, "scenario": self.plan.scenario, "recorded_at": self.now.isoformat()}
            meta.setdefault("synthetic", self.plan.mode == "build")
            self.plan.store.save(meta)
        with Session(self.engine) as s:
            scan = s.get(Scan, self.scan_id)
            counts = dict(s.exec(select(Incident.lifecycle, func.count()).group_by(Incident.lifecycle)).all())
            scan.status = status
            scan.finished_at = to_naive_utc(self.plan.clock.now())
            scan.credits_used = self.ctx.budget.total_credits
            scan.llm_calls = self.ctx.budget.llm_calls
            scan.summary = {
                "counters": c, "errors": self.errors[:20], "credits_by_stage": self.ctx.budget.used_credits,
                "incidents_touched": self.touched, "unconfirmed": self.unconfirmed, "lifecycle_counts": counts,
            }
            for stage, credits in self.ctx.budget.used_credits.items():
                s.add(CreditLedger(day=self.plan.clock.today_str(), scan_id=self.scan_id, stage=stage,
                                   credits=credits, mode=self.plan.mode))
            s.commit()
        await self.emit("orchestrator", "scan_finished", {"status": status, "credits": self.ctx.budget.total_credits,
                                                          "llm_calls": self.ctx.budget.llm_calls, "counters": c})
        return status


def create_scan_row(plan: ScanPlan) -> int:
    with Session(get_engine(plan.db_mode)) as s:
        scan = Scan(mode=plan.mode, city=plan.city, scenario=plan.scenario, categories=plan.categories,
                    started_at=to_naive_utc(plan.clock.now()), clock_now=to_naive_utc(plan.clock.now()))
        s.add(scan)
        s.commit()
        s.refresh(scan)
        return int(scan.id)


def running_scan_elsewhere(db_mode: str, city: str | None = None) -> int | None:
    """A scan another process (the collector, or the API server) is running right now, per the
    database. A 'running' row older than twice the scan deadline is a crashed scan, not a live one."""
    stale = timedelta(seconds=get_settings().scan_deadline_s * 2 + 120)
    with Session(get_engine(db_mode)) as s:
        q = select(Scan).where(Scan.status == "running")
        if city:
            q = q.where(Scan.city == city)
        row = s.exec(q.order_by(Scan.id.desc())).first()
        if row and Clock().now() - from_db(row.started_at) < stale:
            return int(row.id)
    return None


def scan_summary(scan_id: int, db_mode: str = "live") -> dict:
    with Session(get_engine(db_mode)) as s:
        row = s.get(Scan, scan_id)
        if not row:
            return {}
        return {"status": row.status, "credits_used": row.credits_used, "llm_calls": row.llm_calls,
                "touched": len((row.summary or {}).get("incidents_touched") or [])}


async def start_scan(mode: str, categories: list[str] | None = None, *, background: bool = True,
                     step_delay_s: float | None = None, city: str | None = None) -> tuple[int, str]:
    """Start a scan of one city. Raises ScanBusy if that city is already being scanned in this process
    (review R4) or, for live scans, in another process (collector + API server share one database).
    Returns (scan_id, db_mode)."""
    plan = plan_for(mode, categories, step_delay_s=step_delay_s, city=city)
    lock, cur = _for(plan.city)
    if lock.locked():
        raise ScanBusy(cur["scan_id"], cur["mode"])
    await lock.acquire()
    try:
        if plan.db_mode == "live":
            other = running_scan_elsewhere("live", plan.city)
            if other is not None:
                raise ScanBusy(other, "live")
        if plan.db_mode == "demo":
            seed_demo_db()
        scan_id = create_scan_row(plan)
        cur.update(scan_id=scan_id, mode=plan.db_mode)
    except Exception:
        lock.release()
        raise

    async def go() -> None:
        try:
            await ScanRunner(plan, scan_id).run()
        finally:
            cur.update(scan_id=None, mode=None, task=None)
            lock.release()

    if background:
        cur["task"] = asyncio.create_task(go())
    else:
        await go()
    return scan_id, plan.db_mode


async def run_with_plan(plan: ScanPlan) -> tuple[int, str]:
    """Used by the cassette builder and tests: run synchronously with a custom plan."""
    if _lock.locked():
        raise ScanBusy(_current["scan_id"], _current["mode"])
    async with _lock:
        if plan.db_mode == "demo":
            seed_demo_db()
        scan_id = create_scan_row(plan)
        status = await ScanRunner(plan, scan_id).run()
        return scan_id, status
