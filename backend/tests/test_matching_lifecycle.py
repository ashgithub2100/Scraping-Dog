from datetime import datetime, timedelta

import pytest

from app.scoring import lifecycle as lc
from app.scoring.matching import MatchItem, confirms_notice, is_syndicated_copy, match_key, same_incident
from app.services.clock import IST

T0 = datetime(2026, 11, 30, 11, 50, tzinfo=IST)


def item(cat="electricity_outage", locs=("vaishali-nagar",), start=T0, end=None, kind="reported", url=None):
    return MatchItem(category=cat, locality_ids=set(locs), event_start=start, event_end=end, kind=kind, notice_url=url)


@pytest.mark.parametrize("a,b,expected", [
    (item(), item(start=T0 + timedelta(minutes=20)), True),          # 11:50 vs 12:10 (no bucket edge)
    (item(), item(start=T0 + timedelta(hours=11)), True),
    (item(), item(start=T0 + timedelta(hours=13)), False),
    (item(), item(cat="water_disruption"), False),
    (item(), item(locs=("amer",)), False),
    (item(), item(locs=()), False),                                  # unresolved locality never merges
    (item(), item(start=None), False),                               # unknown time never merges
    (item(locs=("a", "b")), item(locs=("b",)), True),                # shared locality
    (item(kind="planned", url="u1"), item(kind="planned", url="u1", start=None), True),
])
def test_same_incident(a, b, expected):
    assert same_incident(a, b, 12) is expected


def test_match_key_null_cases():
    assert match_key(item(locs=())) is None
    assert match_key(item(start=None)) is None
    assert match_key(item(kind="planned", url="https://x/notice.pdf")).startswith("notice:")


def test_report_confirms_notice_only_inside_window():
    notice = item(kind="planned", locs=("jagatpura", "sitapura"), start=T0, end=T0 + timedelta(hours=4), url="n")
    assert confirms_notice(item(locs=("jagatpura",), start=T0 + timedelta(minutes=10)), notice)
    assert not confirms_notice(item(locs=("jagatpura",), start=T0 + timedelta(hours=9)), notice)
    assert not confirms_notice(item(locs=("amer",), start=T0), notice)


def test_syndication_detection():
    a = "वैशाली नगर में सुबह 6 बजे से बिजली गुल है। फीडर में खराबी के कारण करीब 3000 घरों पर असर पड़ा है।"
    assert is_syndicated_copy(a, a + " ")
    assert not is_syndicated_copy(a, "Tonk Road closed near Durgapura flyover")


def test_lifecycle_arrows():
    assert lc.start_verification(lc.NEW).lifecycle == lc.VERIFYING
    assert lc.start_verification(lc.MONITORING).lifecycle == lc.VERIFYING
    assert lc.start_verification(lc.ACTIONABLE).lifecycle == lc.VERIFYING
    v = lc.after_verification(status="verified", blocking=False, contradictory=False, resolved=False)
    assert v.lifecycle == lc.VERIFIED
    m = lc.after_verification(status="partially_verified", blocking=False, contradictory=False, resolved=False)
    assert m.lifecycle == lc.MONITORING and not m.needs_review
    c = lc.after_verification(status="conflicting", blocking=True, contradictory=True, resolved=False)
    assert c.lifecycle == lc.MONITORING and c.needs_review and c.contradictory
    r = lc.after_verification(status="verified", blocking=False, contradictory=True, resolved=True)
    assert r.lifecycle == lc.RESOLVED and r.resolution_reason == "resolution_evidence"
    assert lc.after_recommendations(lc.VERIFIED).lifecycle == lc.ACTIONABLE


def test_expiry_and_stale():
    now = T0
    assert lc.expire_if_unsupported(lc.MONITORING, now - timedelta(hours=73), now, 72).lifecycle == lc.RESOLVED
    assert lc.expire_if_unsupported(lc.MONITORING, now - timedelta(hours=10), now, 72) is None
    assert lc.expire_if_unsupported(lc.ACTIONABLE, now - timedelta(hours=100), now, 72) is None
    assert lc.is_stale(now - timedelta(hours=13), now, 12) and not lc.is_stale(now - timedelta(hours=2), now, 12)


def test_illegal_transition_raises():
    with pytest.raises(lc.IllegalTransition):
        lc.after_recommendations(lc.MONITORING)


def test_restoration_matching():
    from app.scoring.matching import restoration_matches
    notice = item(kind="planned", locs=("jagatpura", "sitapura"), start=T0, end=T0 + timedelta(hours=4), url="n")
    assert restoration_matches(item(locs=("sitapura",), start=T0 + timedelta(minutes=30)), notice)
    assert not restoration_matches(item(locs=("amer",), start=T0 + timedelta(minutes=30)), notice)
    assert not restoration_matches(item(locs=("sitapura",), start=None), notice)              # undated restoration
    assert not restoration_matches(item(locs=("sitapura",), start=T0 - timedelta(days=3)), notice)  # before it began


def test_two_outlets_announcing_one_schedule_are_one_incident():
    from datetime import datetime, timedelta, timezone

    from app.scoring.matching import MatchItem, same_schedule
    ist = timezone(timedelta(hours=5, minutes=30))
    t = lambda h: datetime(2026, 10, 12, h, tzinfo=ist)  # noqa: E731
    a = MatchItem(category="electricity_outage", locality_ids={"vaishali-nagar", "gandhi-path"}, event_start=t(10),
                  event_end=t(18), kind="planned", notice_url="https://a.example/1")
    b = MatchItem(category="electricity_outage", locality_ids={"gandhi-path", "kanakpura"}, event_start=t(10),
                  event_end=t(18), kind="planned", notice_url="https://b.example/2")
    assert same_schedule(a, b)
    other_day = MatchItem(**{**b.__dict__, "event_start": t(10) + timedelta(days=1), "event_end": t(18) + timedelta(days=1)})
    assert not same_schedule(a, other_day)
    elsewhere = MatchItem(**{**b.__dict__, "locality_ids": {"sanganer"}})
    assert not same_schedule(a, elsewhere)


def test_planned_event_resolves_when_its_window_is_over_but_reported_does_not():
    from datetime import datetime, timedelta, timezone

    from app.scoring import lifecycle as lc
    ist = timezone(timedelta(hours=5, minutes=30))
    end = datetime(2026, 10, 11, 23, 59, tzinfo=ist)
    ch = lc.end_if_schedule_over(lc.MONITORING, "planned", end, end + timedelta(hours=11))
    assert ch.lifecycle == lc.RESOLVED and ch.resolution_reason == "schedule_ended"
    assert lc.end_if_schedule_over(lc.MONITORING, "planned", end, end + timedelta(hours=1)) is None   # grace
    assert lc.end_if_schedule_over(lc.ACTIONABLE, "reported", end, end + timedelta(days=2)) is None  # needs evidence


def test_unplaced_old_items_expire_instead_of_staying_new_forever():
    from datetime import datetime, timedelta, timezone

    from app.scoring import lifecycle as lc
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 11, 30, 17, tzinfo=ist)
    old_notice = lc.end_if_schedule_over(lc.NEW, "planned", datetime(2024, 1, 18, tzinfo=ist), now)
    assert old_notice.lifecycle == lc.RESOLVED and old_notice.resolution_reason == "schedule_ended"
    old_report = lc.expire_if_unsupported(lc.NEW, now - timedelta(days=5), now, 72)
    assert old_report.lifecycle == lc.RESOLVED and old_report.resolution_reason == "expired_unverified"
    assert lc.expire_if_unsupported(lc.NEW, now - timedelta(hours=3), now, 72) is None
