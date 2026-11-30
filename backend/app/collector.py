"""Continuous live collector: runs a real CivicPulse scan (Scrapingdog search + scrape, Gemini
extraction, verification) every N minutes and stores the results in the live database that the
API serves.

    python -m app.collector                  # every SCHEDULER_INTERVAL_MINUTES (default 180)
    python -m app.collector --interval 120   # every 2 hours
    python -m app.collector --once           # one scan, then exit (for Task Scheduler / cron)
    python -m app.collector --categories electricity_outage,water_disruption

Run exactly ONE collector. It takes a lock file (backend/collector.lock) so a second copy exits
instead of writing the database at the same time, and every scan also checks the database for a
live scan already running (e.g. one started from the API with the admin token).

Budget: each scan is capped (budget.per_scan_credits in scoring.yaml, ~250 credits) and the day is
capped (budget.daily_credit_cap, 1500). When the daily cap is reached, scans stop spending and the
collector simply waits for the next day.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import time
from datetime import datetime

from app.agents import orchestrator
from app.agents.common import CATEGORIES
from app.config import BACKEND_DIR, get_settings

log = logging.getLogger("civicpulse.collector")
LOCK = BACKEND_DIR / "collector.lock"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(handle)
            return code.value == 259  # STILL_ACTIVE
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock() -> bool:
    """One collector per machine. A lock left by a crashed collector (dead pid) is taken over."""
    for _ in range(2):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                pid = int(LOCK.read_text().strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if _pid_alive(pid):
                return False
            LOCK.unlink(missing_ok=True)
    return False


def release_lock() -> None:
    try:
        if LOCK.read_text().strip() == str(os.getpid()):
            LOCK.unlink()
    except OSError:
        pass


def quiet_http_logs() -> None:
    """httpx logs every request URL at INFO, and Scrapingdog URLs carry the API key as a query
    parameter: never let them reach the console or a log file."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("trafilatura").setLevel(logging.ERROR)  # "discarding data" on pages with no article text


def check_ready() -> list[str]:
    s = get_settings()
    problems = []
    if not s.scrapingdog_api_key:
        problems.append("SCRAPINGDOG_API_KEY is not set in backend/.env")
    if not s.gemini_api_key:
        problems.append("GEMINI_API_KEY is not set in backend/.env")
    return problems


async def scan_once(categories: list[str] | None) -> None:
    t = time.time()
    try:
        scan_id, _ = await orchestrator.start_scan("live", categories, background=False)
    except orchestrator.ScanBusy as busy:
        log.info("skipped: live scan %s is already running", busy.scan_id)
        return
    except Exception as exc:  # noqa: BLE001 - one bad run must not stop the collector
        log.exception("scan failed to start: %s", exc)
        return
    row = orchestrator.scan_summary(scan_id)
    log.info("scan %s %s in %.0fs: credits=%s llm_calls=%s incidents_touched=%s", scan_id, row.get("status"),
             time.time() - t, row.get("credits_used"), row.get("llm_calls"), row.get("touched"))


async def run(interval_min: float, once: bool, categories: list[str] | None) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows: Ctrl+C raises KeyboardInterrupt instead
            pass
    while not stop.is_set():
        log.info("starting live scan (%s)", datetime.now().strftime("%Y-%m-%d %H:%M"))
        await scan_once(categories)
        if once:
            return
        log.info("next scan in %.0f min (Ctrl+C to stop)", interval_min)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_min * 60)
        except asyncio.TimeoutError:
            pass


def main(argv: list[str] | None = None) -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description="Run live CivicPulse scans on an interval.")
    ap.add_argument("--interval", type=float, default=s.scheduler_interval_minutes, help="minutes between scans")
    ap.add_argument("--once", action="store_true", help="run one scan and exit")
    ap.add_argument("--categories", help="comma-separated subset of: " + ",".join(CATEGORIES))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    quiet_http_logs()

    problems = check_ready()
    if problems:
        for p in problems:
            log.error(p)
        return 2
    cats = [c.strip() for c in args.categories.split(",")] if args.categories else None
    if cats and any(c not in CATEGORIES for c in cats):
        log.error("unknown category in %s (valid: %s)", cats, ", ".join(CATEGORIES))
        return 2
    if args.interval < 30 and not args.once:
        log.error("--interval below 30 minutes would burn the daily credit cap in a few hours")
        return 2
    if not acquire_lock():
        log.error("another collector is already running (lock: %s)", LOCK)
        return 1
    try:
        asyncio.run(run(args.interval, args.once, cats))
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        release_lock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
