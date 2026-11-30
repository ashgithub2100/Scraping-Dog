from datetime import datetime, timedelta

from app.scoring.severity import score_severity
from app.scoring.verification import Evidence, score_verification
from app.services.clock import IST

NOW = datetime(2026, 11, 30, 9, 30, tzinfo=IST)


def ev(domain, weight, stance="supports", hours_ago=1.0, loc="vaishali-nagar", syndicated=False, claim=None,
       cls="local_news"):
    return Evidence(url=f"https://{domain}/x", domain=domain, source_class=cls, weight=weight, stance=stance,
                    published_at=NOW - timedelta(hours=hours_ago), locality_id=loc, syndicated=syndicated,
                    status_claim=claim)


def score(evidence, kind="reported", start=NOW - timedelta(hours=3), end=None):
    return score_verification(evidence=evidence, kind=kind, event_start=start, event_end=end,
                              primary_locality="vaishali-nagar", now=NOW)


def test_two_independent_publishers_verified():
    r = score([ev("a.example", 0.70, "origin", 2), ev("b.example", 0.85, "supports", 1.3)])
    assert (r.S, r.C, r.T, r.L) == (85.0, 50.0, 100.0, 100.0)
    assert r.V == 82.25 and r.status == "verified"


def test_syndicated_copy_is_not_independent():
    r = score([ev("a.example", 0.70, "origin", 2), ev("copy.example", 0.70, "supports", 1, syndicated=True)])
    assert r.independent_sources == 1 and r.C == 0.0
    assert r.status == "unverified" or r.V < 80


def test_single_official_source_is_only_partially_verified():
    r = score([ev("gov.example", 1.0, "origin", 1, cls="official_gov")])
    assert r.V == 75.0 and r.status == "partially_verified"


def test_newer_strong_denial_blocks_verified_even_with_high_score():
    sources = [ev("a.example", 0.70, "origin", 2), ev("b.example", 0.85, "supports", 1.5),
               ev("c.example", 0.30, "supports", 1.2),
               ev("utility.example", 0.95, "contradicts", 0.3, claim="denied", cls="utility")]
    r = score(sources)
    assert r.V >= 80 and r.status == "conflicting" and r.blocking_contradiction


def test_weak_or_older_contradiction_does_not_block():
    weak = score([ev("a.example", 0.85, "origin", 2), ev("b.example", 0.70, "supports", 1),
                  ev("social.example", 0.30, "contradicts", 0.2, claim="denied")])
    assert not weak.blocking_contradiction and weak.contradictory
    older = score([ev("a.example", 0.85, "origin", 1), ev("b.example", 0.70, "supports", 0.5),
                   ev("gov.example", 1.0, "contradicts", 2, claim="denied")])
    assert not older.blocking_contradiction


def test_restored_from_credible_newer_source_is_resolution():
    r = score([ev("a.example", 0.85, "origin", 2), ev("utility.example", 0.95, "contradicts", 0.5, claim="restored")])
    assert r.resolution_evidence is not None and not r.blocking_contradiction


def test_recency_uses_event_time_and_flags_republished_story():
    old_event = NOW - timedelta(days=10)
    r = score([ev("a.example", 0.85, "origin", 1), ev("b.example", 0.70, "supports", 1)], start=old_event)
    assert r.T == 10.0 and r.republished


def test_planned_event_t_is_100_until_it_ends_then_decays():
    future = score([ev("u.example", 0.95, "origin", 15)], kind="planned",
                   start=NOW + timedelta(hours=24), end=NOW + timedelta(hours=28))
    assert future.T == 100.0
    ended = score([ev("u.example", 0.95, "origin", 15)], kind="planned",
                  start=NOW - timedelta(hours=40), end=NOW - timedelta(hours=30))
    assert ended.T == 50.0


def test_location_mismatch_lowers_l():
    r = score([ev("a.example", 0.85, "origin", 1, loc="vaishali-nagar"), ev("b.example", 0.7, "supports", 1, loc="amer")])
    assert r.L == 20.0
    r2 = score([ev("a.example", 0.85, "origin", 1, loc=None)])
    assert r2.L == 20.0


def test_severity_bands_and_factors():
    start = NOW - timedelta(hours=3)
    s = score_severity(category="electricity_outage", impact={"households": 3000}, event_start=start,
                       event_end=start + timedelta(hours=6), n_localities=1, reports_last_window=2)
    assert (s.I, s.D, s.E, s.G, s.R) == (80.0, 50.0, 85.0, 30.0, 50.0)
    assert s.P == 63.0 and s.band == "medium"
    big = score_severity(category="water_disruption", impact={"people": 50000}, event_start=start,
                         event_end=start + timedelta(hours=30), n_localities=9, reports_last_window=5)
    assert big.band == "high"


# --- regressions from suggestion.md review ---------------------------------------------------
from app.scoring.verification import origin_key  # noqa: E402


def test_articles_relaying_one_authority_count_once():
    notice = ev("utility.example", 0.95, "origin", 3, cls="utility")
    notice.origin_key = origin_key("electricity_outage", "first_party", "utility", "utility.example")
    a = ev("a.example", 0.85, "supports", 2)
    a.origin_key = origin_key("electricity_outage", "authority", "established_news", "a.example")
    b = ev("b.example", 0.70, "supports", 1)
    b.origin_key = origin_key("electricity_outage", "authority", "local_news", "b.example")
    r = score([notice, a, b])
    assert r.independent_sources == 1 and r.C == 0.0  # three sources, one origin
    own = ev("c.example", 0.70, "supports", 1)
    own.origin_key = origin_key("electricity_outage", "own_reporting", "local_news", "c.example")
    assert score([notice, a, b, own]).independent_sources == 2


def test_first_party_notice_verifies_its_schedule_only():
    notice = ev("utility.example", 0.95, "origin", 15, cls="utility")
    notice.claim_source = "first_party"
    r = score([notice], kind="planned", start=NOW + timedelta(hours=24), end=NOW + timedelta(hours=28))
    assert r.C == 100.0 and r.status == "verified"
    assert "not yet confirmed" in r.explanations["C"]
    report = ev("news.example", 0.70, "supports", 1)
    report.claim_source = "own_reporting"
    r2 = score([notice, report], kind="planned", start=NOW - timedelta(hours=1), end=NOW + timedelta(hours=3))
    assert "confirms the interruption" in r2.explanations["C"]
    # a reported (not planned) incident gets no first-party shortcut
    assert score([notice]).C == 0.0


def test_restoration_is_not_counted_as_a_dispute():
    r = score([ev("a.example", 0.85, "origin", 2), ev("u.example", 0.95, "contradicts", 0.5, claim="restored", cls="utility")])
    assert not r.contradictory and not r.blocking_contradiction
