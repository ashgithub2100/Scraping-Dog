"""SQLite schema. Fields queried or updated on their own get columns; documents read whole are JSON."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel


class Scan(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    mode: str
    city: str = Field(default="jaipur", index=True)
    scenario: Optional[str] = None
    categories: list = Field(default_factory=list, sa_column=Column(JSON))
    status: str = "running"  # running | completed | partial | failed
    started_at: datetime
    finished_at: Optional[datetime] = None
    clock_now: Optional[datetime] = None  # the frozen 'now' in demo mode
    credits_used: int = 0
    llm_calls: int = 0
    summary: dict = Field(default_factory=dict, sa_column=Column(JSON))


class Incident(SQLModel, table=True):
    id: str = Field(primary_key=True)  # CIV-YYYYMMDD-NNN
    city: str = Field(default="jaipur", index=True)  # slug from config/cities.yaml
    category: str = Field(index=True)  # water_disruption | electricity_outage | road_closure
    kind: str = "reported"  # reported | planned
    match_key: Optional[str] = Field(default=None, index=True)
    notice_url: Optional[str] = None  # multi-area notices are keyed by their notice URL (O1)
    locality_id: Optional[str] = Field(default=None, index=True)  # primary locality
    locality_raw: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    title: str = ""
    description: str = ""
    status_claim: Optional[str] = None  # ongoing | restored | scheduled | unknown
    event_start: Optional[datetime] = None
    event_end: Optional[datetime] = None  # observed or announced end, never a forecast
    expected_end: Optional[datetime] = None  # forecast restoration ("expected by noon")
    first_detected_at: datetime
    last_updated_at: datetime
    verification_score: Optional[float] = None
    verification_status: str = "unverified"
    severity_score: Optional[float] = None
    severity_band: Optional[str] = None
    lifecycle: str = Field(default="NEW", index=True)
    needs_review: bool = False
    stale: bool = False
    contradictory: bool = False
    confirmed_by_notice: bool = False
    confirmed_notice_id: Optional[str] = None
    requires_human_review: bool = False
    resolution_reason: Optional[str] = None
    partially_restored: bool = False
    restoration_overdue: bool = False  # expected_end passed with no confirmed restoration
    # freshness: last recheck attempt vs last one that actually retrieved evidence
    last_check_attempt_at: Optional[datetime] = None
    last_check_success_at: Optional[datetime] = None
    last_check_error: Optional[str] = None
    impact: dict = Field(default_factory=dict, sa_column=Column(JSON))
    explanation: list = Field(default_factory=list, sa_column=Column(JSON))
    last_scan_id: Optional[int] = None


class IncidentLocality(SQLModel, table=True):
    """Review R3: one incident can affect many localities."""

    __table_args__ = (UniqueConstraint("incident_id", "locality_id"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    incident_id: str = Field(index=True, foreign_key="incident.id")
    locality_id: str = Field(index=True)
    role: str = "affected"  # primary | affected
    status: str = "affected"  # affected | restored  (per-area service status)
    status_at: Optional[datetime] = None
    status_source_url: Optional[str] = None


class Source(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("incident_id", "url"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    incident_id: str = Field(index=True, foreign_key="incident.id")
    url: str
    domain: str
    source_class: str
    weight: float
    title: str = ""
    published_at: Optional[datetime] = None
    event_time: Optional[datetime] = None
    status_at: Optional[datetime] = None  # when its status_claim took effect (e.g. restored at 09:25)
    language: Optional[str] = None
    locality_id: Optional[str] = None  # locality this source names (for the L factor)
    area_ids: list = Field(default_factory=list, sa_column=Column(JSON))  # every area its statement covers
    claim_source: Optional[str] = None  # first_party | authority | own_reporting | other_outlet
    origin_key: Optional[str] = None  # who the claim really comes from; one origin counts once in C
    quote_verified: bool = True  # quote found verbatim in the retrieved text
    stance: str = "origin"  # origin | supports | contradicts | unrelated | fetch_failed
    quote: str = ""
    status_claim: Optional[str] = None
    syndicated_of: Optional[int] = None
    content_hash: Optional[str] = None
    fetched_at: datetime
    scan_id: Optional[int] = None


class ScoreFactor(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    incident_id: str = Field(index=True, foreign_key="incident.id")
    kind: str  # V | P
    factor: str
    value: float
    weight: float
    explanation: str
    computed_at: datetime


class Recommendation(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    incident_id: str = Field(index=True, foreign_key="incident.id")
    audience: str
    action: str
    reason: str
    type: str  # precaution | instruction
    source_url: Optional[str] = None


class AgentEvent(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    scan_id: int = Field(index=True)
    seq: int
    ts: datetime
    agent: str
    step: str
    incident_id: Optional[str] = Field(default=None, index=True)
    payload: dict = Field(default_factory=dict, sa_column=Column(JSON))


class IncidentSnapshot(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    incident_id: str = Field(index=True, foreign_key="incident.id")
    ts: datetime
    # per-area service status at this moment, e.g. {"jagatpura": "affected", "sitapura": "restored"}
    area_status: Optional[dict] = Field(default=None, sa_column=Column(JSON))
    lifecycle: str
    verification_status: str
    verification_score: Optional[float] = None
    severity_score: Optional[float] = None
    affected_locality_ids: list = Field(default_factory=list, sa_column=Column(JSON))
    status_claim: Optional[str] = None
    trigger: str = ""
    scan_id: Optional[int] = None


class RiskSignal(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    kind: str  # surge | recurrence | citywide_surge
    city: str = Field(default="jaipur", index=True)
    category: str
    locality_id: str
    value: float
    baseline: Optional[float] = None
    detail: str
    incident_ids: list = Field(default_factory=list, sa_column=Column(JSON))
    detected_at: datetime
    scan_id: Optional[int] = None
    active: bool = True


class PageCache(SQLModel, table=True):
    url_hash: str = Field(primary_key=True)
    url: str
    text: str
    content_type: str = ""
    published_at: Optional[str] = None
    fetched_at: datetime


class CreditLedger(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    day: str = Field(index=True)  # YYYY-MM-DD (IST)
    scan_id: int
    stage: str
    credits: int
    mode: str
