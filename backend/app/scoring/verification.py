"""Verification score V = 0.35S + 0.25C + 0.20T + 0.20L, computed in code (premise 3).

The LLM only labels each source's stance; everything here is deterministic and explained.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.config import scoring_config

SUPPORTING = {"origin", "supports"}


@dataclass
class Evidence:
    url: str
    domain: str
    source_class: str
    weight: float
    stance: str  # origin | supports | contradicts | unrelated | fetch_failed
    published_at: datetime | None = None
    event_time: datetime | None = None
    locality_id: str | None = None
    status_claim: str | None = None
    syndicated: bool = False
    origin_key: str | None = None  # who the claim really comes from (see origin_key())
    claim_source: str | None = None


AUTHORITY_CLASSES = {"official_gov", "utility"}


def origin_key(category: str, claim_source: str | None, source_class: str, domain: str) -> str:
    """Sources that relay the same authority share one origin, so three articles quoting the discom
    count as one confirmation, not three. Everything else is its own outlet."""
    if claim_source in ("first_party", "authority") or source_class in AUTHORITY_CLASSES:
        return f"authority:{category}"
    return f"outlet:{domain}"


@dataclass
class VerificationResult:
    S: float
    C: float
    T: float
    L: float
    V: float
    status: str  # verified | partially_verified | needs_investigation | unverified | conflicting
    blocking_contradiction: bool
    contradictory: bool
    republished: bool
    resolution_evidence: Evidence | None
    independent_sources: int
    explanations: dict[str, str] = field(default_factory=dict)


def _hours(a: datetime, b: datetime) -> float:
    return (a - b).total_seconds() / 3600.0


def recency_score(hours: float, cfg: dict) -> float:
    if hours < 0:
        return 100.0
    for row in cfg["recency"]:
        if hours <= row["max_hours"]:
            return float(row["score"])
    return float(cfg["recency_older_score"])


def score_verification(
    *,
    evidence: list[Evidence],
    kind: str,
    event_start: datetime | None,
    event_end: datetime | None,
    primary_locality: str | None,
    now: datetime,
    same_zone=lambda a, b: False,
) -> VerificationResult:
    cfg = scoring_config()["verification"]
    life = scoring_config()["lifecycle"]
    w = cfg["weights"]
    ex: dict[str, str] = {}

    supporting = [e for e in evidence if e.stance in SUPPORTING]
    contradicting = [e for e in evidence if e.stance == "contradicts"]

    # S: strongest supporting source
    best = max(supporting, key=lambda e: e.weight, default=None)
    S = round(best.weight * 100, 2) if best else 0.0
    ex["S"] = (f"Strongest supporting source: {best.domain} ({best.source_class}, weight {best.weight:.2f})"
               if best else "No supporting source")

    # C: independent corroboration. Syndicated copies don't count; sources relaying the same
    # authority share one origin. A first-party notice is authoritative for the schedule it announces.
    origins = {(e.origin_key or f"outlet:{e.domain}") for e in supporting if not e.syndicated}
    n_indep = len(origins)
    scores = cfg["corroboration_scores"]
    idx = max(0, min(n_indep - 1, len(scores) - 1))
    C = float(scores[idx]) if n_indep else 0.0
    copies = sum(1 for e in supporting if e.syndicated)
    relayed = sum(1 for e in supporting if not e.syndicated and (e.origin_key or "").startswith("authority:")) - \
        sum(1 for o in origins if o.startswith("authority:"))
    ex["C"] = (f"{n_indep} independent origin(s) support the claim"
               + (f"; {copies} syndicated cop{'y' if copies == 1 else 'ies'} not counted" if copies else "")
               + (f"; {relayed} source(s) relaying the same authority counted once" if relayed > 0 else "")
               + f" -> {max(n_indep - 1, 0)} corroborating beyond the first")
    first_party = next((e for e in supporting if e.claim_source == "first_party"
                        or e.source_class in AUTHORITY_CLASSES), None)
    if kind == "planned" and first_party is not None:
        C = float(scores[-1])
        observed = any(e is not first_party and e.claim_source != "first_party"
                       and e.source_class not in AUTHORITY_CLASSES for e in supporting)
        ex["C"] = (f"First-party notice from {first_party.domain} is authoritative for the schedule it announces; "
                   + ("a separate report confirms the interruption happened" if observed
                      else "the actual interruption is not yet confirmed by a separate report"))

    # T: time relevance (event time, not publish time). Planned: 100 until the event ends (O9).
    republished = False
    if kind == "planned":
        end = event_end or event_start
        if end is None or now <= end:
            T = 100.0
            ex["T"] = "Planned event has not ended yet"
        else:
            T = recency_score(_hours(now, end), cfg)
            ex["T"] = f"Planned event ended {_hours(now, end):.1f}h ago"
    else:
        ref = event_start or min((e.published_at for e in supporting if e.published_at), default=None)
        if ref is None:
            T = float(cfg["recency_older_score"])
            ex["T"] = "No event or publish time found"
        else:
            hrs = _hours(now, ref)
            T = recency_score(hrs, cfg)
            ex["T"] = f"Event started {max(hrs, 0):.1f}h before now" if event_start else f"First report {hrs:.1f}h ago (no event time)"
        if event_start:
            latest_pub = max((e.published_at for e in supporting if e.published_at), default=None)
            if latest_pub and _hours(latest_pub, event_start) > cfg["republished_gap_hours"]:
                republished = True
                ex["T"] += "; story was republished long after the event"

    # L: location consistency across supporting sources
    ids = [e.locality_id for e in supporting]
    known = [i for i in ids if i]
    ls = cfg["location_scores"]
    if not known:
        L = float(ls["city_only"])
        ex["L"] = "Sources name only the city, no locality"
    elif len(set(known)) == 1 and len(known) == len(ids):
        L = float(ls["same_locality"])
        ex["L"] = f"All supporting sources name the same locality ({known[0]})"
    elif len(set(known)) == 1 or all(same_zone(known[0], k) for k in known):
        L = float(ls["same_zone"])
        ex["L"] = "Sources agree on the area but not all name the same locality"
    else:
        L = float(ls["city_only"])
        ex["L"] = "Sources name different localities"

    V = round(w["S"] * S + w["C"] * C + w["T"] * T + w["L"] * L, 2)

    # Contradictions: a newer, strong denial blocks 'verified'; 'restored' is resolution evidence.
    latest_support = max((e.published_at for e in supporting if e.published_at), default=None)

    def newer(e: Evidence) -> bool:
        return bool(e.published_at and (latest_support is None or e.published_at > latest_support))

    resolution = None
    for e in sorted(contradicting, key=lambda x: x.published_at or now):
        if e.status_claim == "restored" and e.weight >= life["resolution_min_weight"] and newer(e):
            resolution = e
    blocking = any(
        e.weight >= cfg["contradiction_min_weight"] and newer(e) and e.status_claim != "restored"
        for e in contradicting
    )

    th = cfg["thresholds"]
    if blocking:
        status = "conflicting"
    elif V >= th["verified"]:
        status = "verified"
    elif V >= th["partially_verified"]:
        status = "partially_verified"
    elif V >= th["needs_investigation"]:
        status = "needs_investigation"
    else:
        status = "unverified"

    if blocking:
        ex["decision"] = "A newer high-credibility source contradicts the reports; held for review"
    else:
        ex["decision"] = f"V = {V} -> {status.replace('_', ' ')}"

    return VerificationResult(
        S=S, C=C, T=T, L=L, V=V, status=status,
        blocking_contradiction=blocking,
        contradictory=any(e.status_claim != "restored" for e in contradicting),  # a restoration is not a dispute
        republished=republished, resolution_evidence=resolution,
        independent_sources=n_indep, explanations=ex,
    )
