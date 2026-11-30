"""Backend support for the four feature views: heatmap, evolution tracker, Ask, early warning."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.db.session import add_missing_columns, make_engine_at
from app.main import app
from app.scoring.risk import Report, detect_citywide
from app.services.ask import coverage_query
from tests.test_api import recorded_data  # noqa: F401  (replayed database for the API)

client = TestClient(app)
IST = timezone(timedelta(hours=5, minutes=30))


def test_old_database_gets_new_columns_instead_of_breaking(tmp_path):
    path = tmp_path / "old.db"
    engine = make_engine_at(str(path))
    with engine.begin() as c:
        c.execute(text('ALTER TABLE incidentsnapshot DROP COLUMN area_status'))
    assert "area_status" not in {x["name"] for x in inspect(engine).get_columns("incidentsnapshot")}
    assert add_missing_columns(engine) == ["incidentsnapshot.area_status"]
    assert "area_status" in {x["name"] for x in inspect(engine).get_columns("incidentsnapshot")}


def test_open_closed_scope():
    open_ = client.get("/api/incidents?scope=open").json()["incidents"]
    closed = client.get("/api/incidents?scope=closed").json()["incidents"]
    every = client.get("/api/incidents?scope=all").json()["incidents"]
    assert all(i["lifecycle"] != "RESOLVED" for i in open_) and all(i["lifecycle"] == "RESOLVED" for i in closed)
    assert len(every) == len(open_) + len(closed) and closed  # the seeded history has resolved incidents


def test_evolution_history_records_each_area():
    jag = next(i for i in client.get("/api/incidents").json()["incidents"] if i["locality"]["id"] == "jagatpura")
    timeline = client.get(f"/api/incidents/{jag['id']}").json()["evidence_chain"]["timeline"]
    assert timeline[0]["area_status"] == {"jagatpura": "affected", "sitapura": "affected"}
    assert timeline[-1]["area_status"] == {"jagatpura": "affected", "sitapura": "restored"}  # Sitapura back early


def test_heatmap_can_include_unconfirmed_and_counts_open_incidents():
    strict = client.get("/api/heatmap?window=30d").json()
    loose = client.get("/api/heatmap?window=30d&include_unconfirmed=true").json()
    assert len(loose["points"]) >= len(strict["points"])
    assert all(p["verification_status"] in ("verified", "partially_verified") for p in strict["points"])
    top = strict["needs_attention"][0]
    assert {"open", "total", "score"} <= set(top) and top["total"] >= top["open"]


def test_citywide_surge_is_a_signal_not_a_prediction():
    now = datetime(2026, 11, 30, 12, tzinfo=IST)
    recent = [Report("electricity_outage", "", now - timedelta(hours=h), f"i{h}") for h in range(5)]
    quiet_past = [Report("electricity_outage", "x", now - timedelta(days=d), f"o{d}") for d in (5, 10)]
    sig = detect_citywide(recent + quiet_past, now)
    assert len(sig) == 1 and sig[0].locality_id == "citywide" and "not a prediction" in sig[0].detail
    assert detect_citywide(recent[:2] + quiet_past, now) == []  # too few reports


def test_ask_news_query_follows_the_question_language():
    q, lang = coverage_query("कल मानसरोवर में बिजली कटौती?", {"category": "electricity_outage",
                                                            "locality_ids": ["mansarovar"]}, "Jaipur", "जयपुर")
    assert lang == "hi" and q == "जयपुर मानसरोवर बिजली कटौती when:7d"
    q, lang = coverage_query("Any water problem in Vaishali Nagar?", {"category": "water_disruption",
                                                                     "locality_ids": ["vaishali-nagar"]},
                             "Jaipur", "जयपुर")
    assert lang == "en" and q == "Jaipur Vaishali Nagar water supply when:7d"


def test_ask_without_key_still_answers_from_evidence_and_skips_news():
    r = client.post("/api/ask", json={"question": "Is there any electricity disruption near Vaishali Nagar?"}).json()
    assert r["citations"] and r["latest_coverage"]["skipped"] == "news lookup disabled"


def test_a_closed_incident_is_never_reopened_by_reverification():
    import asyncio as _a

    from sqlmodel import Session, select

    from app.agents import orchestrator
    from app.db.models import Incident
    from app.db.session import get_engine
    with Session(get_engine("demo")) as s:
        closed = s.exec(select(Incident).where(Incident.lifecycle == "RESOLVED",
                                               Incident.locality_id.is_not(None))).first()
    assert closed is not None
    runner = orchestrator.ScanRunner(orchestrator.plan_for("demo", step_delay_s=0), scan_id=0)
    _a.run(runner.verify(closed.id, stage="revisit"))
    with Session(get_engine("demo")) as s:
        assert s.get(Incident, closed.id).lifecycle == "RESOLVED"


def test_cities_are_isolated_and_listed():
    from app.services.city import use_city
    from app.services.gazetteer import get_gazetteer
    data = client.get("/api/cities").json()
    states = {s["state"]: s["cities"] for s in data["states"]}
    assert data["default"] == "jaipur" and len(states) >= 30
    jaipur = next(c for c in states["Rajasthan"] if c["slug"] == "jaipur")
    assert jaipur["total"] > 0
    # another city sees none of Jaipur's reports, areas or signals
    assert client.get("/api/incidents?city=delhi&scope=all").json()["count"] == 0
    assert client.get("/api/risk-signals?city=delhi").json()["signals"] == []
    assert client.get("/api/meta?city=delhi").json()["city"] == "Delhi"
    assert client.get("/api/incidents?city=atlantis").status_code == 404
    with use_city("delhi"):
        assert get_gazetteer().resolve("Malviya Nagar") is None  # Jaipur's list never applies to Delhi
    with use_city("jaipur"):
        assert get_gazetteer().resolve("Malviya Nagar").id == "malviya-nagar"


def test_parallel_scans_of_different_cities_use_their_own_lock():
    import asyncio as _a

    from app.agents import orchestrator
    a, _ = orchestrator._for("delhi")
    b, _ = orchestrator._for("mumbai")
    assert a is not b and orchestrator._for("jaipur")[0] is orchestrator._lock
    plan = orchestrator.plan_for("live", city="pune")
    assert plan.city == "pune" and orchestrator.plan_for("live").city == "jaipur"
    _a.run(_a.sleep(0))


def test_each_key_is_used_where_it_is_set():
    from app.services import scrapingdog as sd
    s = sd.get_settings()
    base = s.scrapingdog_api_key
    with sd.use_key("KEY-B"):
        assert sd.api_key() == "KEY-B"
    assert sd.api_key() == base
