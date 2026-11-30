"""Build demo cassettes from a hand-written scenario.

    python -m app.demo.build [scenario]

Runs the REAL pipeline against ScenarioTransport while recording every call, with the clock
frozen at the scenario's recorded_at. Demo mode then replays the saved cassettes.
"""
from __future__ import annotations

import asyncio
import sys

from app.agents.common import CATEGORIES
from app.agents.orchestrator import ScanPlan, run_with_plan
from app.config import get_settings
from app.demo.scenario import Scenario, ScenarioTransport, gazetteer_check
from app.services.clock import Clock
from app.services.transport import CassetteStore, RecordingTransport


async def build(name: str) -> tuple[int, str, int]:
    scenario = Scenario.load(name)
    store = CassetteStore(name)
    store.entries = {}
    store.meta = {"scenario": name, "synthetic": scenario.synthetic, "labels": scenario.data.get("labels"),
                  "description": scenario.description,
                  "recorded_at": scenario.recorded_at}
    plan = ScanPlan(
        mode="build", categories=list(CATEGORIES),
        transport=RecordingTransport(ScenarioTransport(scenario), store, scenario.recorded_at),
        clock=Clock(scenario.recorded_at), db_mode="demo", store=store, scenario=name, step_delay_s=0,
    )
    scan_id, status = await run_with_plan(plan)
    return scan_id, status, len(store.entries)


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else get_settings().demo_scenario
    missing = gazetteer_check(Scenario.load(name))
    if missing:
        print("Names not in the gazetteer (will be 'location unconfirmed'):", *missing, sep="\n  ")
    scan_id, status, n = asyncio.run(build(name))
    print(f"Built scenario '{name}': scan {scan_id} {status}, {n} cassette entries")


if __name__ == "__main__":
    main()
