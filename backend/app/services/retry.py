"""Retry-then-degrade for live external calls (review R8)."""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, TypeVar

import httpx

from app.services.transport import ExternalCallError

T = TypeVar("T")

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
BACKOFF_S = (1.0, 3.0)  # two retries


async def with_retries(fn: Callable[[], Awaitable[T]], label: str, backoff: tuple[float, ...] = BACKOFF_S) -> T:
    last: Exception | None = None
    for attempt in range(len(backoff) + 1):
        try:
            return await fn()
        except httpx.TimeoutException as exc:
            last = ExternalCallError(f"{label}: timeout", retryable=True)
        except httpx.TransportError as exc:
            last = ExternalCallError(f"{label}: network error {exc.__class__.__name__}", retryable=True)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            last = ExternalCallError(f"{label}: HTTP {status}", status=status, retryable=status in RETRYABLE_STATUS)
            if status not in RETRYABLE_STATUS:
                raise last from exc
        except ExternalCallError as exc:
            last = exc
            if not exc.retryable:
                raise
        if attempt < len(backoff):
            await asyncio.sleep(backoff[attempt])
    assert last is not None
    raise last
