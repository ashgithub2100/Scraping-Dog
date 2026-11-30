"""Single source of 'now'. Every time calculation goes through a Clock (review R1).

Live mode uses the wall clock. Demo/replay freezes 'now' to the time the cassettes
were recorded, so recency scoring matches what happened at capture time.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def parse_dt(value: str | datetime | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt


class Clock:
    def __init__(self, frozen_at: datetime | None = None):
        self.frozen_at = parse_dt(frozen_at) if frozen_at else None

    @property
    def frozen(self) -> bool:
        return self.frozen_at is not None

    def now(self) -> datetime:
        if self.frozen_at is not None:
            return self.frozen_at
        return datetime.now(IST)

    def today_str(self) -> str:
        return self.now().strftime("%Y-%m-%d")


def to_naive_utc(dt: datetime | None) -> datetime | None:
    """Value for a DB datetime column. SQLModel >= 0.0.50 requires tz-aware values and stores UTC,
    so this returns an aware UTC datetime (name kept for call-site stability)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc)


def from_db(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST)


def iso(dt: datetime | None) -> str | None:
    """API times are always ISO-8601 in IST (+05:30)."""
    return from_db(dt).isoformat() if dt is not None else None
