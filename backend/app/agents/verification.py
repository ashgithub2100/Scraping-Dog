"""Verification Agent: gather independent evidence and label each source's stance.

The LLM labels stance (one batched call per claim, review O7). Scores are computed by
app.scoring.verification in code.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

from app import prompts
from app.agents.common import Page
from app.agents.discovery import fetch_page
from app.config import get_settings, queries_config
from app.services import llm, scrapingdog
from app.services.budget import BudgetExceeded
from app.services.clock import parse_dt
from app.services.context import ScanContext
from app.services.gazetteer import get_gazetteer
from app.services.sources import classify
from app.services.transport import ExternalCallError, ReplayMiss, sha

MAX_NEW_SOURCES = 4


@dataclass
class Claim:
    incident_id: str
    category: str
    locality_id: str
    locality_en: str
    locality_hi: str
    event_start: str | None
    description: str


@dataclass
class NewEvidence:
    page: Page
    stance: str
    status_claim: str | None
    locality_id: str | None
    event_time: str | None
    quote: str


def corroboration_queries(claim: Claim, revisit: bool = False) -> list[str]:
    cfg = queries_config()
    city = get_settings().city
    if revisit:
        t = cfg["revisit"]["terms"][claim.category]
        return [
            cfg["revisit"]["en"].format(locality=claim.locality_en, city=city, term=t["en"]),
            cfg["revisit"]["hi"].format(locality_hi=claim.locality_hi, term_hi=t["hi"]),
        ]
    cat = cfg["categories"][claim.category]
    return [
        cat["corroboration_en"].format(locality=claim.locality_en, city=city),
        cat["corroboration_hi"].format(locality_hi=claim.locality_hi),
    ]


def stance_prompt(claim_json: dict, sources: list[dict]) -> str:
    """The exact user message sent for stance labelling (shared with evals/run.py)."""
    return json.dumps({"CLAIM": claim_json, "SOURCES": sources}, ensure_ascii=False)


def _mentions(result: dict, locality_id: str) -> bool:
    gz = get_gazetteer()
    found = gz.find_all(f"{result.get('title', '')} {result.get('snippet', '')}")
    return any(l.id == locality_id for l in found)


async def gather_evidence(
    ctx: ScanContext,
    claim: Claim,
    attached_urls: set[str],
    page_cache: dict[str, dict],
    known_pages: dict[str, Page],
    stage: str = "corroboration",
) -> list[NewEvidence]:
    queries = corroboration_queries(claim, revisit=(stage == "revisit"))

    async def one(q: str) -> list[dict]:
        try:
            res = await scrapingdog.search(ctx, q, stage=stage)
            await ctx.emit("verification", "search_done", {"incident_id": claim.incident_id, "query": q, "results": len(res)})
            return res
        except BudgetExceeded as exc:
            await ctx.emit("orchestrator", "budget_reached", {"stage": stage, "detail": str(exc)})
            return []
        except (ExternalCallError, ReplayMiss) as exc:
            await ctx.emit("verification", "search_failed", {"query": q, "error": str(exc)[:200]})
            return []

    batches = await asyncio.gather(*(one(q) for q in queries))
    picked: list[dict] = []
    for batch in batches:
        for r in batch:
            if r["url"] in attached_urls or any(p["url"] == r["url"] for p in picked):
                continue
            if _mentions(r, claim.locality_id):
                picked.append(r)
    picked = picked[:MAX_NEW_SOURCES]
    if not picked:
        await ctx.emit("verification", "no_new_sources", {"incident_id": claim.incident_id})
        return []

    pages: list[Page] = []
    for r in picked:
        if r["url"] in known_pages:
            pages.append(known_pages[r["url"]])
            continue
        cls, weight = classify(r["url"])
        pages.append(Page(url=r["url"], domain=r["domain"], title=r.get("title", ""), snippet=r.get("snippet", ""),
                          search_date=r.get("date"), source_class=cls, weight=weight))

    async def safe_fetch(p: Page) -> Page:
        if p.text:
            return p
        try:
            return await fetch_page(ctx, p, stage, page_cache)
        except BudgetExceeded as exc:
            p.fetch_failed, p.error = True, str(exc)
            return p

    pages = list(await asyncio.gather(*(safe_fetch(p) for p in pages)))
    for p in pages:
        known_pages.setdefault(p.url, p)

    out: list[NewEvidence] = [NewEvidence(p, "fetch_failed", None, None, None, "") for p in pages if p.fetch_failed]
    readable = [p for p in pages if not p.fetch_failed and p.text]
    if not readable:
        return out

    sources = [{"id": f"s{i}", "url": p.url, "excerpt": p.text[:1500]} for i, p in enumerate(readable)]
    claim_json = {
        "category": claim.category, "locality": claim.locality_en, "event_start": claim.event_start,
        "description": claim.description,
    }
    user = stance_prompt(claim_json, sources)
    input_hash = sha(json.dumps(claim_json, sort_keys=True, ensure_ascii=False) + "|" +
                     "|".join(sorted(p.url + ":" + sha(p.text) for p in readable)))
    try:
        data = await llm.generate_json(
            ctx, step="stance", system=prompts.STANCE_SYSTEM, prompt=user, input_hash=input_hash,
            prompt_version=prompts.STANCE_VERSION,
            meta={"claim_locality": claim.locality_id, "sources": [{"id": s["id"], "url": s["url"]} for s in sources]},
        )
    except (llm.LLMOutputError, llm.LLMUnavailable, ExternalCallError, ReplayMiss, BudgetExceeded) as exc:
        ctx.bump("llm_skipped")
        await ctx.emit("verification", "stance_skipped", {"incident_id": claim.incident_id, "error": str(exc)[:200]})
        return out

    by_id = {s["id"]: p for s, p in zip(sources, readable)}
    gz = get_gazetteer()
    for j in (data or {}).get("judgments", []):
        page = by_id.get(j.get("id"))
        if page is None:
            continue
        stance = j.get("stance") if j.get("stance") in {"supports", "contradicts", "unrelated"} else "unrelated"
        loc = gz.resolve(j.get("locality")) if j.get("locality") else None
        ev = NewEvidence(page, stance, j.get("status_claim"), loc.id if loc else None,
                         j.get("event_time"), (j.get("quote") or "").strip())
        out.append(ev)
        await ctx.emit("verification", "stance", {
            "incident_id": claim.incident_id, "url": page.url, "domain": page.domain,
            "source_class": page.source_class, "stance": stance, "status_claim": ev.status_claim,
            "quote": ev.quote[:300],
        })
    return out


def evidence_time(ev: NewEvidence):
    return parse_dt(ev.event_time)
