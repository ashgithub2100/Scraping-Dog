"""Severity P = 0.30I + 0.25D + 0.20E + 0.15G + 0.10R, computed in code. Separate from V."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.config import scoring_config


@dataclass
class SeverityResult:
    I: float
    D: float
    E: float
    G: float
    R: float
    P: float
    band: str
    explanations: dict[str, str] = field(default_factory=dict)


def impact_score(impact: dict, default: float) -> tuple[float, str]:
    people = impact.get("people") or 0
    households = impact.get("households") or 0
    n = max(int(people or 0), int(households or 0) * 4)
    if n >= 40000:
        return 100.0, f"~{n:,} people affected (reported)"
    if n >= 8000:
        return 80.0, f"~{n:,} people affected (reported)"
    if n >= 2000:
        return 60.0, f"~{n:,} people affected (reported)"
    if n > 0:
        return 45.0, f"~{n:,} people affected (reported)"
    return float(default), "No reported number of people affected (default)"


def _band(value: float, rows: list[dict], key: str, longer: float) -> float:
    for row in rows:
        if value <= row[key]:
            return float(row["score"])
    return float(longer)


def velocity_score(reports_last_window: int) -> float:
    return {0: 0.0, 1: 20.0, 2: 50.0, 3: 75.0}.get(reports_last_window, 100.0)


def score_severity(
    *,
    category: str,
    impact: dict,
    event_start: datetime | None,
    event_end: datetime | None,
    n_localities: int,
    reports_last_window: int,
) -> SeverityResult:
    cfg = scoring_config()["severity"]
    w = cfg["weights"]
    ex: dict[str, str] = {}

    I, ex["I"] = impact_score(impact or {}, cfg["default_impact"])

    if event_start and event_end and event_end > event_start:
        hrs = (event_end - event_start).total_seconds() / 3600
        D = _band(hrs, cfg["duration_scores"], "max_hours", cfg["duration_longer_score"])
        ex["D"] = f"Expected duration {hrs:.1f}h"
    else:
        D = float(cfg["duration_unknown_score"])
        ex["D"] = "Duration not reported (default)"

    E = float(cfg["essential"].get(category, 50))
    ex["E"] = f"Essential-service weight for {category.replace('_', ' ')}"

    n = max(n_localities, 1)
    G = _band(n, cfg["geographic_scores"], "max_localities", cfg["geographic_more_score"])
    ex["G"] = f"{n} affected locality(ies)"

    R = velocity_score(reports_last_window)
    ex["R"] = f"{reports_last_window} independent report(s) in the last 3h (signal, not proof)"

    P = round(w["I"] * I + w["D"] * D + w["E"] * E + w["G"] * G + w["R"] * R, 2)
    bands = cfg["bands"]
    band = "high" if P >= bands["high"] else "medium" if P >= bands["medium"] else "low"
    return SeverityResult(I=I, D=D, E=E, G=G, R=R, P=P, band=band, explanations=ex)
