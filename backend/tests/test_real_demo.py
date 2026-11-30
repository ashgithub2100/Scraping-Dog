"""Golden test for the REAL scenario (jaipur-real-20261012): real Jaipur pages retrieved with
Scrapingdog, replayed through the real pipeline as of 12 Oct 2026 11:00 IST."""
import asyncio

import pytest
from sqlmodel import Session, select

from app.agents import orchestrator
from app.config import get_settings
from app.db.models import Incident, IncidentLocality, Scan, Source
from app.db.session import get_engine


@pytest.fixture
def real_scenario(monkeypatch):
    monkeypatch.setenv("DEMO_SCENARIO", "jaipur-real-20261012")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def test_real_scenario_outcome(real_scenario):
    scan_id, _ = asyncio.run(orchestrator.start_scan("demo", background=False, step_delay_s=0))
    with Session(get_engine("demo")) as s:
        assert s.get(Scan, scan_id).status == "completed"
        incs = s.exec(select(Incident)).all()
        assert len(incs) == 3  # no synthetic history in a real scenario

        def areas(i):
            return {a.locality_id for a in s.exec(select(IncidentLocality).where(IncidentLocality.incident_id == i.id))}

        # Two outlets on the same discom schedule -> ONE incident; both repeat the same authority, so one origin
        live = [i for i in incs if i.category == "electricity_outage" and i.lifecycle != "RESOLVED"]
        assert len(live) == 1
        shut = live[0]
        assert areas(shut) == {"vaishali-nagar", "kanakpura", "gandhi-path"}
        srcs = s.exec(select(Source).where(Source.incident_id == shut.id)).all()
        assert {x.domain for x in srcs} == {"bhaskar.com", "jaipurtimes.org"}
        assert {x.origin_key for x in srcs} == {"authority:electricity_outage"}
        assert shut.verification_status == "needs_investigation" and not shut.stale

        # The 2023 "power cut today" page Google still ranks is dated from its metadata and expires
        old = next(i for i in incs if "mansarovar" in areas(i))
        assert old.event_start.year == 2023 and old.lifecycle == "RESOLVED"

        # The weekend diversion ended the night before: resolved on its announced window
        road = next(i for i in incs if i.category == "road_closure")
        assert road.lifecycle == "RESOLVED" and road.resolution_reason == "schedule_ended"
