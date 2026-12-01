"""FastAPI app. Run:  uvicorn app.main:app --reload --port 8000  (single worker; review R4)."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.collector import check_ready, cycle
from app.config import APP_DIR, BACKEND_DIR, get_settings
from app.services.city import all_cities
from app.services.scrapingdog import all_keys

log = logging.getLogger("civicpulse")
# httpx logs request URLs at INFO and Scrapingdog URLs carry the API key: keep them out of server logs.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


async def _scheduler() -> None:
    """Optional interval live scans (off by default; review R11)."""
    s = get_settings()
    stop = asyncio.Event()
    while True:
        await asyncio.sleep(max(30, s.scheduler_interval_minutes) * 60)
        try:
            await cycle(list(all_cities()), None, min(4, len(all_keys())), stop)
        except Exception as exc:  # noqa: BLE001
            log.warning("scheduled scan failed to start: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = None
    s = get_settings()
    if s.scheduler_enabled and not check_ready():
        task = asyncio.create_task(_scheduler())
    yield
    if task:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    title="CivicPulse AI API",
    version="1.0.0",
    description="Evidence-backed civic incident intelligence for Jaipur. Every response is built from stored evidence.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list or ["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Admin-Token"],
)
class CityMiddleware:
    """Runs each /api request inside the city named by ?city= (default Jaipur). Unknown city -> 404."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api"):
            return await self.inner(scope, receive, send)
        from urllib.parse import parse_qs

        from fastapi.responses import JSONResponse

        from app.services.city import use_city
        slug = (parse_qs((scope.get("query_string") or b"").decode()).get("city") or [None])[0]
        try:
            ctx = use_city(slug or None)
            ctx.__enter__()
        except KeyError:
            return await JSONResponse({"detail": f"unknown city '{slug}'"}, status_code=404)(scope, receive, send)
        try:
            await self.inner(scope, receive, send)
        finally:
            ctx.__exit__(None, None, None)


app.add_middleware(CityMiddleware)
app.include_router(router)
app.mount("/bulletin", StaticFiles(directory=BACKEND_DIR.parent / "frontend", html=True), name="bulletin")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/bulletin/")


@app.get("/debug", include_in_schema=False)
def debug_page():
    return FileResponse(APP_DIR / "static" / "debug.html")
