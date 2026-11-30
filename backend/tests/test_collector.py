"""The live collector: one instance per machine, refuses to run without keys or too fast."""
import os

from app import collector


def test_only_one_collector_holds_the_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(collector, "LOCK", tmp_path / "collector.lock")
    assert collector.acquire_lock()
    assert not collector.acquire_lock()  # this process is alive -> a second collector is refused
    collector.release_lock()
    assert not collector.LOCK.exists()
    assert collector.acquire_lock()
    collector.release_lock()


def test_lock_left_by_a_crashed_collector_is_taken_over(tmp_path, monkeypatch):
    monkeypatch.setattr(collector, "LOCK", tmp_path / "collector.lock")
    collector.LOCK.write_text("999999")  # no such process
    assert collector.acquire_lock()
    assert collector.LOCK.read_text() == str(os.getpid())
    collector.release_lock()


def test_refuses_to_start_without_keys(monkeypatch, tmp_path):
    monkeypatch.setattr(collector, "LOCK", tmp_path / "collector.lock")
    s = collector.get_settings()
    monkeypatch.setattr(s, "scrapingdog_api_key", "")
    monkeypatch.setattr(s, "gemini_api_key", "")
    assert collector.main(["--once"]) == 2
    assert not collector.LOCK.exists()


def test_refuses_an_interval_that_would_burn_the_daily_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(collector, "LOCK", tmp_path / "collector.lock")
    s = collector.get_settings()
    monkeypatch.setattr(s, "scrapingdog_api_key", "k")
    monkeypatch.setattr(s, "gemini_api_key", "k")
    assert collector.main(["--interval", "10"]) == 2
    assert collector.main(["--once", "--categories", "volcano"]) == 2


def test_running_scan_in_another_process_blocks_a_new_live_scan(monkeypatch):
    import asyncio

    import pytest

    from app.agents import orchestrator
    monkeypatch.setattr(orchestrator, "running_scan_elsewhere", lambda db, city=None: 41)
    with pytest.raises(orchestrator.ScanBusy) as busy:
        asyncio.run(orchestrator.start_scan("live", background=False))
    assert busy.value.scan_id == 41 and not orchestrator._lock.locked()


def test_request_urls_with_the_api_key_are_never_logged(caplog):
    import logging

    collector.quiet_http_logs()
    with caplog.at_level(logging.INFO):
        logging.getLogger("httpx").info("HTTP Request: GET https://api.scrapingdog.com/google?api_key=SECRET")
    assert "SECRET" not in caplog.text
