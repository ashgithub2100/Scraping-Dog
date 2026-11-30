"""Golden test: replay the demo scenario through the REAL pipeline and check the judge-facing outcome."""
import asyncio

from sqlmodel import Session, select

from app.agents import orchestrator
from app.db.models import Incident, Recommendation, RiskSignal, Scan, Source
from app.db.session import get_engine
from app.services.llm import LLMOutputError
from app.services.transport import ReplayTransport, TransportRequest


def run_demo():
    scan_id, _ = asyncio.run(orchestrator.start_scan("demo", background=False, step_delay_s=0))
    return scan_id


def by_key(rows):
    return {(i.category, i.locality_id, i.kind): i for i in rows}


def test_demo_scan_outcome():
    scan_id = run_demo()
    with Session(get_engine("demo")) as s:
        scan = s.get(Scan, scan_id)
        assert scan.status == "completed", scan.summary
        assert scan.credits_used == 123 and scan.llm_calls == 17
        today = s.exec(select(Incident).where(Incident.id.startswith("CIV-20261130-"))).all()
        k = by_key(today)

        vaishali = k[("electricity_outage", "vaishali-nagar", "reported")]
        assert (vaishali.verification_status, vaishali.lifecycle, vaishali.verification_score) == ("verified", "ACTIONABLE", 82.25)
        copy = s.exec(select(Source).where(Source.incident_id == vaishali.id, Source.domain == "pinkcity-times.example")).one()
        assert copy.syndicated_of is not None  # syndicated copy, not independent

        malviya = k[("water_disruption", "malviya-nagar", "reported")]
        assert malviya.verification_status == "conflicting" and malviya.needs_review and malviya.lifecycle == "MONITORING"
        assert malviya.verification_score == 89.75  # high score, still blocked by the newer utility denial

        tonk = k[("road_closure", "tonk-road", "reported")]
        assert (tonk.verification_status, tonk.lifecycle, tonk.verification_score) == ("verified", "ACTIONABLE", 87.5)

        jag = k[("electricity_outage", "jagatpura", "planned")]
        assert jag.confirmed_by_notice and jag.verification_status == "verified" and jag.verification_score == 85.75

        mans = k[("electricity_outage", "mansarovar", "planned")]
        assert mans.verification_status == "partially_verified" and mans.lifecycle == "MONITORING"
        assert mans.verification_score == 73.25

        unconfirmed = [i for i in today if i.locality_id is None]
        assert sorted(i.locality_raw for i in unconfirmed) == ["Jhalana Doongri", "Shanti Vihar colony"]

        instr = s.exec(select(Recommendation).where(Recommendation.type == "instruction")).all()
        assert {r.incident_id for r in instr} == {vaishali.id, tonk.id, jag.id}
        assert all(r.source_url for r in instr)

        signals = {(r.kind, r.locality_id) for r in s.exec(select(RiskSignal).where(RiskSignal.active == True)).all()}  # noqa: E712
        assert signals == {("surge", "malviya-nagar"), ("recurrence", "vaishali-nagar")}


def test_demo_scan_is_repeatable():
    first = run_demo()
    with Session(get_engine("demo")) as s:
        a = sorted((i.id, i.verification_score, i.lifecycle) for i in s.exec(select(Incident)).all())
    run_demo()
    with Session(get_engine("demo")) as s:
        b = sorted((i.id, i.verification_score, i.lifecycle) for i in s.exec(select(Incident)).all())
    assert a == b and first == 1  # demo DB is rebuilt each time


class FlakyReplay(ReplayTransport):
    """Replay, but the AI returns broken JSON for one page."""

    async def call(self, req: TransportRequest):
        if req.service == "llm" and req.op == "extract" and "tonk-road-closure" in req.meta.get("url", ""):
            raise LLMOutputError("extract: invalid JSON after one repair retry")
        return await super().call(req)


def test_invalid_ai_output_degrades_to_partial_scan():
    plan = orchestrator.plan_for("demo", step_delay_s=0)
    plan.transport = FlakyReplay(plan.store)
    scan_id, status = asyncio.run(orchestrator.run_with_plan(plan))
    assert status == "partial"
    with Session(get_engine("demo")) as s:
        scan = s.get(Scan, scan_id)
        # 2 skips: the broken extraction, then the stance check on that same page during
        # corroboration (no recording exists for it), which also degrades instead of crashing
        assert scan.summary["counters"]["llm_skipped"] == 2
        tonk = s.exec(select(Incident).where(Incident.locality_id == "tonk-road")).one()
        # still verified from the official advisory + nothing else -> partially verified, scan kept going
        assert tonk.verification_status == "partially_verified"
