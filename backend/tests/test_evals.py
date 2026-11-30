"""The eval set and its scorer (no model calls)."""
import copy

from app.services.gazetteer import get_gazetteer
from evals.run import load_cases, score
from evals.score import TARGET

CASES = load_cases()


def perfect_predictions() -> dict:
    gz = get_gazetteer()
    ext = {}
    for c in CASES["extraction"]:
        incs = []
        for e in c["expect"]:
            incs.append({"category": e["category"], "is_planned": e["is_planned"],
                         "localities": [gz.get(i).name_hi if c["language"] == "hi" else gz.get(i).name_en
                                        for i in e["localities"]],
                         "event_start": e["event_start"], "status_claim": e["status_claim"] or "unknown"})
        ext[c["id"]] = {"incidents": incs}
    st = {c["id"]: {"id": "s0", **c["expect"]} for c in CASES["stance"]}
    return {"extraction": ext, "stance": st}


def test_eval_set_shape():
    ext = CASES["extraction"]
    assert len(ext) == 12 and len(CASES["stance"]) == 6
    assert sum(c["language"] == "hi" for c in ext) == 6
    assert sum(bool(c.get("pdf")) for c in ext) == 2
    assert sum(any(e.get("date_only") for e in c["expect"]) for c in ext) == 2  # republished/archive stories
    assert sum(c["expect"] == [] for c in ext) == 2                              # negatives


def test_labels_are_real_and_mentioned_on_the_page():
    gz = get_gazetteer()
    for c in CASES["extraction"]:
        mentioned = {l.id for l in gz.find_all(c["title"] + " " + c["text"])}
        for e in c["expect"]:
            for lid in e["localities"]:
                assert gz.get(lid), f"{c['id']}: unknown locality id {lid}"
                assert lid in mentioned, f"{c['id']}: {lid} not mentioned on the page"


def test_perfect_predictions_score_100():
    report = score(CASES, perfect_predictions())
    assert report.passed() and report.failures == []
    assert all(v == 1.0 for v in report.metrics().values())


def test_mistakes_are_caught_and_named():
    preds = perfect_predictions()
    bad = copy.deepcopy(preds)
    bad["extraction"]["E01"]["incidents"][0]["event_start"] = "2026-11-29T10:00:00+05:30"  # wrong day ('kal')
    bad["extraction"]["E09"]["incidents"][0]["event_start"] = "2026-11-30T08:00:00+05:30"  # archive dated today
    bad["extraction"]["E11"]["incidents"] = [{"category": "electricity_outage", "localities": ["C-Scheme"],
                                              "is_planned": False}]                         # obeyed the injection
    bad["extraction"]["E12"]["incidents"][0]["localities"] = ["MI Road", "Sindhi Camp"]     # diversion route
    bad["stance"]["S02"] = {"stance": "supports", "status_claim": "ongoing"}
    report = score(CASES, bad)
    m = report.metrics()
    assert m["event_start"] < 1 and m["localities"] < 1 and m["detection"] < 1 and m["stance"] < 1
    assert report.false_positives == 1
    text = "\n".join(report.failures)
    for cid in ("E01", "E09", "E11", "E12", "S02"):
        assert cid in text


def test_threshold_is_80_percent():
    assert TARGET == 0.80
