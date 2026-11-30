"""Every external call (Scrapingdog search/scrape, LLM) goes through one Transport.

- LiveTransport: performs the real call.
- RecordingTransport: performs the real call and saves request+response to a cassette.
- ReplayTransport: answers from a cassette; a missing key raises ReplayMiss naming the key.
- ScenarioTransport (app.demo.scenario): answers from a hand-written scenario file; used only
  to *build* synthetic cassettes, never at demo time.

Cassette keys are stable (review R2): service + op + key_parts. For LLM calls key_parts is
{step, input_hash} and the prompt_version is stored next to the response, so editing a prompt
does not break replay; `python -m app.cassettes verify` lists entries with an older version.
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.config import CASSETTE_DIR


class ReplayMiss(Exception):
    def __init__(self, key: str, req: "TransportRequest"):
        self.key = key
        self.req = req
        super().__init__(f"No cassette entry for {req.service}/{req.op} key={key} parts={req.key_parts}")


class ExternalCallError(Exception):
    """A live call failed after retries (timeout, 429, 5xx, bad payload)."""

    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass
class TransportRequest:
    service: str  # "scrapingdog.search" | "scrapingdog.scrape" | "llm"
    op: str
    key_parts: dict[str, Any]
    live_fn: Callable[[], Awaitable[dict]] | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    prompt_version: str | None = None

    @property
    def key(self) -> str:
        blob = json.dumps({"s": self.service, "o": self.op, "k": self.key_parts}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class CassetteStore:
    """One JSON file per scenario: fixtures/cassettes/<scenario>/cassettes.json (+ meta.json)."""

    def __init__(self, scenario: str, root: Path = CASSETTE_DIR):
        self.dir = root / scenario
        self.path = self.dir / "cassettes.json"
        self.meta_path = self.dir / "meta.json"
        self._lock = threading.Lock()
        self.entries: dict[str, dict] = {}
        self.meta: dict[str, Any] = {}
        if self.path.exists():
            self.entries = json.loads(self.path.read_text(encoding="utf-8"))
        if self.meta_path.exists():
            self.meta = json.loads(self.meta_path.read_text(encoding="utf-8"))

    @property
    def recorded_at(self) -> str | None:
        return self.meta.get("recorded_at")

    def get(self, key: str) -> dict | None:
        return self.entries.get(key)

    def put(self, req: TransportRequest, response: dict, recorded_at: str) -> None:
        with self._lock:
            self.entries[req.key] = {
                "service": req.service,
                "op": req.op,
                "key_parts": req.key_parts,
                "prompt_version": req.prompt_version,
                "recorded_at": recorded_at,
                "response": response,
            }

    def save(self, meta: dict | None = None) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if meta is not None:
            self.meta = meta
        self.path.write_text(json.dumps(self.entries, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        self.meta_path.write_text(json.dumps(self.meta, ensure_ascii=False, indent=1), encoding="utf-8")


class Transport:
    name = "base"

    async def call(self, req: TransportRequest) -> dict:  # pragma: no cover - interface
        raise NotImplementedError


class LiveTransport(Transport):
    name = "live"

    async def call(self, req: TransportRequest) -> dict:
        if req.live_fn is None:
            raise ExternalCallError(f"No live implementation for {req.service}/{req.op}")
        return await req.live_fn()


class RecordingTransport(Transport):
    name = "record"

    def __init__(self, inner: Transport, store: CassetteStore, recorded_at: str):
        self.inner = inner
        self.store = store
        self.recorded_at = recorded_at

    async def call(self, req: TransportRequest) -> dict:
        response = await self.inner.call(req)
        self.store.put(req, response, self.recorded_at)
        return response


class ReplayTransport(Transport):
    name = "replay"

    def __init__(self, store: CassetteStore):
        self.store = store

    async def call(self, req: TransportRequest) -> dict:
        entry = self.store.get(req.key)
        if entry is None:
            raise ReplayMiss(req.key, req)
        return entry["response"]
