"""Scrapingdog Google Search + Web Scraping clients.

Endpoint URLs and the recency parameter live in settings because the docs are ambiguous
(/google vs /googleAPI; recency/markdown param names unconfirmed). Verify on key day.
Credits: search 5, scrape 1, dynamic rendering +5.
"""
from __future__ import annotations

import asyncio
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


GOTO_CONCURRENCY = 3  # account concurrency limit is 5; leave room for the scan's own calls
MAX_GOTO_WAIT_S = 75.0  # rank 10 is released after ~70 s


async def resolve_redirect(client: httpx.AsyncClient, url: str, goto: str | None = None) -> str | None:
    """Scrapingdog returns most organic links as Google redirects (google.com/url?...). The real
    article URL is in the q/url parameter, or Scrapingdog's google_goto endpoint returns it
    ({"url": ...}, 0 credits). Every request goes through Scrapingdog: never fetch google.com
    directly. None = unresolved (the result is dropped: its publisher is unknown)."""
    qs = parse_qs(urlparse(url).query)
    for k in ("q", "url"):
        v = (qs.get(k) or [""])[0]
        if v.startswith("http") and not is_google_redirect(v):
            return v
    if not goto:
        return None
    waited = 0.0
    for _ in range(6):
        wait = 3.0
        try:
            resp = await client.get(goto, follow_redirects=False)
            body = resp.json() if resp.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            body = {}
        real = (body or {}).get("url") or ""
        if real.startswith("http") and not is_google_redirect(real):
            return real
        # Each link is released after a staggered delay; Scrapingdog says how long is left.
        if (body or {}).get("remaining_seconds") is not None:
            wait = float(body["remaining_seconds"]) + 0.5
        if waited + wait > MAX_GOTO_WAIT_S:
            return None
        await asyncio.sleep(wait)
        waited += wait
    return None


async def resolve_links(results: list[dict[str, Any]], timeout_s: float = 30) -> list[dict[str, Any]]:
    """Resolve redirect links in parallel through Scrapingdog. Drops internal fields (the
    google_goto link embeds the API key and must never be stored or recorded)."""
    clean = lambda r: {k: v for k, v in r.items() if not k.startswith("_")}  # noqa: E731
    todo = [r for r in results if is_google_redirect(r["url"])]
    if not todo:
        return [clean(r) for r in results]
    sem = asyncio.Semaphore(GOTO_CONCURRENCY)

    async def one(client: httpx.AsyncClient, r: dict) -> str | None:
        async with sem:
            return await resolve_redirect(client, r["url"], r.get("_goto"))

    async with httpx.AsyncClient(timeout=timeout_s) as client:
        real = await asyncio.gather(*(one(client, r) for r in todo))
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
            "_goto": item.get("google_goto_link"),  # Scrapingdog resolver; embeds the key, stripped later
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
