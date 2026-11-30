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
    event_end: datetime | None = None
    kind: str = "reported"  # reported | planned
    notice_url: str | None = None


def match_key(item: MatchItem) -> str | None:
    if item.kind == "planned" and item.notice_url:
        return "notice:" + hashlib.sha256(item.notice_url.encode()).hexdigest()[:16]
    if not item.locality_ids or item.event_start is None:
        return None
    return f"{item.category}:{sorted(item.locality_ids)[0]}"


def _overlap(a: MatchItem, b: MatchItem) -> bool:
    return bool(a.locality_ids & b.locality_ids)


def _window(item: MatchItem, pad: timedelta) -> tuple[datetime, datetime]:
    start = item.event_start
    end = item.event_end or item.event_start
    assert start is not None and end is not None
    return start - pad, end + pad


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
    a_lo, a_hi = _window(a, pad)
    b_start = b.event_start
    b_end = b.event_end or b.event_start
    assert b_start is not None and b_end is not None
    return b_start <= a_hi and b_end >= a_lo


def confirms_notice(report: MatchItem, notice: MatchItem, grace_hours: float = 2) -> bool:
    """A reported outage confirms a planned notice when it falls inside the announced window."""
    if notice.kind != "planned" or report.kind != "reported":
        return False
    if report.category != notice.category or not _overlap(report, notice):
        return False
    if report.event_start is None or notice.event_start is None:
        return False
    end = notice.event_end or notice.event_start + timedelta(hours=8)
    grace = timedelta(hours=grace_hours)
    return notice.event_start - grace <= report.event_start <= end + grace


def restoration_matches(restore: MatchItem, incident: MatchItem, window_hours: float = 12) -> bool:
    """A restoration report belongs to an incident in the same category and area whose event it can
    end: restored after the incident began and within `window_hours` of its (expected) end.
    A restoration with no time is not matched (it could refer to any earlier event)."""
    if restore.category != incident.category or not (restore.locality_ids & incident.locality_ids):
        return False
    if restore.event_start is None or incident.event_start is None:
        return False
    end = incident.event_end or incident.event_start + timedelta(hours=24)
    return incident.event_start - timedelta(hours=1) <= restore.event_start <= end + timedelta(hours=window_hours)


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
