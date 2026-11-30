"""Scrapingdog Google Search + Web Scraping clients.

Endpoint URLs and the recency parameter live in settings because the docs are ambiguous
(/google vs /googleAPI; recency/markdown param names unconfirmed). Verify on key day.
Credits: search 5, scrape 1, dynamic rendering +5.
"""
from __future__ import annotations

import asyncio
import html
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from app.config import get_settings
from app.services.context import ScanContext
from app.services.extract_text import html_published_at, html_to_text, is_pdf, pdf_to_text
from app.services.retry import with_retries
from app.services.transport import ExternalCallError, TransportRequest

SEARCH_CREDITS = 5
SCRAPE_CREDITS = 1
DYNAMIC_EXTRA_CREDITS = 5


def domain_of(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


_GOOGLE_HOST = re.compile(r"(^|\.)google\.(com|co\.[a-z]{2}|com\.[a-z]{2}|[a-z]{2})$")


def is_google_redirect(url: str) -> bool:
    p = urlparse(url)
    return bool(_GOOGLE_HOST.search((p.hostname or "").lower())) and p.path == "/url"


_REFRESH = re.compile(r'content="(\d+);\s*url=([^"]+)"', re.I)
MAX_REDIRECT_WAIT_S = 60.0


async def resolve_redirect(client: httpx.AsyncClient, url: str, wait_s: float = 0) -> str | None:
    """Scrapingdog returns most organic links as Google redirects (google.com/url?...). The real
    article URL is in the q/url parameter or in Google's 302 Location. Google only releases each link
    after the result's retry_after_seconds (before that it serves a "wait N s" refresh page to
    /goto?...), so wait that long first. Costs no credits. None = unresolved (result dropped)."""
    qs = parse_qs(urlparse(url).query)
    for k in ("q", "url"):
        v = (qs.get(k) or [""])[0]
        if v.startswith("http") and not is_google_redirect(v):
            return v
    if wait_s > 0:
        await asyncio.sleep(min(wait_s, MAX_REDIRECT_WAIT_S))
    target = url
    for _ in range(3):
        try:
            resp = await client.get(target, follow_redirects=False, headers={"User-Agent": "Mozilla/5.0"})
        except httpx.HTTPError:
            return None
        loc = resp.headers.get("location", "")
        if resp.is_redirect and loc.startswith("http"):
            return None if is_google_redirect(loc) else loc
        m = _REFRESH.search(resp.text or "")
        if not m:
            return None
        await asyncio.sleep(min(float(m.group(1)), MAX_REDIRECT_WAIT_S))
        nxt = html.unescape(m.group(2))
        target = "https://www.google.com" + nxt if nxt.startswith("/") else nxt
    return None


async def resolve_links(results: list[dict[str, Any]], timeout_s: float = 20) -> list[dict[str, Any]]:
    """Resolve redirect links in parallel, each after its own wait. Drops internal fields."""
    clean = lambda r: {k: v for k, v in r.items() if not k.startswith("_")}  # noqa: E731
    todo = [r for r in results if is_google_redirect(r["url"])]
    if not todo:
        return [clean(r) for r in results]
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        real = await asyncio.gather(*(resolve_redirect(client, r["url"], float(r.get("_wait") or 0)) for r in todo))
    fixed = dict(zip((id(r) for r in todo), real))
    out = []
    for r in results:
        if id(r) in fixed:
            if fixed[id(r)] is None:
                continue
            r = {**r, "url": fixed[id(r)], "domain": domain_of(fixed[id(r)])}
        out.append(clean(r))
    return out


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
            "_wait": item.get("retry_after_seconds") or 0,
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
                    results = normalize_search(resp.json())
                except ValueError as exc:
                    raise ExternalCallError("search: response was not JSON") from exc
            # only the normalized fields are kept (and recorded): the raw payload embeds the API key
            return {"results": await resolve_links(results)}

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
                published = None
                if is_pdf(url, ctype, resp.content[:8]):
                    text = pdf_to_text(resp.content)
                    ctype = "application/pdf"
                else:
                    text = html_to_text(resp.text)
                    published = html_published_at(resp.text)
                if not text:
                    raise ExternalCallError(f"scrape {url}: no text extracted")
                return {"url": url, "text": text, "content_type": ctype, "published_at": published}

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
