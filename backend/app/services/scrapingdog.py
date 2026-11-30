"""Scrapingdog Google Search + Web Scraping clients.

Endpoint URLs and the recency parameter live in settings because the docs are ambiguous
(/google vs /googleAPI; recency/markdown param names unconfirmed). Verify on key day.
Credits: search 5, scrape 1, dynamic rendering +5.
"""
from __future__ import annotations

import asyncio
import contextlib
from contextvars import ContextVar
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from app.config import get_settings
from app.services.context import ScanContext
from app.services.extract_text import html_published_at, html_to_text, is_pdf, pdf_to_text
from app.services.retry import with_retries
from app.services.transport import ExternalCallError, TransportRequest

_key: ContextVar[str] = ContextVar("scrapingdog_key", default="")


def all_keys() -> list[str]:
    """Every configured Scrapingdog key (SCRAPINGDOG_API_KEY, _2, _3, _4), in order, no blanks/duplicates."""
    s = get_settings()
    keys = [s.scrapingdog_api_key, s.scrapingdog_api_key_2, s.scrapingdog_api_key_3, s.scrapingdog_api_key_4]
    return list(dict.fromkeys(k for k in keys if k))


def api_key() -> str:
    """The key for this task (set with use_key by the collector), else the main key."""
    return _key.get() or get_settings().scrapingdog_api_key


@contextlib.contextmanager
def use_key(key: str):
    token = _key.set(key)
    try:
        yield
    finally:
        _key.reset(token)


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
        if not api_key():
            raise ExternalCallError("SCRAPINGDOG_API_KEY is not set", retryable=False)
        params = {
            "api_key": api_key(),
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
        if not api_key():
            raise ExternalCallError("SCRAPINGDOG_API_KEY is not set", retryable=False)
        params = {"api_key": api_key(), "url": url, "dynamic": "true" if dynamic else "false"}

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


# ---------------------------------------------------------------- more Scrapingdog APIs
# Every fetch in CivicPulse goes through Scrapingdog. Besides Google Search and the Web Scraping API:
#   Google News v2  -> discovery with real publish dates and direct article links (no redirect wait)
#   Google Maps     -> place areas the locality list does not know (cached; one lookup per name)
#   X Post          -> read official / outlet posts found by search (x.com pages cannot be scraped)
API_BASE = "https://api.scrapingdog.com"
NEWS_CREDITS = 5
MAPS_CREDITS = 5
X_POST_CREDITS = 5


async def _api(ctx: ScanContext, *, service: str, path: str, params: dict[str, Any], key_parts: dict[str, Any],
               stage: str, credits: int, label: str, parse) -> Any:
    """One Scrapingdog JSON API call: budget, retries, record/replay, refund on failure. `parse`
    keeps only the fields CivicPulse uses (raw payloads can embed the API key, never store them)."""
    settings = get_settings()
    ctx.budget.reserve_credits(stage, credits)

    async def live() -> dict:
        if not api_key():
            raise ExternalCallError("SCRAPINGDOG_API_KEY is not set", retryable=False)

        async def once() -> dict:
            async with httpx.AsyncClient(timeout=settings.http_timeout_s) as client:
                resp = await client.get(f"{API_BASE}/{path}", params={"api_key": api_key(), **params})
                resp.raise_for_status()
                try:
                    return {"data": parse(resp.json())}
                except ValueError as exc:
                    raise ExternalCallError(f"{label}: response was not JSON") from exc

        return await with_retries(once, label)

    req = TransportRequest(service=service, op=path, key_parts=key_parts, live_fn=live,
                           meta={"stage": stage, **key_parts})
    try:
        async with ctx.scrape_sem:
            out = await ctx.transport.call(req)
    except ExternalCallError:
        ctx.budget.refund_credits(stage, credits)
        raise
    return out.get("data")


def normalize_news(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for item in payload.get("news_results") or []:
        url = item.get("link") or ""
        if not url.startswith("http"):
            continue
        src = item.get("source")
        out.append({"title": (item.get("title") or "").strip(), "url": url,
                    "snippet": (item.get("snippet") or "").strip(),
                    "date": item.get("iso_date") or item.get("date"),  # real ISO timestamp in v2
                    "domain": domain_of(url), "outlet": src.get("name") if isinstance(src, dict) else src})
    return out


async def news(ctx: ScanContext, query: str, stage: str, language: str = "en") -> list[dict[str, Any]]:
    """Google News v2: recent articles with real publish dates and direct links."""
    ctx.bump("news_searches")
    return await _api(ctx, service="scrapingdog.news", path="google_news/v2",
                      params={"query": query, "country": "in", "language": language},
                      key_parts={"query": query, "language": language}, stage=stage, credits=NEWS_CREDITS,
                      label=f"news '{query}'", parse=normalize_news) or []


def normalize_maps(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for item in payload.get("search_results") or []:
        gps = item.get("gps_coordinates") or {}
        if gps.get("latitude") is None or gps.get("longitude") is None:
            continue
        out.append({"title": item.get("title") or "", "address": item.get("address") or "",
                    "lat": float(gps["latitude"]), "lng": float(gps["longitude"]), "place_id": item.get("place_id"),
                    "type": item.get("type") or ""})
    return out


async def maps_search(ctx: ScanContext, query: str, stage: str) -> list[dict[str, Any]]:
    """Google Maps search: candidate places for a name (used to place unknown localities)."""
    ctx.bump("maps_lookups")
    return await _api(ctx, service="scrapingdog.maps", path="google_maps",
                      params={"query": query, "domain": "google.co.in", "country": "in"},
                      key_parts={"query": query}, stage=stage, credits=MAPS_CREDITS,
                      label=f"maps '{query}'", parse=normalize_maps) or []


def parse_x_post(payload: dict[str, Any]) -> dict[str, Any]:
    return {"text": (payload.get("tweet") or "").strip(), "created_at": payload.get("created_at"),
            "author": payload.get("profile_handle") or payload.get("profile_name"),
            "url": payload.get("post_url")}


async def x_post(ctx: ScanContext, tweet_id: str, stage: str) -> dict[str, Any]:
    """X Post API: full text and timestamp of one post."""
    ctx.bump("x_posts")
    return await _api(ctx, service="scrapingdog.x", path="x/post", params={"tweetId": tweet_id},
                      key_parts={"tweet_id": tweet_id}, stage=stage, credits=X_POST_CREDITS,
                      label=f"x post {tweet_id}", parse=parse_x_post) or {}
