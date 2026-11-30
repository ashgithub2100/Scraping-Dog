"""Verification Agent: gather independent evidence and label each source's stance.

The LLM labels stance (one batched call per claim, review O7). Scores are computed by
app.scoring.verification in code.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

from app import prompts
from app.agents.common import Page
from app.agents.discovery import fetch_page, scrapeable
from app.config import get_settings, queries_config
from app.services import llm, scrapingdog
from app.services.city import current
from app.services.budget import BudgetExceeded
from app.services.clock import parse_dt
from app.services.context import ScanContext
from app.services.gazetteer import get_gazetteer
from app.services.sources import classify
from app.services.transport import ExternalCallError, ReplayMiss
from app.services.validate import StanceJudgment, quote_in_text, relevant_excerpt, validate_items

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
    area_ids: list[str] = field(default_factory=list)
    claim_source: str | None = None
    quote_verified: bool = True


@dataclass
class CheckResult:
    """What one verification/recheck pass managed to do (freshness: attempt vs success)."""
    evidence: list[NewEvidence] = field(default_factory=list)
    searches_ok: int = 0
    searches_failed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def succeeded(self) -> bool:
        return self.searches_ok > 0


def corroboration_queries(claim: Claim, revisit: bool = False) -> list[str]:
    cfg = queries_config()
    city = current().name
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
) -> CheckResult:
    queries = corroboration_queries(claim, revisit=(stage == "revisit"))
    result = CheckResult()

    async def one(q: str) -> list[dict]:
        try:
            res = await scrapingdog.search(ctx, q, stage=stage)
            result.searches_ok += 1
            await ctx.emit("verification", "search_done", {"incident_id": claim.incident_id, "query": q, "results": len(res)})
            return res
        except BudgetExceeded as exc:
            result.searches_failed += 1
            result.errors.append(str(exc))
            await ctx.emit("orchestrator", "budget_reached", {"stage": stage, "detail": str(exc)})
            return []
        except (ExternalCallError, ReplayMiss) as exc:
            result.searches_failed += 1
            result.errors.append(str(exc)[:200])
            await ctx.emit("verification", "search_failed", {"query": q, "error": str(exc)[:200]})
            return []

    batches = await asyncio.gather(*(one(q) for q in queries))
    picked: list[dict] = []
    for batch in batches:
        for r in batch:
            if r["url"] in attached_urls or any(p["url"] == r["url"] for p in picked):
                continue
            if _mentions(r, claim.locality_id) and scrapeable(r):
                picked.append(r)
    picked = picked[:MAX_NEW_SOURCES]
    if not picked:
        await ctx.emit("verification", "no_new_sources", {"incident_id": claim.incident_id})
        return result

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

    result.evidence = [NewEvidence(p, "fetch_failed", None, None, None, "") for p in pages if p.fetch_failed]
    readable = [p for p in pages if not p.fetch_failed and p.text]
    if not readable:
        return result

    terms = [claim.locality_en, claim.locality_hi] + queries_config()["categories"][claim.category]["keywords"]
    sources = [{"id": f"s{i}", "url": p.url, "excerpt": relevant_excerpt(p.text, terms, limit=1500, window=500)}
               for i, p in enumerate(readable)]
    claim_json = {
        "category": claim.category, "locality": claim.locality_en, "event_start": claim.event_start,
        "description": claim.description,
    }
    user = stance_prompt(claim_json, sources)
    try:
        data = await llm.generate_json(
            ctx, step="stance", system=prompts.STANCE_SYSTEM, prompt=user,
            prompt_version=prompts.STANCE_VERSION,
            meta={"claim_locality": claim.locality_id, "sources": [{"id": s["id"], "url": s["url"]} for s in sources]},
        )
    except (llm.LLMOutputError, llm.LLMUnavailable, ExternalCallError, ReplayMiss, BudgetExceeded) as exc:
        ctx.bump("llm_skipped")
        await ctx.emit("verification", "stance_skipped", {"incident_id": claim.incident_id, "error": str(exc)[:200]})
        return result

    by_id = {s["id"]: p for s, p in zip(sources, readable)}
    gz = get_gazetteer()
    judgments, errors = validate_items(StanceJudgment, (data or {}).get("judgments", []) if isinstance(data, dict) else [])
    if errors:
        ctx.bump("llm_invalid_items", len(errors))
        await ctx.emit("verification", "invalid_items_dropped", {"incident_id": claim.incident_id, "errors": errors[:5]})
    seen: set[str] = set()
    for j in judgments:
        page = by_id.get(j.id)
        if page is None or j.id in seen:  # unknown or duplicate ids are discarded
            continue
        seen.add(j.id)
        areas: list[str] = []
        for name in j.localities:
            loc = gz.resolve(name) or next(iter(gz.find_all(name)), None)
            if loc and loc.id not in areas:
                areas.append(loc.id)
        quote = j.quote.strip()
        verified = quote_in_text(quote, page.text) if quote else False
        if quote and not verified:
            await ctx.emit("verification", "quote_not_found", {"incident_id": claim.incident_id, "url": page.url,
                                                               "quote": quote[:200]})
            quote = ""
        ev = NewEvidence(page, j.stance, j.status_claim, areas[0] if areas else None, j.event_time, quote,
                         area_ids=areas, claim_source=j.claim_source, quote_verified=verified)
        result.evidence.append(ev)
        await ctx.emit("verification", "stance", {
            "incident_id": claim.incident_id, "url": page.url, "domain": page.domain,
            "source_class": page.source_class, "stance": j.stance, "status_claim": j.status_claim,
            "areas": areas, "quote": quote[:300],
        })
    return result


def evidence_time(ev: NewEvidence):
    return parse_dt(ev.event_time)
