"""Jaipur locality list: the hand-built file, plus places found with Scrapingdog's Google Maps API
(backend/data/places_from_maps.json, written by discovery, reloaded by every process when it changes).
Unknown names are never guessed onto the map: a Maps place is kept only inside Jaipur's bounding box
and when its name matches, and is marked source="google_maps" (approximate)."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
import os
import threading
from pathlib import Path

from app.config import BACKEND_DIR, DATA_DIR

PLACES_FILE = BACKEND_DIR / "data" / "places_from_maps.json"
JAIPUR_BBOX = (26.70, 27.10, 75.55, 76.05)  # lat min, lat max, lng min, lng max
DEVANAGARI = re.compile("[ऀ-ॿ]")


@dataclass(frozen=True)
class Locality:
    id: str
    name_en: str
    name_hi: str
    lat: float
    lng: float
    zone: str
    source: str = "list"  # list (hand-built) | google_maps (approximate, found by name)

    def as_dict(self) -> dict:
        return {"id": self.id, "name_en": self.name_en, "name_hi": self.name_hi,
                "lat": self.lat, "lng": self.lng, "zone": self.zone, "source": self.source}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "").lower()
    # explicit punctuation list: \W would also strip Devanagari vowel signs
    text = re.sub(r"[\-_.,/()?!:;'\"|।॥“”‘’]+", " ", text)
    text = re.sub(r"\b(jaipur|जयपुर|area|colony|क्षेत्र|इलाका|इलाके)\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class Gazetteer:
    def __init__(self, records: list[dict]):
        self.by_id: dict[str, Locality] = {}
        self._alias: dict[str, str] = {}
        for rec in records:
            loc = Locality(rec["id"], rec["name_en"], rec["name_hi"], rec["lat"], rec["lng"], rec["zone"],
                           rec.get("source", "list"))
            self.by_id[loc.id] = loc
            for name in [rec["name_en"], rec["name_hi"], *rec.get("aliases", [])]:
                self._alias[_norm(name)] = loc.id
        # longest aliases first so "new sanganer road" wins over "sanganer"
        self._ordered = sorted(self._alias.items(), key=lambda kv: -len(kv[0]))

    def get(self, locality_id: str | None) -> Locality | None:
        return self.by_id.get(locality_id) if locality_id else None

    def resolve(self, name: str | None) -> Locality | None:
        """Exact alias match on a single locality name."""
        if not name:
            return None
        key = _norm(name)
        loc_id = self._alias.get(key)
        return self.by_id[loc_id] if loc_id else None

    def find_all(self, text: str | None) -> list[Locality]:
        """All localities mentioned in free text (questions, notice area lists)."""
        if not text:
            return []
        hay = f" {_norm(text)} "
        found: list[str] = []
        for alias, loc_id in self._ordered:
            if loc_id in found:
                continue
            if f" {alias} " in hay:
                found.append(loc_id)
                hay = hay.replace(f" {alias} ", " ")
        return [self.by_id[i] for i in found]

    def same_zone(self, a: str | None, b: str | None) -> bool:
        la, lb = self.get(a), self.get(b)
        return bool(la and lb and la.zone == lb.zone)

    def all(self) -> list[Locality]:
        return list(self.by_id.values())


def in_jaipur(lat: float, lng: float) -> bool:
    lo_lat, hi_lat, lo_lng, hi_lng = JAIPUR_BBOX
    return lo_lat <= lat <= hi_lat and lo_lng <= lng <= hi_lng


def norm_name(text: str) -> str:
    return _norm(text)


def _read_places(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"places": [], "rejected": []}


_lock = threading.Lock()
_cache: dict = {"key": None, "gz": None}


def get_gazetteer() -> Gazetteer:
    """Hand-built list + Maps places. Rebuilt only when the places file changes (cheap stat per call)."""
    path = PLACES_FILE
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        key = (str(path), None)
    with _lock:
        if _cache["key"] != key:
            base = json.loads((DATA_DIR / "jaipur_localities.json").read_text(encoding="utf-8"))["localities"]
            extra = _read_places(path).get("places", []) if key[1] is not None else []
            known = {r["id"] for r in base}
            _cache.update(key=key, gz=Gazetteer(base + [p for p in extra if p["id"] not in known]))
        return _cache["gz"]


def maps_rejected(name: str) -> bool:
    return norm_name(name) in set(_read_places(PLACES_FILE).get("rejected", []))


def save_maps_result(name: str, place: dict | None) -> Locality | None:
    """Persist one Maps lookup (accepted place or rejected name) so no name is ever paid for twice."""
    data = _read_places(PLACES_FILE)
    key = norm_name(name)
    if place is None:
        if key not in data.setdefault("rejected", []):
            data["rejected"].append(key)
        loc = None
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", norm_name(place["title"]).encode("ascii", "ignore").decode().lower()).strip("-")
        pid = "maps-" + (slug or str(abs(hash(place.get("place_id") or key)) % 10**8))
        rec = next((p for p in data.setdefault("places", []) if p["id"] == pid), None)
        if rec is None:
            rec = {"id": pid, "name_en": place["title"], "name_hi": name if DEVANAGARI.search(name) else place["title"],
                   "aliases": [], "lat": round(place["lat"], 5), "lng": round(place["lng"], 5), "zone": "maps",
                   "source": "google_maps", "place_id": place.get("place_id"), "address": place.get("address", "")}
            data["places"].append(rec)
        if name not in rec["aliases"]:
            rec["aliases"].append(name)
        loc = Locality(rec["id"], rec["name_en"], rec["name_hi"], rec["lat"], rec["lng"], "maps", "google_maps")
    PLACES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PLACES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, PLACES_FILE)
    return loc
