"""Hand-built Jaipur locality list (premise 4). Unknown names are never guessed onto the map."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from app.config import DATA_DIR


@dataclass(frozen=True)
class Locality:
    id: str
    name_en: str
    name_hi: str
    lat: float
    lng: float
    zone: str

    def as_dict(self) -> dict:
        return {"id": self.id, "name_en": self.name_en, "name_hi": self.name_hi,
                "lat": self.lat, "lng": self.lng, "zone": self.zone}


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
            loc = Locality(rec["id"], rec["name_en"], rec["name_hi"], rec["lat"], rec["lng"], rec["zone"])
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


@lru_cache
def get_gazetteer() -> Gazetteer:
    data = json.loads((DATA_DIR / "jaipur_localities.json").read_text(encoding="utf-8"))
    return Gazetteer(data["localities"])
