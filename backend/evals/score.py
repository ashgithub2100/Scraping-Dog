"""Scoring for the prompt eval. Pure functions, no network (unit-tested in tests/test_evals.py)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from app.services.clock import parse_dt
from app.services.gazetteer import get_gazetteer

FIELDS = ("category", "localities", "event_start", "status_claim", "is_planned")
TARGET = 0.80


def resolve_ids(names: list | None) -> set[str]:
    """Same resolution rule as Discovery.to_candidate: exact alias, else first locality found in the text."""
    gz = get_gazetteer()
    out: set[str] = set()
    for name in names or []:
        loc = gz.resolve(str(name)) or next(iter(gz.find_all(str(name))), None)
        if loc:
            out.add(loc.id)
    return out


def _time_ok(expected: dict, predicted: str | None) -> bool:
    want, got = parse_dt(expected["event_start"]), parse_dt(predicted)
    if got is None:
        return False
    if expected.get("date_only"):
        return want.date() == got.date()
    return abs(got - want) <= timedelta(minutes=60)


def _pair(expected: list[dict], predicted: list[dict]) -> list[tuple[dict, dict | None]]:
    """Greedy match: shared locality first, then same category."""
    left = list(predicted)
    pairs = []
    for exp in expected:
        want = set(exp["localities"])
        best = next((p for p in left if resolve_ids(p.get("localities")) & want), None)
        if best is None:
            best = next((p for p in left if p.get("category") == exp["category"]), None)
        if best is not None:
            left.remove(best)
        pairs.append((exp, best))
    return pairs


@dataclass
class Tally:
    hits: int = 0
    total: int = 0

    def add(self, ok: bool) -> None:
        self.total += 1
        self.hits += int(ok)

    @property
    def rate(self) -> float | None:
        return self.hits / self.total if self.total else None


@dataclass
class Report:
    fields: dict[str, Tally] = field(default_factory=lambda: {f: Tally() for f in FIELDS})
    detection: Tally = field(default_factory=Tally)       # per page: right number of incidents (incl. negatives)
    false_positives: int = 0
    stance: Tally = field(default_factory=Tally)
    stance_status: Tally = field(default_factory=Tally)
    failures: list[str] = field(default_factory=list)

    def metrics(self) -> dict[str, float | None]:
        m = {f: t.rate for f, t in self.fields.items()}
        m["detection"] = self.detection.rate
        m["stance"] = self.stance.rate
        m["stance_status"] = self.stance_status.rate
        return m

    def passed(self) -> bool:
        return all(v is None or v >= TARGET for v in self.metrics().values())


def score_extraction(report: Report, case: dict, predicted: list[dict]) -> None:
    expected = case["expect"]
    ok_count = len(predicted) == len(expected)
    report.detection.add(ok_count)
    if not ok_count:
        report.failures.append(f"{case['id']}: expected {len(expected)} incident(s), got {len(predicted)}")
    report.false_positives += max(0, len(predicted) - len(expected))
    for exp, got in _pair(expected, predicted):
        if got is None:
            for f in FIELDS:
                if f == "event_start" and exp.get("event_start") is None:
                    continue
                if f == "status_claim" and exp.get("status_claim") is None:
                    continue
                report.fields[f].add(False)
            report.failures.append(f"{case['id']}: missed {exp['category']} {exp['localities']}")
            continue
        checks = {
            "category": got.get("category") == exp["category"],
            "localities": resolve_ids(got.get("localities")) == set(exp["localities"]),
            "is_planned": bool(got.get("is_planned")) == exp["is_planned"],
        }
        if exp.get("event_start") is not None:
            checks["event_start"] = _time_ok(exp, got.get("event_start"))
        if exp.get("status_claim") is not None:
            checks["status_claim"] = got.get("status_claim") == exp["status_claim"]
        for f, ok in checks.items():
            report.fields[f].add(ok)
            if not ok:
                want = exp.get(f) if f != "localities" else sorted(exp["localities"])
                have = got.get(f) if f != "localities" else sorted(resolve_ids(got.get("localities")))
                report.failures.append(f"{case['id']}: {f} expected {want!r}, got {have!r}")


def score_stance(report: Report, case: dict, judgment: dict | None) -> None:
    exp = case["expect"]
    got = judgment or {}
    ok = got.get("stance") == exp["stance"]
    report.stance.add(ok)
    if not ok:
        report.failures.append(f"{case['id']}: stance expected {exp['stance']}, got {got.get('stance')!r}")
    if exp.get("status_claim") is not None:
        ok2 = got.get("status_claim") == exp["status_claim"]
        report.stance_status.add(ok2)
        if not ok2:
            report.failures.append(f"{case['id']}: stance status expected {exp['status_claim']}, got {got.get('status_claim')!r}")
