"""Regression tests for the data-audit findings (suggestions.md, 2c6c92f)."""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.agents import orchestrator
from app.db.models import Incident, IncidentLocality, Source
from app.db.session import get_engine
from app.demo.scenario import Scenario
from app.scoring.matching import MatchItem, match_key, restoration_matches, same_incident
from app.services.sources import classify

IST = timezone(timedelta(hours=5, minutes=30))


def at(h, m=0):
    return datetime(2026, 11, 30, h, m, tzinfo=IST)


# -- source registry: authority only from reviewed hostnames
def test_news_article_mentioning_a_utility_keeps_its_publisher_class():
    assert classify("https://timesofindia.indiatimes.com/city/jaipur/jvvnl-phed-outage/123.cms")[0] == "established_news"
    assert classify("https://www.bhaskar.com/local/jaipur/phed-water-cut-jaipurtraffic/")[0] == "local_news"
    assert classify("https://random-blog.in/jvvnl-bill-tips")[0] == "unverified"


def test_authority_needs_the_reviewed_host_and_path():
    assert classify("https://energy.rajasthan.gov.in/jvvnl/notice/123")[0] == "utility"
    assert classify("https://energy.rajasthan.gov.in/jvvnlfake/x")[0] == "official_gov"  # path prefix, not substring
    assert classify("https://phedwater.rajasthan.gov.in/shutdown")[0] == "utility"
    assert classify("https://jvvnl.evil.example/notice")[0] == "unverified"


# -- matching: each page's own time evidence
def test_vague_report_matches_on_its_own_publish_time_not_a_borrowed_start():
    exact = MatchItem(category="water_disruption", locality_ids={"malviya-nagar"}, event_start=at(6, 30))
    vague = MatchItem(category="water_disruption", locality_ids={"malviya-nagar"}, observed_at=at(8, 50))
    assert match_key(vague) is not None and same_incident(exact, vague)
    yesterday = MatchItem(category="water_disruption", locality_ids={"malviya-nagar"}, observed_at=at(8, 50) - timedelta(days=2))
    assert not same_incident(exact, yesterday)
    assert match_key(MatchItem(category="water_disruption", locality_ids={"malviya-nagar"})) is None


def test_restoration_uses_its_effective_time():
    outage = MatchItem(category="electricity_outage", locality_ids={"sitapura"}, event_start=at(9), event_end=at(13))
    restore = MatchItem(category="electricity_outage", locality_ids={"sitapura"}, status_at=at(9, 25))
    assert restoration_matches(restore, outage)
    assert not restoration_matches(MatchItem(category="electricity_outage", locality_ids={"sitapura"}), outage)


# -- scenario records say only what their page says
def test_scenario_times_are_supported_by_their_own_page():
    sc = Scenario.load("jaipur-synthetic")
    ex = {pid: p["extract"][0] for pid, p in sc.pages.items()}
    for pid in ("P6", "P7"):
        assert ex[pid]["event_start"] is None and ex[pid]["time_text"]
    for pid in ("P1", "P2", "P3"):
        assert ex[pid]["event_end"] is None and ex[pid]["expected_end"] == "2026-11-30T12:00:00+05:30"
    assert ex["P14"]["event_start"] is None and ex["P14"]["status_at"] == "2026-11-30T09:25:00+05:30"


def _demo():
    asyncio.run(orchestrator.start_scan("demo", background=False, step_delay_s=0))


def test_demo_keeps_forecast_restoration_and_onset_apart():
    _demo()
    with Session(get_engine("demo")) as s:
        today = s.exec(select(Incident).where(Incident.id.startswith("CIV-20261130-"))).all()
        k = {(i.category, i.locality_id, i.kind): i for i in today}
        vai = k[("electricity_outage", "vaishali-nagar", "reported")]
        assert vai.event_end is None and vai.expected_end is not None and not vai.restoration_overdue

        # P6 (resident, "since morning") still corroborates Malviya Nagar, without a borrowed 06:30 start
        mal = k[("water_disruption", "malviya-nagar", "reported")]
        p6 = s.exec(select(Source).where(Source.incident_id == mal.id, Source.url.contains("88231"))).one()
        assert p6.stance == "supports" and p6.event_time is None

        # P14 restores Sitapura only, effective 09:25; the planned 09:00 start is untouched
        jag = k[("electricity_outage", "jagatpura", "planned")]
        areas = {a.locality_id: a for a in s.exec(select(IncidentLocality).where(IncidentLocality.incident_id == jag.id)).all()}
        assert areas["sitapura"].status == "restored" and areas["jagatpura"].status == "affected"
        assert areas["sitapura"].status_at.replace(tzinfo=timezone.utc).astimezone(IST) == at(9, 25)
        assert jag.event_start.replace(tzinfo=timezone.utc).astimezone(IST) == at(9)


def test_estimate_expiring_flags_overdue_but_keeps_last_confirmed_status():
    _demo()
    with Session(get_engine("demo")) as s:
        vai = s.exec(select(Incident).where(Incident.locality_id == "vaishali-nagar",
                                            Incident.id.startswith("CIV-20261130-"))).one()
        before = (vai.status_claim, vai.lifecycle, vai.verification_status)
        assert not orchestrator.mark_overdue(s, vai, at(11, 30))
        assert orchestrator.mark_overdue(s, vai, at(12, 30))  # past "expected by noon", nothing confirmed
        assert (vai.status_claim, vai.lifecycle, vai.verification_status) == before
        assert vai.status_claim == "ongoing" and vai.event_end is None
