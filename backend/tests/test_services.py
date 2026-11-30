import asyncio
from datetime import datetime, timedelta

import httpx
import pytest

from app import cassettes, prompts
from app.agents.recommendation import guard_instruction
from app.scoring.risk import Report, detect_recurrence, detect_surges
from app.services.budget import BudgetExceeded, ScanBudget
from app.services.clock import IST, Clock
from app.services.gazetteer import get_gazetteer
from app.services.retry import with_retries
from app.services.sources import classify, search_hint_domains
from app.services.transport import CassetteStore, ExternalCallError, ReplayMiss, ReplayTransport, TransportRequest


def test_frozen_clock():
    c = Clock("2026-11-30T09:30:00+05:30")
    assert c.frozen and c.now() == datetime(2026, 11, 30, 9, 30, tzinfo=IST) and c.today_str() == "2026-11-30"
    assert not Clock().frozen


def test_llm_key_ignores_prompt_text_and_version():
    a = TransportRequest("llm", "extract", {"step": "extract", "input_hash": "abc"}, prompt_version="v1")
    b = TransportRequest("llm", "extract", {"step": "extract", "input_hash": "abc"}, prompt_version="v2")
    assert a.key == b.key
    c = TransportRequest("llm", "extract", {"step": "extract", "input_hash": "abd"})
    assert a.key != c.key


def test_replay_miss_names_key(tmp_path):
    store = CassetteStore("none", root=tmp_path)
    req = TransportRequest("scrapingdog.search", "google", {"query": "q", "page": 0, "country": "in"})
    with pytest.raises(ReplayMiss) as exc:
        asyncio.run(ReplayTransport(store).call(req))
    assert req.key in str(exc.value)


def test_cassette_verify_flags_old_prompt_version(tmp_path):
    store = CassetteStore("s", root=tmp_path)
    store.put(TransportRequest("llm", "extract", {"step": "extract", "input_hash": "x"}, prompt_version="extract-v0"),
              {"json": {}}, "2026-11-30")
    store.put(TransportRequest("llm", "stance", {"step": "stance", "input_hash": "y"},
                               prompt_version=prompts.STANCE_VERSION), {"json": {}}, "2026-11-30")
    stale = cassettes.stale_entries(store)
    assert [s[1] for s in stale] == ["extract"]


def test_demo_cassettes_match_current_prompts():
    store = CassetteStore("jaipur-synthetic")
    assert store.entries, "run python -m app.demo.build"
    assert cassettes.stale_entries(store) == []


def test_retry_then_success_and_non_retryable():
    calls = {"n": 0}
    req = httpx.Request("GET", "https://x")

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.HTTPStatusError("busy", request=req, response=httpx.Response(429, request=req))
        return "ok"

    assert asyncio.run(with_retries(flaky, "t", backoff=(0, 0))) == "ok" and calls["n"] == 3

    async def bad():
        raise httpx.HTTPStatusError("bad", request=req, response=httpx.Response(400, request=req))

    with pytest.raises(ExternalCallError) as exc:
        asyncio.run(with_retries(bad, "t", backoff=(0, 0)))
    assert exc.value.status == 400

    async def always_timeout():
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ExternalCallError) as exc2:
        asyncio.run(with_retries(always_timeout, "t", backoff=(0, 0)))
    assert "timeout" in str(exc2.value)


def test_budget_stage_and_daily_caps():
    b = ScanBudget(stage_credits={"discovery": 10, "corroboration": 5}, daily_left=12, llm_calls_max=1)
    b.reserve_credits("discovery", 5)
    b.reserve_credits("discovery", 5)
    with pytest.raises(BudgetExceeded):
        b.reserve_credits("discovery", 1)
    with pytest.raises(BudgetExceeded):
        b.reserve_credits("corroboration", 5)  # daily: only 2 left
    b.reserve_llm_call("extract")
    with pytest.raises(BudgetExceeded):
        b.reserve_llm_call("extract")
    b.refund_credits("discovery", 5)
    assert b.used_credits["discovery"] == 5 and b.daily_left == 7


def test_live_scan_without_keys_is_partial_and_charges_nothing():
    from sqlmodel import Session
    from app.agents import orchestrator
    from app.db.models import Scan
    from app.db.session import get_engine
    sid, _ = asyncio.run(orchestrator.start_scan("live", background=False, step_delay_s=0))
    with Session(get_engine("live")) as s:
        scan = s.get(Scan, sid)
        assert scan.status == "partial" and scan.credits_used == 0
        assert "SCRAPINGDOG_API_KEY is not set" in scan.summary["errors"][0]


def test_gazetteer_aliases_hindi_and_unknown():
    gz = get_gazetteer()
    assert gz.resolve("Mansrovar").id == "mansarovar"
    assert gz.resolve("मालवीय नगर").id == "malviya-nagar"
    assert gz.resolve("Shanti Vihar colony") is None
    assert [l.id for l in gz.find_all("Any road closure in Amer?")] == ["amer"]
    assert [l.id for l in gz.find_all("मालवीय नगर में पानी?")] == ["malviya-nagar"]
    ids = [l.id for l in gz.find_all("power cut near New Sanganer Road and Vaishali Nagar, Jaipur")]
    assert ids == ["new-sanganer-road", "vaishali-nagar"]


def test_source_classes_and_single_domain_list():
    assert classify("https://www.bhaskar.com/x")[0] == "local_news"
    assert classify("https://energy.rajasthan.gov.in/jvvnl/notice.pdf")[0] == "utility"
    assert classify("https://jda.rajasthan.gov.in/x")[0] == "official_gov"
    assert classify("https://random-blog.example.org/x")[0] == "unverified"
    for d in search_hint_domains():
        assert classify(f"https://{d}/a")[0] != "unverified"


def test_instruction_guard():
    text = {"https://t/adv": "Tonk Road closed from 8 am to 6 pm. Traffic diverted via JLN Marg."}
    ok = {"action": "Use JLN Marg until 6 pm", "reason": "advisory", "source_url": "https://t/adv"}
    assert guard_instruction(ok, text)[0]
    assert not guard_instruction({**ok, "action": "Use JLN Marg until 8 pm"}, text)[0]
    assert not guard_instruction({**ok, "action": "Call 0141 2222222 for help"}, text)[0]
    assert not guard_instruction({**ok, "source_url": "https://elsewhere"}, text)[0]


def test_risk_thresholds():
    now = datetime(2026, 11, 30, 9, 30, tzinfo=IST)
    three = [Report("water_disruption", "m", now - timedelta(minutes=30 * i), "X") for i in range(1, 4)]
    assert len(detect_surges(three, now)) == 1
    assert detect_surges(three[:2], now) == []
    baseline = [Report("water_disruption", "m", now - timedelta(days=1, hours=i), "Y") for i in range(60)]
    assert detect_surges(three + baseline, now) == []  # 3 is below 3x the busy baseline
    hist = [(f"I{i}", "electricity_outage", "v", now - timedelta(days=d)) for i, d in enumerate([1, 10, 25])]
    assert len(detect_recurrence(hist, now)) == 1
    assert detect_recurrence(hist[:2] + [("I9", "electricity_outage", "v", now - timedelta(days=40))], now) == []
