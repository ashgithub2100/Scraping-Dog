"""ScenarioTransport: answers external calls from a hand-written scenario file.

Used ONLY by `python -m app.demo.build` to produce synthetic cassettes. At demo time the
pipeline replays those cassettes (ReplayTransport), exactly like recorded real data.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from app.config import SCENARIO_DIR
from app.services.gazetteer import get_gazetteer
from app.services.scrapingdog import domain_of
from app.services.transport import ReplayMiss, Transport, TransportRequest


class Scenario:
    def __init__(self, data: dict):
        self.data = data
        self.name: str = data["scenario"]
        self.recorded_at: str = data["recorded_at"]
        self.synthetic: bool = bool(data.get("synthetic", True))
        self.description: str = data.get("description", "")
        self.pages: dict[str, dict] = data["pages"]
        self.by_url = {p["url"]: (pid, p) for pid, p in self.pages.items()}

    @classmethod
    def load(cls, name: str, root: Path = SCENARIO_DIR) -> "Scenario":
        with open(root / f"{name}.yaml", encoding="utf-8") as fh:
            return cls(yaml.safe_load(fh))

    def search(self, query: str) -> list[dict]:
        q = query.lower()
        ids: list[str] = []
        for rule in self.data.get("searches", []):
            if any(t.lower() in q for t in rule["terms"]):
                ids += [i for i in rule["results"] if i not in ids]
        out = []
        for pid in ids:
            p = self.pages[pid]
            out.append({"title": p["title"], "url": p["url"], "snippet": p.get("snippet", ""),
                        "date": p.get("date"), "domain": domain_of(p["url"])})
        return out

    def page(self, url: str) -> dict:
        _, p = self.by_url[url]
        ctype = "application/pdf" if url.endswith(".pdf") else "text/html"
        return {"url": url, "text": " ".join(p["text"].split()), "content_type": ctype,
                "published_at": p.get("published_at")}

    def extract(self, url: str) -> dict:
        _, p = self.by_url[url]
        return {"incidents": p.get("extract", [])}

    def stance(self, claim_locality: str, sources: list[dict]) -> dict:
        table = self.data.get("stance", {}).get(claim_locality, {})
        judgments = []
        for s in sources:
            pid, _ = self.by_url.get(s["url"], (None, None))
            j = table.get(pid) if pid else None
            if j:
                judgments.append({"id": s["id"], **j})
            else:
                judgments.append({"id": s["id"], "stance": "unrelated", "status_claim": "unknown",
                                  "locality": None, "event_time": None, "quote": ""})
        return {"judgments": judgments}

    def recommend(self, key: str) -> dict:
        items = []
        for it in self.data.get("recommend", {}).get(key, []):
            items.append({"audience": it["audience"], "action": it["action"], "reason": it["reason"],
                          "source_url": self.pages[it["page"]]["url"]})
        return {"instructions": items}


class ScenarioTransport(Transport):
    name = "scenario"

    def __init__(self, scenario: Scenario):
        self.s = scenario

    async def call(self, req: TransportRequest) -> dict[str, Any]:
        if req.service == "scrapingdog.search":
            return {"results": self.s.search(req.key_parts["query"])}
        if req.service == "scrapingdog.scrape":
            return self.s.page(req.key_parts["url"])
        if req.service == "llm":
            m = req.meta
            if req.op == "extract":
                return {"json": self.s.extract(m["url"])}
            if req.op == "stance":
                return {"json": self.s.stance(m["claim_locality"], m["sources"])}
            if req.op == "recommend":
                return {"json": self.s.recommend(m["key"])}
        # e.g. Ask questions: not part of the recording, so replay will miss and use the fallback
        raise ReplayMiss(req.key, req)


def gazetteer_check(scenario: Scenario) -> list[str]:
    """Names in the scenario that do not resolve (expected only for deliberate 'unconfirmed' cases)."""
    gz = get_gazetteer()
    missing = []
    for pid, p in scenario.pages.items():
        for inc in p.get("extract", []):
            for name in inc.get("localities", []):
                if gz.resolve(name) is None:
                    missing.append(f"{pid}: {name}")
    return missing
