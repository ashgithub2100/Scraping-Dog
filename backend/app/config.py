"""Runtime settings, read from environment / .env. Keys stay server-side."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
CONFIG_DIR = APP_DIR / "config"
DATA_DIR = APP_DIR / "data"
FIXTURES_DIR = BACKEND_DIR / "fixtures"
CASSETTE_DIR = FIXTURES_DIR / "cassettes"
SCENARIO_DIR = FIXTURES_DIR / "scenarios"

Mode = Literal["live", "demo", "record"]


class Settings(BaseSettings):
    # .env.shared (committed: team Scrapingdog keys) is read first; the untracked .env overrides it.
    model_config = SettingsConfigDict(env_file=(BACKEND_DIR / ".env.shared", BACKEND_DIR / ".env"),
                                      env_file_encoding="utf-8", extra="ignore")

    civicpulse_mode: Mode = "live"  # the API is live-only; demo/record are test + tooling paths
    city: str = "Jaipur"

    scrapingdog_api_key: str = ""
    # extra keys (each its own credits and concurrency): parallel city scans each use one key
    scrapingdog_api_key_2: str = ""
    scrapingdog_api_key_3: str = ""
    scrapingdog_api_key_4: str = ""
    scrapingdog_search_url: str = "https://api.scrapingdog.com/google"
    scrapingdog_scrape_url: str = "https://api.scrapingdog.com/scrape"
    # More Scrapingdog APIs (each 5 credits per call): Google News v2 for discovery, X Post to read
    # posts found by search, Google Maps to place areas the locality list does not know.
    scrapingdog_news_enabled: bool = True
    scrapingdog_x_enabled: bool = True
    maps_lookups_per_scan: int = 6
    # Recency filter param name/value; unconfirmed in Scrapingdog docs, so configurable (empty = off).
    scrapingdog_recency_param: str = ""
    scrapingdog_recency_value: str = ""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    # Tried in order when the primary is overloaded (503), retired (404) or rate-limited (429).
    gemini_fallback_models: str = "gemini-3.5-flash-lite,gemini-3.1-flash-lite"

    admin_token: str = ""
    cors_origins: str = "*"

    live_db_path: str = str(BACKEND_DIR / "civicpulse.db")
    demo_db_path: str = str(BACKEND_DIR / "civicpulse_demo.db")

    demo_scenario: str = "jaipur-synthetic"  # recorded scenario replayed by tests and app.demo.build
    demo_step_delay_ms: int = 250

    scheduler_enabled: bool = False
    scheduler_interval_minutes: int = 240  # collector pace: 6 scans/day; the 1600-credit daily cap is the hard stop

    http_timeout_s: float = 60.0
    scrapingdog_concurrency: int = 4
    llm_concurrency: int = 3
    scan_deadline_s: float = 900.0  # live: each search waits up to ~75 s for Scrapingdog to release its links

    ask_rate_limit_per_minute: int = 20
    ask_news_per_day: int = 40  # Ask's Google News lookups (5 credits each), on top of the scans' budget
    daily_credit_cap: int = 0  # Scrapingdog credits per day across ALL cities; 0 = budget.daily_credit_cap in scoring.yaml

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def load_yaml(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def scoring_config() -> dict:
    return load_yaml("scoring.yaml")


def sources_config() -> dict:
    return load_yaml("sources.yaml")


def queries_config() -> dict:
    return load_yaml("queries.yaml")
