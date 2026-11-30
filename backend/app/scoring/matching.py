"""The ONE rule for "is this the same incident?" (review R6, O1).

Used by Discovery dedup, notice confirmation and incident upsert. Merging is decided by
same_incident(), never by a fixed time bucket. A candidate with no resolved locality or no
event time gets match_key() == None and never auto-merges; it goes to the unconfirmed list.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass
class MatchItem:
    category: str
    locality_ids: set[str] = field(default_factory=set)
    event_start: datetime | None = None
    event_end: datetime | None = None  # observed or announced end
    kind: str = "reported"  # reported | planned
    notice_url: str | None = None
    expected_end: datetime | None = None  # forecast end; only widens the window, never "ended"
    status_at: datetime | None = None  # when the status claim took effect (restoration time)
    observed_at: datetime | None = None  # page says it is under way as of this time (no exact start)


def anchor(item: MatchItem) -> datetime | None:
    """The time this item's OWN evidence places the event at: its stated start, else the moment the
    page reported it as under way. Never a time copied from another page."""
    return item.event_start or item.observed_at


def match_key(item: MatchItem) -> str | None:
    if item.kind == "planned" and item.notice_url:
        return "notice:" + hashlib.sha256(item.notice_url.encode()).hexdigest()[:16]
    if not item.locality_ids or anchor(item) is None:
        return None
    return f"{item.category}:{sorted(item.locality_ids)[0]}"


def _overlap(a: MatchItem, b: MatchItem) -> bool:
    return bool(a.locality_ids & b.locality_ids)


def _span(item: MatchItem) -> tuple[datetime, datetime]:
    start = anchor(item)
    assert start is not None
    end = item.event_end or item.expected_end or start
    return start, max(end, item.observed_at or end)


def same_incident(a: MatchItem, b: MatchItem, window_hours: float = 12) -> bool:
    """Same category, shared locality, and event windows within `window_hours` of each other."""
    if a.category != b.category:
        return False
    if a.kind == "planned" and b.kind == "planned":
        if a.notice_url and a.notice_url == b.notice_url:
            return True
    if match_key(a) is None or match_key(b) is None:
        return False
    if not _overlap(a, b):
        return False
    pad = timedelta(hours=window_hours)
    a_start, a_end = _span(a)
    b_start, b_end = _span(b)
    return b_start <= a_end + pad and b_end >= a_start - pad


def same_schedule(a: MatchItem, b: MatchItem, tolerance_minutes: float = 60) -> bool:
    """Two announcements of the same planned shutdown: same category, shared area, and the same
    announced window (starts within `tolerance_minutes`; ends too, when both give one). Different
    outlets reporting one discom schedule are one incident, not one per URL."""
    if a.kind != "planned" or b.kind != "planned" or a.category != b.category or not _overlap(a, b):
        return False
    if a.event_start is None or b.event_start is None:
        return False
    tol = timedelta(minutes=tolerance_minutes)
    if abs(a.event_start - b.event_start) > tol:
        return False
    return a.event_end is None or b.event_end is None or abs(a.event_end - b.event_end) <= tol


def confirms_notice(report: MatchItem, notice: MatchItem, grace_hours: float = 2) -> bool:
    """A reported outage confirms a planned notice when it falls inside the announced window."""
    if notice.kind != "planned" or report.kind != "reported":
        return False
    if report.category != notice.category or not _overlap(report, notice):
        return False
    at = anchor(report)
    if at is None or notice.event_start is None:
        return False
    end = notice.event_end or notice.event_start + timedelta(hours=8)
    grace = timedelta(hours=grace_hours)
    return notice.event_start - grace <= at <= end + grace


def restoration_time(restore: MatchItem) -> datetime | None:
    """When the restoration took effect: its own status time, else the end it reports. A restoration's
    event_start is never read as the outage onset (older recordings put it there; accepted last)."""
    return restore.status_at or restore.event_end or restore.event_start


def restoration_matches(restore: MatchItem, incident: MatchItem, window_hours: float = 12) -> bool:
    """A restoration report belongs to an incident in the same category and area whose event it can
    end: restored after the incident began and within `window_hours` of its (expected) end.
    A restoration with no time is not matched (it could refer to any earlier event)."""
    if restore.category != incident.category or not (restore.locality_ids & incident.locality_ids):
        return False
    at, began = restoration_time(restore), anchor(incident)
    if at is None or began is None:
        return False
    end = incident.event_end or incident.expected_end or began + timedelta(hours=24)
    return began - timedelta(hours=1) <= at <= end + timedelta(hours=window_hours)


_WORD = re.compile(r"\w+", re.UNICODE)


def text_similarity(a: str, b: str) -> float:
    """Token-set Jaccard similarity; > 0.8 means one article is a copy of the other."""
    ta = set(_WORD.findall((a or "").lower()))
    tb = set(_WORD.findall((b or "").lower()))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def is_syndicated_copy(a: str, b: str, threshold: float = 0.8) -> bool:
    return text_similarity(a, b) > threshold
