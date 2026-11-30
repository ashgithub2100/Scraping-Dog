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
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    civicpulse_mode: Mode = "demo"
    city: str = "Jaipur"

    scrapingdog_api_key: str = ""
    scrapingdog_search_url: str = "https://api.scrapingdog.com/google"
    scrapingdog_scrape_url: str = "https://api.scrapingdog.com/scrape"
    # Recency filter param name/value; unconfirmed in Scrapingdog docs, so configurable (empty = off).
    scrapingdog_recency_param: str = ""
    scrapingdog_recency_value: str = ""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    admin_token: str = ""
    cors_origins: str = "*"

    live_db_path: str = str(BACKEND_DIR / "civicpulse.db")
    demo_db_path: str = str(BACKEND_DIR / "civicpulse_demo.db")

    demo_scenario: str = "jaipur-real-20261012"
    demo_step_delay_ms: int = 250

    scheduler_enabled: bool = False
    scheduler_interval_minutes: int = 120

    http_timeout_s: float = 60.0
    scrapingdog_concurrency: int = 4
    llm_concurrency: int = 3
    scan_deadline_s: float = 300.0

    ask_rate_limit_per_minute: int = 20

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
