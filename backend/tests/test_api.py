"""API tests. The API serves only the live database. To test it without spending credits, the
fixture fills a database by replaying the recorded synthetic scenario through the real pipeline,
points the API at that database, and freezes the API clock at the recording time."""
import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents import orchestrator
from app.api import routes
from app.main import app
from app.services.clock import Clock
from app.services.transport import CassetteStore

client = TestClient(app)
SNAPSHOT = Path(__file__).parent / "openapi_paths.json"
ADMIN = {"X-Admin-Token": "test-token"}  # set in conftest


@pytest.fixture(scope="module", autouse=True)
def recorded_data():
    asyncio.run(orchestrator.start_scan("demo", background=False, step_delay_s=0))
    recorded_at = CassetteStore("jaipur-synthetic").recorded_at
    mp = pytest.MonkeyPatch()
    mp.setattr(routes, "DB", "demo")  # the replay database, standing in for the live one
    mp.setattr(routes, "Clock", lambda *a, **k: Clock(recorded_at))
    yield
    mp.undo()


def test_scans_need_admin_token():
    assert client.post("/api/scans", json={}).status_code == 401
    assert client.post("/api/scans", json={}, headers={"X-Admin-Token": "wrong"}).status_code == 401


def test_second_scan_gets_409_with_stream_url():
    async def scenario():
        await orchestrator._lock.acquire()
        orchestrator._current.update(scan_id=99, mode="live")
        try:
            with pytest.raises(orchestrator.ScanBusy):
                await orchestrator.start_scan("live", background=False)
        finally:
            orchestrator._current.update(scan_id=None, mode=None)
            orchestrator._lock.release()
    asyncio.run(scenario())


def test_old_mode_parameter_is_ignored():
    with_mode = client.get("/api/incidents?mode=demo").json()
    without = client.get("/api/incidents").json()
    assert with_mode == without and without["count"] > 0


def test_incidents_and_evidence_chain():
    data = client.get("/api/incidents").json()
    ids = {i["locality"]["id"]: i for i in data["incidents"]}
    assert {"vaishali-nagar", "malviya-nagar", "tonk-road", "jagatpura", "mansarovar"} <= set(ids)
    detail = client.get(f"/api/incidents/{ids['malviya-nagar']['id']}").json()
    chain = detail["evidence_chain"]
    assert {f["factor"] for f in chain["verification_factors"]} == {"S", "C", "T", "L"}
    assert {f["factor"] for f in chain["severity_factors"]} == {"I", "D", "E", "G", "R"}
    assert any(s["stance"] == "contradicts" for s in chain["sources"])
    assert chain["timeline"] and chain["agent_events"]
    assert detail["event_start"] == "2026-11-30T06:30:00+05:30"  # API times are IST


def test_tomorrow_filter_and_unconfirmed():
    tomorrow = client.get("/api/incidents?when=tomorrow").json()["incidents"]
    assert [i["locality"]["id"] for i in tomorrow] == ["mansarovar"]
    assert len(tomorrow[0]["localities"]) == 4
    assert client.get("/api/unconfirmed").json()["count"] == 2


def test_heatmap_and_risk():
    hm = client.get("/api/heatmap?window=24h").json()
    assert hm["points"] and all(p["weight"] > 0 for p in hm["points"])
    assert all(p["incident_id"] for p in hm["points"])
    risk = client.get("/api/risk-signals").json()
    assert {s["kind"] for s in risk["signals"]} == {"surge", "recurrence", "citywide_surge"}
    city = next(s for s in risk["signals"] if s["kind"] == "citywide_surge")
    assert city["locality_name"] == "All of Jaipur" and city["label"] == "signal, not prediction"


def test_ask_uses_rule_fallback_without_llm_and_cites_incidents():
    r = client.post("/api/ask", json={"question": "Is there any electricity disruption near Vaishali Nagar?"}).json()
    assert r["filters"]["parser"] == "rules" and r["filters"]["category"] == "electricity_outage"
    assert r["citations"] and r["citations"][0]["incident_id"].startswith("CIV-20261130-")
    none = client.post("/api/ask", json={"question": "Any road closure in Amer?"}).json()
    assert none["citations"] == [] and none["answer"].startswith("No verified reports found")
    hindi = client.post("/api/ask", json={"question": "कल मानसरोवर में बिजली कटौती?"}).json()
    assert hindi["filters"]["when"] == "tomorrow" and hindi["citations"]


def test_meta_and_health_are_live():
    meta = client.get("/api/meta").json()
    assert meta["mode"] == "live" and "badge" not in meta and "clock_frozen" not in meta
    assert meta["last_updated_at"] and meta["latest_scan"]["status"] == "completed"
    health = client.get("/api/health").json()
    assert health["mode"] == "live" and "demo" not in health and health["llm_models"]


def test_openapi_paths_snapshot():
    paths = sorted(app.openapi()["paths"].keys())
    if not SNAPSHOT.exists():
        SNAPSHOT.write_text(json.dumps(paths, indent=1))
    assert paths == json.loads(SNAPSHOT.read_text()), "API contract changed: update docs/API.md and the snapshot"
