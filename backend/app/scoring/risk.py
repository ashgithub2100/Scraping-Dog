"""Early-warning risk signals. Always labeled 'signal, not prediction'."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.config import scoring_config

LABEL = "Risk signal, not a prediction"


@dataclass
class Report:
    category: str
    locality_id: str
    at: datetime
    incident_id: str


@dataclass
class Signal:
    kind: str
    category: str
    locality_id: str
    value: float
    baseline: float | None
    detail: str
    incident_ids: list[str]


def detect_surges(reports: list[Report], now: datetime) -> list[Signal]:
    cfg = scoring_config()["risk"]["surge"]
    win = timedelta(hours=cfg["window_hours"])
    base_lo = now - win - timedelta(days=cfg["baseline_days"])
    groups: dict[tuple[str, str], list[Report]] = defaultdict(list)
    for r in reports:
        groups[(r.category, r.locality_id)].append(r)
    out: list[Signal] = []
    for (cat, loc), rows in groups.items():
        recent = [r for r in rows if now - win <= r.at <= now]
        older = [r for r in rows if base_lo <= r.at < now - win]
        base_hours = cfg["baseline_days"] * 24
        hourly = len(older) / base_hours
        expected = hourly * cfg["window_hours"]
        if len(recent) >= cfg["min_reports"] and len(recent) >= cfg["multiplier"] * expected:
            out.append(Signal(
                kind="surge", category=cat, locality_id=loc, value=float(len(recent)), baseline=round(expected, 3),
                detail=f"{len(recent)} independent reports in the last {cfg['window_hours']}h vs "
                       f"{expected:.2f} expected from the previous {cfg['baseline_days']} days. {LABEL}.",
                incident_ids=sorted({r.incident_id for r in recent}),
            ))
    return out


def detect_recurrence(incidents: list[tuple[str, str, str, datetime]], now: datetime) -> list[Signal]:
    """incidents: (incident_id, category, locality_id, first_detected_at)."""
    cfg = scoring_config()["risk"]["recurrence"]
    lo = now - timedelta(days=cfg["days"])
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for inc_id, cat, loc, at in incidents:
        if lo <= at <= now:
            groups[(cat, loc)].append(inc_id)
    out: list[Signal] = []
    for (cat, loc), ids in groups.items():
        if len(ids) >= cfg["min_incidents"]:
            out.append(Signal(
                kind="recurrence", category=cat, locality_id=loc, value=float(len(ids)), baseline=None,
                detail=f"{len(ids)} {cat.replace('_', ' ')} incidents here in the last {cfg['days']} days. {LABEL}.",
                incident_ids=sorted(ids),
            ))
    return out
