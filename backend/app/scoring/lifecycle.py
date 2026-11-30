"""Incident state machine (review O6). Pure functions: (state, event) -> new state + flags.

NEW --stored--> VERIFYING
VERIFYING --V>=80 & no blocking contradiction--> VERIFIED --recommendations saved--> ACTIONABLE
VERIFYING --V<80--> MONITORING
VERIFYING --blocking contradiction--> MONITORING (+contradictory, +needs_review, status=conflicting)
MONITORING --revisit scan--> VERIFYING
ACTIONABLE --new contradicting evidence on revisit--> VERIFYING
VERIFIED|ACTIONABLE|MONITORING --resolution evidence--> RESOLVED
MONITORING --no support for 72h--> RESOLVED (expired_unverified)
any active --TTL without new evidence--> +stale (lifecycle unchanged)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

NEW, VERIFYING, MONITORING, VERIFIED, ACTIONABLE, RESOLVED = (
    "NEW", "VERIFYING", "MONITORING", "VERIFIED", "ACTIONABLE", "RESOLVED",
)
ACTIVE = {NEW, VERIFYING, MONITORING, VERIFIED, ACTIONABLE}

ALLOWED = {
    (NEW, VERIFYING),
    (VERIFYING, VERIFIED),
    (VERIFYING, MONITORING),
    (VERIFIED, ACTIONABLE),
    (MONITORING, VERIFYING),
    (ACTIONABLE, VERIFYING),
    (VERIFIED, VERIFYING),
    (VERIFIED, RESOLVED),
    (ACTIONABLE, RESOLVED),
    (MONITORING, RESOLVED),
    (VERIFYING, RESOLVED),
}


class IllegalTransition(Exception):
    pass


@dataclass
class StateChange:
    lifecycle: str
    needs_review: bool
    contradictory: bool
    trigger: str
    resolution_reason: str | None = None


def check(src: str, dst: str) -> None:
    if src != dst and (src, dst) not in ALLOWED:
        raise IllegalTransition(f"{src} -> {dst}")


def start_verification(current: str) -> StateChange:
    """Called when a scan (new or revisit) starts verifying an incident."""
    if current == NEW:
        check(NEW, VERIFYING)
        return StateChange(VERIFYING, False, False, "stored")
    if current in (MONITORING, ACTIONABLE, VERIFIED):
        check(current, VERIFYING)
        return StateChange(VERIFYING, False, False, "revisit")
    return StateChange(current, False, False, "noop")


def after_verification(*, status: str, blocking: bool, contradictory: bool, resolved: bool,
                       requires_review: bool = False) -> StateChange:
    """From VERIFYING, given the verification result."""
    if resolved:
        check(VERIFYING, RESOLVED)
        return StateChange(RESOLVED, False, contradictory, "resolution evidence", "resolution_evidence")
    if blocking:
        check(VERIFYING, MONITORING)
        return StateChange(MONITORING, True, True, "blocking contradiction")
    if status == "verified":
        check(VERIFYING, VERIFIED)
        return StateChange(VERIFIED, requires_review, contradictory, "verification threshold met")
    check(VERIFYING, MONITORING)
    return StateChange(MONITORING, requires_review, contradictory, f"verification {status}")


def after_recommendations(current: str) -> StateChange:
    check(current, ACTIONABLE)
    return StateChange(ACTIONABLE, False, False, "recommendations saved")


def expire_if_unsupported(current: str, last_support: datetime | None, now: datetime, hours: float) -> StateChange | None:
    if current == MONITORING and last_support and now - last_support > timedelta(hours=hours):
        check(MONITORING, RESOLVED)
        return StateChange(RESOLVED, False, False, "no support for 72h", "expired_unverified")
    return None


def is_stale(last_evidence: datetime | None, now: datetime, ttl_hours: float) -> bool:
    return bool(last_evidence and now - last_evidence > timedelta(hours=ttl_hours))
