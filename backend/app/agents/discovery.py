"""Discovery Agent: find candidate civic incidents from live web search. Never claims verification."""
from __future__ import annotations

import asyncio
import json
from typing import Iterable

from app import prompts
from app.agents.common import Candidate, DiscoveryResult, Page
from app.config import get_settings, queries_config, scoring_config, sources_config
from app.scoring.matching import is_syndicated_copy
from app.services import llm, scrapingdog
from app.services.budget import BudgetExceeded
from app.services.clock import parse_dt
from app.services.context import ScanContext
from app.services.gazetteer import get_gazetteer
from app.services.sources import classify, search_hint_domains
from app.services.transport import ExternalCallError, ReplayMiss
from app.services.validate import ExtractedIncident, quote_in_text, relevant_excerpt, validate_items

VALID_CATEGORIES = {"water_disruption", "electricity_outage", "road_closure"}


def build_queries(category: str) -> list[tuple[str, str]]:
    cfg = queries_config()
    city = get_settings().city
    cat = cfg["categories"][category]
    out = [(q.format(city=city, city_hi=cfg["city_hi"]), "en") for q in cat["en"]]
    out += [(q.format(city=city, city_hi=cfg["city_hi"]), "hi") for q in cat["hi"]]
    return out


def scrapeable(r: dict) -> bool:
    """Social and video pages (login walls, JS-only, mostly reposts) cost a credit and an LLM call
    and almost never yield usable text: never scrape them (sources.yaml: no_scrape_domains)."""
    skip = sources_config().get("no_scrape_domains", [])
    d = r.get("domain", "")
    return not any(d == x or d.endswith("." + x) for x in skip)


def rank_results(category: str, results: Iterable[dict]) -> list[dict]:
    """Scrapeable pages only. Prefer pages that mention the city, then the category, then credible
    and hinted domains (a Jaisalmer or Bihar story must not take a Jaipur slot)."""
    keywords = [k.lower() for k in queries_config()["categories"][category]["keywords"]]
    hints = set(search_hint_domains())
    s = get_settings()
    city = [s.city.lower(), queries_config().get("city_hi", "").lower()]

    def score(r: dict) -> tuple:
        blob = f"{r.get('title', '')} {r.get('snippet', '')} {r.get('url', '')}".lower()
        hits = sum(1 for k in keywords if k in blob)
        in_city = any(c and c in blob for c in city)
        _, weight = classify(r["url"])
        return (-in_city, -(hits > 0), -(r["domain"] in hints), -weight, -hits, r["url"])

    return sorted((r for r in results if scrapeable(r)), key=score)


async def fetch_page(ctx: ScanContext, page: Page, stage: str, page_cache: dict[str, dict]) -> Page:
    cached = page_cache.get(page.url)
    if cached:
        page.text, page.content_type = cached["text"], cached.get("content_type", "")
        page.published_at = cached.get("published_at")
        return page
    try:
        data = await scrapingdog.scrape(ctx, page.url, stage)
        page.text = data.get("text", "")
        page.content_type = data.get("content_type", "")
        page.published_at = data.get("published_at")
        page_cache[page.url] = {"text": page.text, "content_type": page.content_type,
                                "published_at": page.published_at, "new": True}
        await ctx.emit("discovery", "page_fetched", {"url": page.url, "domain": page.domain,
                                                   "chars": len(page.text), "content_type": page.content_type})
    except (ExternalCallError, ReplayMiss) as exc:
        page.fetch_failed, page.error = True, str(exc)
        ctx.bump("fetch_failed")
        await ctx.emit("discovery", "fetch_failed", {"url": page.url, "error": str(exc)[:200]})
    return page


def excerpt_terms() -> list[str]:
    terms: list[str] = []
    for cat in queries_config()["categories"].values():
        terms += [k for k in cat["keywords"]]
    for loc in get_gazetteer().all():
        terms += [loc.name_en, loc.name_hi]
    return terms


def extract_prompt(url: str, title: str, text: str, page_date: str | None) -> str:
    """The exact user message sent for extraction (shared with evals/run.py).

    No scan date on purpose: relative dates may only be resolved against the page's own date,
    so an undated archived notice cannot acquire a new date on every scan."""
    return json.dumps({"PAGE_DATE": page_date, "url": url, "title": title,
                       "INPUT": relevant_excerpt(text, excerpt_terms())}, ensure_ascii=False)


async def extract(ctx: ScanContext, page: Page) -> list[dict]:
    user = extract_prompt(page.url, page.title, page.text, page.page_date)
    try:
        data = await llm.generate_json(
            ctx, step="extract", system=prompts.EXTRACT_SYSTEM, prompt=user,
            prompt_version=prompts.EXTRACT_VERSION, meta={"url": page.url},
        )
    except (llm.LLMOutputError, llm.LLMUnavailable, ExternalCallError, ReplayMiss) as exc:
        ctx.bump("llm_skipped")
        await ctx.emit("discovery", "extract_skipped", {"url": page.url, "error": str(exc)[:200]})
        return []
    items = (data or {}).get("incidents", []) if isinstance(data, dict) else []
    good, errors = validate_items(ExtractedIncident, items)
    if errors:
        ctx.bump("llm_invalid_items", len(errors))
        await ctx.emit("discovery", "invalid_items_dropped", {"url": page.url, "errors": errors[:5]})
    out = []
    for inc in good:
        item = inc.model_dump()
        item["quote_verified"] = quote_in_text(item["quote"], page.text) if item["quote"] else False
        if item["quote"] and not item["quote_verified"]:
            await ctx.emit("discovery", "quote_not_found", {"url": page.url, "quote": item["quote"][:200]})
            item["quote"] = ""
        out.append(item)
    return out


