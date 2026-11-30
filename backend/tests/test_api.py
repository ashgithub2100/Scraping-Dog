import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents import orchestrator
from app.main import app

client = TestClient(app)
SNAPSHOT = Path(__file__).parent / "openapi_paths.json"


@pytest.fixture(scope="module", autouse=True)
def demo_data():
    asyncio.run(orchestrator.start_scan("demo", background=False, step_delay_s=0))


def test_live_scan_needs_admin_token():
    assert client.post("/api/scans", json={"mode": "live"}).status_code == 401
    assert client.post("/api/scans", json={"mode": "record"}, headers={"X-Admin-Token": "wrong"}).status_code == 401


def test_second_scan_gets_409_with_stream_url():
    async def scenario():
        await orchestrator._lock.acquire()
        orchestrator._current.update(scan_id=99, mode="demo")
        try:
            with pytest.raises(orchestrator.ScanBusy):
                await orchestrator.start_scan("demo", background=False)
        finally:
            orchestrator._current.update(scan_id=None, mode=None)
            orchestrator._lock.release()
    asyncio.run(scenario())


def test_incidents_and_evidence_chain():
    data = client.get("/api/incidents?mode=demo").json()
    ids = {i["locality"]["id"]: i for i in data["incidents"]}
    assert {"vaishali-nagar", "malviya-nagar", "tonk-road", "jagatpura", "mansarovar"} <= set(ids)
    detail = client.get(f"/api/incidents/{ids['malviya-nagar']['id']}?mode=demo").json()
    chain = detail["evidence_chain"]
    assert {f["factor"] for f in chain["verification_factors"]} == {"S", "C", "T", "L"}
    assert {f["factor"] for f in chain["severity_factors"]} == {"I", "D", "E", "G", "R"}
    assert any(s["stance"] == "contradicts" for s in chain["sources"])
    assert chain["timeline"] and chain["agent_events"]
    assert detail["event_start"] == "2026-11-30T06:30:00+05:30"  # API times are IST


def test_tomorrow_filter_and_unconfirmed():
    tomorrow = client.get("/api/incidents?mode=demo&when=tomorrow").json()["incidents"]
    assert [i["locality"]["id"] for i in tomorrow] == ["mansarovar"]
    assert len(tomorrow[0]["localities"]) == 4
    assert client.get("/api/unconfirmed?mode=demo").json()["count"] == 2


def test_heatmap_and_risk():
    hm = client.get("/api/heatmap?mode=demo&window=24h").json()
    assert hm["points"] and all(p["weight"] > 0 for p in hm["points"])
    assert all(p["incident_id"] for p in hm["points"])
    risk = client.get("/api/risk-signals?mode=demo").json()
    assert {s["kind"] for s in risk["signals"]} == {"surge", "recurrence"}


def test_ask_uses_rule_fallback_in_demo_and_cites_incidents():
    r = client.post("/api/ask", json={"question": "Is there any electricity disruption near Vaishali Nagar?", "mode": "demo"}).json()
    assert r["filters"]["parser"] == "rules" and r["filters"]["category"] == "electricity_outage"
    assert r["citations"] and r["citations"][0]["incident_id"].startswith("CIV-20261130-")
    none = client.post("/api/ask", json={"question": "Any road closure in Amer?", "mode": "demo"}).json()
    assert none["citations"] == [] and none["answer"].startswith("No verified reports found")
    hindi = client.post("/api/ask", json={"question": "कल मानसरोवर में बिजली कटौती?", "mode": "demo"}).json()
    assert hindi["filters"]["when"] == "tomorrow" and hindi["citations"]


def test_meta_badge_and_health():
    meta = client.get("/api/meta?mode=demo").json()
    assert meta["clock_frozen"] and "synthetic" in meta["badge"]
    assert client.get("/api/health").json()["demo"]["cassette_entries"] > 0


def test_openapi_paths_snapshot():
    paths = sorted(app.openapi()["paths"].keys())
    if not SNAPSHOT.exists():
        SNAPSHOT.write_text(json.dumps(paths, indent=1))
    assert paths == json.loads(SNAPSHOT.read_text()), "API contract changed: update docs/API.md and the snapshot"
