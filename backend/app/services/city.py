"""Which city a scan or an API request is about.

Every scan and request runs inside one city (a context variable, so parallel scans of different
cities in one process never mix). Code that needs the city calls current(). Jaipur is the default,
so anything that does not set a city behaves exactly as before.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterator

import yaml

from app.config import CONFIG_DIR


@dataclass(frozen=True)
class City:
    slug: str
    name: str
    name_hi: str
    state: str
    lat: float
    lng: float

    def as_dict(self) -> dict:
        return {"slug": self.slug, "name": self.name, "name_hi": self.name_hi, "state": self.state,
                "lat": self.lat, "lng": self.lng}


@lru_cache
def _config() -> dict:
    with open(CONFIG_DIR / "cities.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@lru_cache
def all_cities() -> dict[str, City]:
    out: dict[str, City] = {}
    for state, rows in _config()["states"].items():
        for r in rows:
            out[r["slug"]] = City(r["slug"], r["name"], r.get("hi") or r["name"], state, float(r["lat"]), float(r["lng"]))
    return out


def default_slug() -> str:
    return _config().get("default", "jaipur")


def get_city(slug: str | None) -> City:
    cities = all_cities()
    if slug and slug in cities:
        return cities[slug]
    if slug:
        raise KeyError(f"unknown city '{slug}'")
    return cities[default_slug()]


_current: ContextVar[str] = ContextVar("civicpulse_city", default="")


def current() -> City:
    return get_city(_current.get() or None)


@contextlib.contextmanager
def use_city(slug: str | None) -> Iterator[City]:
    city = get_city(slug)
    token = _current.set(city.slug)
    try:
        yield city
    finally:
        _current.reset(token)


def set_city(slug: str | None) -> City:
    """For a whole task (e.g. one scan): set and keep."""
    city = get_city(slug)
    _current.set(city.slug)
    return city


def in_city(lat: float, lng: float, city: City | None = None) -> bool:
    c = city or current()
    r = float(_config().get("radius_deg", 0.35))
    return abs(lat - c.lat) <= r and abs(lng - c.lng) <= r
