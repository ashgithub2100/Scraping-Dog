from app.services.validate import ExtractedIncident, StanceJudgment, quote_in_text, relevant_excerpt, validate_items


def test_invalid_extraction_items_are_dropped():
    items = [
        {"category": "electricity_outage", "localities": ["Amer"], "event_start": "2026-11-30T09:00:00+05:30"},
        {"category": "earthquake", "localities": ["Amer"]},                               # bad category
        {"category": "road_closure", "event_start": "next tuesday-ish"},                  # unparseable time
        "not a dict",
        {"category": "water_disruption", "status_claim": "", "event_start": "", "impact": None},  # blanks ok
    ]
    good, errors = validate_items(ExtractedIncident, items)
    assert [g.category for g in good] == ["electricity_outage", "water_disruption"]
    assert len(errors) == 3
    assert good[1].event_start is None and good[1].status_claim == "unknown"


def test_stance_v1_locality_shape_is_accepted():
    good, errors = validate_items(StanceJudgment, [{"id": "s0", "stance": "contradicts", "locality": "Sitapura"},
                                                   {"id": "s1", "stance": "maybe"}])
    assert good[0].localities == ["Sitapura"] and len(errors) == 1


def test_quote_must_appear_in_retrieved_text():
    text = "वैशाली नगर में सुबह 6 बजे से   बिजली गुल है। फीडर में खराबी।"
    assert quote_in_text("वैशाली नगर में सुबह 6 बजे से बिजली गुल है।", text)
    assert not quote_in_text("Power restored in Vaishali Nagar at 2 pm.", text)
    assert not quote_in_text("", text)


def test_long_page_keeps_the_relevant_section():
    filler = "Lorem cricket score update. " * 1000           # ~28k chars of noise
    notice = "Water supply shutdown in Bani Park on 3 December from 6 am."
    text = filler + notice + filler
    out = relevant_excerpt(text, ["water", "Bani Park"], limit=12000)
    assert notice in out and len(out) <= 12000 + 10
    assert relevant_excerpt("short page", ["x"]) == "short page"
