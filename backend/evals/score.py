"""Scoring for the prompt eval. Pure functions, no network (unit-tested in tests/test_evals.py).

A run passes only if at least one case was scored, no case was incomplete (failed call or missing
prediction), and every metric reaches TARGET.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from app.services.clock import parse_dt
from app.services.gazetteer import get_gazetteer

FIELDS = ("category", "localities", "event_start", "status_claim", "is_planned", "claim_source")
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
    if expected.get("event_start_must_be_null"):
        return predicted in (None, "")
    want, got = parse_dt(expected["event_start"]), parse_dt(predicted)
    if got is None:
        return False
    if expected.get("date_only"):
        return want.date() == got.date()
    return abs(got - want) <= timedelta(minutes=60)


def pair(expected: list[dict], predicted: list[dict]) -> tuple[list[tuple[dict, dict | None]], list[dict]]:
    """Match each expected incident to a prediction of the SAME category, preferring shared localities.
    Returns (pairs, unmatched_predictions). A substituted incident is a miss plus a false positive."""
    left = list(predicted)
    pairs = []
    for exp in expected:
        same_cat = [p for p in left if p.get("category") == exp["category"]]
        want = set(exp["localities"])
        best = next((p for p in same_cat if resolve_ids(p.get("localities")) & want), None)
        if best is None and same_cat:
            best = same_cat[0]
        if best is not None:
            left.remove(best)
        pairs.append((exp, best))
    return pairs, left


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
    detection: Tally = field(default_factory=Tally)        # page fully right: every incident found, nothing extra
    count_agreement: Tally = field(default_factory=Tally)  # informational: same number of incidents
    false_positives: int = 0
    missed: int = 0
    stance: Tally = field(default_factory=Tally)
    stance_status: Tally = field(default_factory=Tally)
    cases_scored: int = 0
    incomplete: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    def metrics(self) -> dict[str, float | None]:
        m = {f: t.rate for f, t in self.fields.items()}
        m["detection"] = self.detection.rate
        m["stance"] = self.stance.rate
        m["stance_status"] = self.stance_status.rate
        return m

    def passed(self) -> bool:
        if self.cases_scored == 0 or self.incomplete:
            return False
        return all(v is None or v >= TARGET for v in self.metrics().values())


def score_extraction(report: Report, case: dict, predicted: list[dict]) -> None:
    report.cases_scored += 1
    expected = case["expect"]
    report.count_agreement.add(len(predicted) == len(expected))
    pairs, extra = pair(expected, predicted)
    missed = [e for e, g in pairs if g is None]
    report.false_positives += len(extra)
    report.missed += len(missed)
    report.detection.add(not extra and not missed)
    for p in extra:
        report.failures.append(f"{case['id']}: false positive {p.get('category')} {sorted(resolve_ids(p.get('localities')))}")
    for exp, got in pairs:
        if got is None:
            report.failures.append(f"{case['id']}: missed {exp['category']} {exp['localities']}")
            continue
        checks = {
            "category": got.get("category") == exp["category"],
            "localities": resolve_ids(got.get("localities")) == set(exp["localities"]),
            "is_planned": bool(got.get("is_planned")) == exp["is_planned"],
        }
        if exp.get("event_start") is not None or exp.get("event_start_must_be_null"):
            checks["event_start"] = _time_ok(exp, got.get("event_start"))
        if exp.get("status_claim") is not None:
            checks["status_claim"] = got.get("status_claim") == exp["status_claim"]
        if exp.get("claim_source") is not None:
            checks["claim_source"] = got.get("claim_source") == exp["claim_source"]
        for f, ok in checks.items():
            report.fields[f].add(ok)
            if not ok:
                want = exp.get(f) if f != "localities" else sorted(exp["localities"])
                if f == "event_start" and exp.get("event_start_must_be_null"):
                    want = None
                have = got.get(f) if f != "localities" else sorted(resolve_ids(got.get("localities")))
                report.failures.append(f"{case['id']}: {f} expected {want!r}, got {have!r}")


def pick_judgment(judgments: list[dict] | None, source_id: str) -> tuple[dict | None, str | None]:
    """Production keeps only judgments whose id matches a sent source; mirror that here."""
    matches = [j for j in (judgments or []) if isinstance(j, dict) and j.get("id") == source_id]
    if not matches:
        return None, f"no judgment for source {source_id}"
    if len(matches) > 1:
        return None, f"{len(matches)} judgments for source {source_id}"
    return matches[0], None


def score_stance(report: Report, case: dict, judgments: list[dict] | None, source_id: str = "s0") -> None:
    report.cases_scored += 1
    exp = case["expect"]
    got, problem = pick_judgment(judgments, source_id)
    got = got or {}
    ok = got.get("stance") == exp["stance"]
    report.stance.add(ok)
    if not ok:
        report.failures.append(f"{case['id']}: stance expected {exp['stance']}, got {got.get('stance')!r}"
                               + (f" ({problem})" if problem else ""))
    if exp.get("status_claim") is not None:
        ok2 = got.get("status_claim") == exp["status_claim"]
        report.stance_status.add(ok2)
        if not ok2:
            report.failures.append(f"{case['id']}: stance status expected {exp['status_claim']}, got {got.get('status_claim')!r}")
