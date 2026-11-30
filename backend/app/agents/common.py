"""Shared in-memory types passed between agents (the orchestrator persists them)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.scoring.matching import MatchItem
from app.services.gazetteer import Locality

CATEGORIES = ("water_disruption", "electricity_outage", "road_closure")


@dataclass
class Page:
    url: str
    domain: str
    title: str
    snippet: str
    search_date: str | None
    text: str = ""
    content_type: str = ""
    source_class: str = "unverified"
    weight: float = 0.3
    fetch_failed: bool = False
    error: str | None = None
    syndicated_of: str | None = None  # url of the earlier article this one copies
    published_at: str | None = None  # from the page's own metadata; beats the search engine's date

    @property
    def page_date(self) -> str | None:
        return self.published_at or self.search_date


@dataclass
class Candidate:
    category: str
    kind: str  # reported | planned
    page: Page
    localities: list[Locality]
    unresolved_names: list[str]
    event_start: datetime | None
    event_end: datetime | None
    published_at: datetime | None
    status_claim: str
    description: str
    impact: dict
    quote: str
    language: str | None
    claim_source: str | None = None
    time_text: str | None = None
    quote_verified: bool = True
    expected_end: datetime | None = None  # forecast end, kept apart from the observed event_end
    status_at: datetime | None = None  # when status_claim took effect (e.g. restoration time)

    @property
    def locality_ids(self) -> set[str]:
        return {l.id for l in self.localities}

    @property
    def primary(self) -> Locality | None:
        return self.localities[0] if self.localities else None

    def match_item(self) -> MatchItem:
        return MatchItem(
            category=self.category, locality_ids=self.locality_ids,
            event_start=self.event_start, event_end=self.event_end, kind=self.kind,
            notice_url=self.page.url if self.kind == "planned" else None,
            expected_end=self.expected_end, status_at=self.status_at,
            # an "ongoing" report with no stated start still proves the event was under way when it
            # was published; that is the page's own evidence, not a time borrowed from another page
            observed_at=self.published_at if self.status_claim in ("ongoing", "unknown") else None,
        )


@dataclass
class DiscoveryResult:
    candidates: list[Candidate] = field(default_factory=list)
    pages: dict[str, Page] = field(default_factory=dict)
    queries: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
