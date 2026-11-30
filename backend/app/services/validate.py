"""Validate AI output before it touches the database, and pick the relevant part of long pages.

- Every extracted incident / stance judgment is checked against a strict schema; invalid items are
  dropped (and reported), never stored half-formed.
- Quotes must appear in the retrieved text; an unverifiable quote is blanked and flagged.
- Long pages: instead of the first N characters, send the windows around category and locality
  mentions so a notice deep in a page is not cut off.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.clock import parse_dt

Category = Literal["water_disruption", "electricity_outage", "road_closure"]
ClaimSource = Literal["first_party", "authority", "own_reporting", "other_outlet"]


def _none_if_blank(v):
    return None if v in ("", "null", "None") else v


class Impact(BaseModel):
    model_config = ConfigDict(extra="ignore")
    people: Optional[int] = Field(default=None, ge=0)
    households: Optional[int] = Field(default=None, ge=0)


class ExtractedIncident(BaseModel):
    model_config = ConfigDict(extra="ignore")
    category: Category
    is_planned: bool = False
    localities: list[str] = Field(default_factory=list, max_length=40)
    event_start: Optional[str] = None
    event_end: Optional[str] = None
    expected_end: Optional[str] = None
    status_at: Optional[str] = None
    time_text: Optional[str] = Field(default=None, max_length=300)
    published_at: Optional[str] = None
    status_claim: Literal["ongoing", "restored", "scheduled", "unknown"] = "unknown"
    claim_source: Optional[ClaimSource] = None
    description: str = Field(default="", max_length=600)
    impact: Impact = Field(default_factory=Impact)
    quote: str = Field(default="", max_length=800)
    language: Optional[Literal["hi", "en"]] = None

    @field_validator("event_start", "event_end", "expected_end", "status_at", "published_at", "claim_source",
                     "language", mode="before")
    @classmethod
    def blank_to_none(cls, v):
        return _none_if_blank(v)

    @field_validator("event_start", "event_end", "expected_end", "status_at", "published_at")
    @classmethod
    def parseable(cls, v):
        if v is not None and parse_dt(v) is None:
            raise ValueError("not an ISO-8601 time")
        return v

    @field_validator("impact", mode="before")
    @classmethod
    def impact_dict(cls, v):
        return v or {}

    @field_validator("status_claim", mode="before")
    @classmethod
    def blank_status(cls, v):
        return _none_if_blank(v) or "unknown"

    @field_validator("localities", mode="before")
    @classmethod
    def strings(cls, v):
        return [str(x) for x in (v or []) if str(x).strip()]


class StanceJudgment(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    stance: Literal["supports", "contradicts", "unrelated"]
    status_claim: Literal["ongoing", "restored", "denied", "scheduled", "unknown"] = "unknown"
    localities: list[str] = Field(default_factory=list, max_length=40)
    event_time: Optional[str] = None
    claim_source: Optional[ClaimSource] = None
    quote: str = Field(default="", max_length=800)

    @field_validator("event_time", "claim_source", mode="before")
    @classmethod
    def blank_to_none(cls, v):
        return _none_if_blank(v)

    @field_validator("status_claim", mode="before")
    @classmethod
    def blank_status(cls, v):
        return _none_if_blank(v) or "unknown"

    @field_validator("event_time")
    @classmethod
    def parseable(cls, v):
        if v is not None and parse_dt(v) is None:
            return None  # stance can still be used without a time
        return v

    @field_validator("localities", mode="before")
    @classmethod
    def strings(cls, v):
        if isinstance(v, str):  # tolerate the v1 single "locality" shape
            v = [v]
        return [str(x) for x in (v or []) if str(x).strip()]


def validate_items(model: type[BaseModel], items) -> tuple[list[BaseModel], list[str]]:
    good, errors = [], []
    for i, item in enumerate(items if isinstance(items, list) else []):
        if isinstance(item, dict) and "localities" not in item and "locality" in item:
            item = {**item, "localities": item.get("locality")}
        try:
            good.append(model.model_validate(item))
        except ValidationError as exc:
            errors.append(f"item {i}: {exc.errors()[0]['loc']} {exc.errors()[0]['msg']}")
    return good, errors


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "").lower()
    return re.sub(r"[\s​‌‍]+", " ", text).strip(" .।\"'“”")


def quote_in_text(quote: str, text: str) -> bool:
    """True if the quote (whitespace/case-insensitive) appears in the retrieved text."""
    q = _norm(quote)
    return bool(q) and q in _norm(text)


def relevant_excerpt(text: str, terms: list[str], limit: int = 12000, window: int = 1500) -> str:
    """Short pages pass through. Long pages: windows around term hits, in page order, up to `limit`."""
    if len(text) <= limit:
        return text
    low = text.lower()
    spans: list[list[int]] = []
    for term in terms:
        t = term.lower()
        if not t:
            continue
        for m in re.finditer(re.escape(t), low):
            spans.append([max(0, m.start() - window), min(len(text), m.end() + window)])
    if not spans:
        return text[:limit]
    spans.sort()
    merged = [spans[0]]
    for s in spans[1:]:
        if s[0] <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], s[1])
        else:
            merged.append(s)
    out, used = [], 0
    for a, b in merged:
        piece = text[a:b]
        if used + len(piece) > limit:
            piece = piece[: max(0, limit - used)]
        out.append(piece)
        used += len(piece)
        if used >= limit:
            break
    return "\n…\n".join(out)
