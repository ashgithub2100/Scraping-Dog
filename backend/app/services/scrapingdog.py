"""Scrapingdog Google Search + Web Scraping clients.

Endpoint URLs and the recency parameter live in settings because the docs are ambiguous
(/google vs /googleAPI; recency/markdown param names unconfirmed). Verify on key day.
Credits: search 5, scrape 1, dynamic rendering +5.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import get_settings
from app.services.context import ScanContext
from app.services.extract_text import html_to_text, is_pdf, pdf_to_text
from app.services.retry import with_retries
from app.services.transport import ExternalCallError, TransportRequest

SEARCH_CREDITS = 5
SCRAPE_CREDITS = 1
DYNAMIC_EXTRA_CREDITS = 5


def domain_of(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def normalize_search(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Accept the shapes Scrapingdog has been seen to return; keep only what we use."""
    items = (
        payload.get("organic_results")
        or payload.get("organic_data")
        or payload.get("organic")
        or payload.get("results")
        or []
    )
    out: list[dict[str, Any]] = []
    for item in items:
        url = item.get("link") or item.get("url") or ""
        if not url.startswith("http"):
            continue
        out.append({
            "title": (item.get("title") or "").strip(),
            "url": url,
            "snippet": (item.get("snippet") or item.get("description") or "").strip(),
            "date": item.get("date") or item.get("published_date"),
            "domain": domain_of(url),
        })
    return out


async def search(ctx: ScanContext, query: str, stage: str, page: int = 0) -> list[dict[str, Any]]:
    settings = get_settings()
    ctx.budget.reserve_credits(stage, SEARCH_CREDITS)
    ctx.bump("searches")

    async def live() -> dict:
        if not settings.scrapingdog_api_key:
            raise ExternalCallError("SCRAPINGDOG_API_KEY is not set", retryable=False)
        params = {
            "api_key": settings.scrapingdog_api_key,
            "query": query,
            "results": 10,
            "country": "in",
            "page": page,
        }
        if settings.scrapingdog_recency_param and settings.scrapingdog_recency_value:
            params[settings.scrapingdog_recency_param] = settings.scrapingdog_recency_value

        async def once() -> dict:
            async with httpx.AsyncClient(timeout=settings.http_timeout_s) as client:
                resp = await client.get(settings.scrapingdog_search_url, params=params)
                resp.raise_for_status()
                try:
                    return {"results": normalize_search(resp.json())}
                except ValueError as exc:
                    raise ExternalCallError("search: response was not JSON") from exc

        return await with_retries(once, f"search '{query}'")

    req = TransportRequest(
        service="scrapingdog.search", op="google",
        key_parts={"query": query, "page": page, "country": "in"},
        live_fn=live, meta={"query": query, "stage": stage},
    )
    try:
        async with ctx.scrape_sem:
            data = await ctx.transport.call(req)
    except ExternalCallError:
        ctx.budget.refund_credits(stage, SEARCH_CREDITS)
        raise
    return data.get("results", [])


async def scrape(ctx: ScanContext, url: str, stage: str, dynamic: bool = False) -> dict[str, Any]:
    """Returns {"url", "text", "content_type"}; raises ExternalCallError after retries."""
    settings = get_settings()
    ctx.budget.reserve_credits(stage, SCRAPE_CREDITS + (DYNAMIC_EXTRA_CREDITS if dynamic else 0))
    ctx.bump("scrapes")

    async def live() -> dict:
        if not settings.scrapingdog_api_key:
            raise ExternalCallError("SCRAPINGDOG_API_KEY is not set", retryable=False)
        params = {"api_key": settings.scrapingdog_api_key, "url": url, "dynamic": "true" if dynamic else "false"}

        async def once() -> dict:
            async with httpx.AsyncClient(timeout=settings.http_timeout_s) as client:
                resp = await client.get(settings.scrapingdog_scrape_url, params=params)
                resp.raise_for_status()
                ctype = resp.headers.get("content-type", "")
                if is_pdf(url, ctype, resp.content[:8]):
                    text = pdf_to_text(resp.content)
                    ctype = "application/pdf"
                else:
                    text = html_to_text(resp.text)
                if not text:
                    raise ExternalCallError(f"scrape {url}: no text extracted")
                return {"url": url, "text": text, "content_type": ctype}

        return await with_retries(once, f"scrape {url}")

    req = TransportRequest(
        service="scrapingdog.scrape", op="scrape",
        key_parts={"url": url, "dynamic": dynamic},
        live_fn=live, meta={"url": url, "stage": stage},
    )
    try:
        async with ctx.scrape_sem:
            return await ctx.transport.call(req)
    except ExternalCallError:
        ctx.budget.refund_credits(stage, SCRAPE_CREDITS + (DYNAMIC_EXTRA_CREDITS if dynamic else 0))
        raise