def to_candidate(item: dict, page: Page) -> Candidate:
    gz = get_gazetteer()
    resolved, unresolved = [], []
    for name in item.get("localities") or []:
        loc = gz.resolve(name)
        if loc is None:
            # names like "Malviya Nagar Sector 5" still resolve via free-text search
            found = gz.find_all(name)
            loc = found[0] if found else None
        if loc and loc not in resolved:
            resolved.append(loc)
        elif loc is None:
            unresolved.append(str(name))
    kind = "planned" if item.get("is_planned") else "reported"
    published = parse_dt(page.published_at) or parse_dt(item.get("published_at")) or parse_dt(page.search_date)
    return Candidate(
        category=item["category"], kind=kind, page=page, localities=resolved, unresolved_names=unresolved,
        event_start=parse_dt(item.get("event_start")), event_end=parse_dt(item.get("event_end")),
        published_at=published, status_claim=item.get("status_claim") or "unknown",
        description=(item.get("description") or "").strip(), impact=item.get("impact") or {},
        quote=(item.get("quote") or "").strip(), language=item.get("language"),
        claim_source=item.get("claim_source"), time_text=item.get("time_text"),
        quote_verified=bool(item.get("quote_verified", True)),
        expected_end=parse_dt(item.get("expected_end")), status_at=parse_dt(item.get("status_at")),
    )


def mark_syndication(pages: list[Page]) -> None:
    """Later copy of an earlier article -> syndicated_of. Order by search date then url (deterministic)."""
    ordered = sorted([p for p in pages if p.text], key=lambda p: (str(p.page_date or ""), p.url))
    for i, p in enumerate(ordered):
        for q in ordered[:i]:
            if q.domain != p.domain and is_syndicated_copy(q.text, p.text):
                p.syndicated_of = q.url
                break


async def run(ctx: ScanContext, categories: list[str], page_cache: dict[str, dict]) -> DiscoveryResult:
    result = DiscoveryResult()
    cap = scoring_config()["budget"]["scrape_top_k"] + 3  # pages scraped per category after URL dedup
    for category in categories:
        queries = build_queries(category)
        result.queries += [q for q, _ in queries]
        await ctx.emit("discovery", "queries", {"category": category, "queries": [q for q, _ in queries]})

        async def one(q: str, lang: str) -> list[dict]:
            try:
                res = await scrapingdog.search(ctx, q, stage="discovery")
                await ctx.emit("discovery", "search_done", {"query": q, "language": lang, "results": len(res)})
                return res
            except BudgetExceeded as exc:
                result.errors.append(str(exc))
                await ctx.emit("orchestrator", "budget_reached", {"stage": "discovery", "detail": str(exc)})
                return []
            except (ExternalCallError, ReplayMiss) as exc:
                result.errors.append(str(exc))
                await ctx.emit("discovery", "search_failed", {"query": q, "error": str(exc)[:200]})
                return []

        batches = await asyncio.gather(*(one(q, lang) for q, lang in queries))
        seen: dict[str, dict] = {}
        for batch in batches:
            for r in batch:
                seen.setdefault(r["url"], r)
        ranked = rank_results(category, seen.values())
        chosen = [r for r in ranked if r["url"] not in result.pages][:cap]
        pages = []
        for r in chosen:
            cls, weight = classify(r["url"])
            pages.append(Page(url=r["url"], domain=r["domain"], title=r.get("title", ""),
                              snippet=r.get("snippet", ""), search_date=r.get("date"),
                              source_class=cls, weight=weight))

        async def safe_fetch(p: Page) -> Page:
            try:
                return await fetch_page(ctx, p, "discovery", page_cache)
            except BudgetExceeded as exc:
                p.fetch_failed, p.error = True, str(exc)
                return p

        fetched = await asyncio.gather(*(safe_fetch(p) for p in pages))
        for p in fetched:
            result.pages[p.url] = p

    good = [p for p in result.pages.values() if not p.fetch_failed and p.text]
    mark_syndication(good)
    extracted = await asyncio.gather(*(extract(ctx, p) for p in good))
    for page, items in zip(good, extracted):
        for item in items:
            if item["category"] not in categories:
                continue
            cand = to_candidate(item, page)
            result.candidates.append(cand)
            await ctx.emit("discovery", "candidate", {
                "url": page.url, "category": cand.category, "kind": cand.kind,
                "localities": [l.name_en for l in cand.localities], "unresolved": cand.unresolved_names,
                "event_start": cand.event_start.isoformat() if cand.event_start else None,
                "status_claim": cand.status_claim, "syndicated_of": page.syndicated_of,
            })
    result.candidates.sort(key=lambda c: (c.published_at.isoformat() if c.published_at else "", c.page.url))
    return result
