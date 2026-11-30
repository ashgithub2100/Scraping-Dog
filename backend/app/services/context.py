"""Everything one scan needs: transport, clock, budget, concurrency limits, event emitter."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.services.budget import ScanBudget
from app.services.clock import Clock
from app.services.transport import Transport

Emit = Callable[[str, str, dict[str, Any]], Awaitable[None]]


async def _noop_emit(agent: str, step: str, payload: dict[str, Any]) -> None:
    return None


@dataclass
class ScanContext:
    mode: str
    transport: Transport
    clock: Clock
    budget: ScanBudget
    scan_id: int | None = None
    emit: Emit = _noop_emit
    scrape_sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))
    llm_sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(3))
    step_delay_s: float = 0.0
    counters: dict[str, int] = field(default_factory=lambda: {
        "searches": 0, "scrapes": 0, "fetch_failed": 0, "llm_calls": 0, "llm_skipped": 0,
    })

    def bump(self, name: str, n: int = 1) -> None:
        self.counters[name] = self.counters.get(name, 0) + n
