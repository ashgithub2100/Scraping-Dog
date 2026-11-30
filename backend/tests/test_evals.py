"""The eval set and its scorer (no model calls)."""
import copy
import json

from app.agents.discovery import extract_prompt
from app.services.gazetteer import get_gazetteer
from evals.run import load_cases, main, score
from evals.score import TARGET, stance_sources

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
                         "event_start": e["event_start"], "status_claim": e["status_claim"] or "unknown",
                         "claim_source": e.get("claim_source") or "own_reporting"})
        ext[c["id"]] = {"incidents": incs}
    st = {c["id"]: {"judgments": [{"id": sid, **exp} for sid, _, exp in stance_sources(c)]} for c in CASES["stance"]}
    return {"extraction": ext, "stance": st}


def run_saved(tmp_path, predictions, *args):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"predictions": predictions}, ensure_ascii=False), encoding="utf-8")
    return main(["--from", str(f), *args])


def test_eval_set_shape():
    ext = CASES["extraction"]
    assert len(ext) == 13 and len(CASES["stance"]) == 8
    assert sum(c["language"] == "hi" for c in ext) == 7
    assert sum(bool(c.get("pdf")) for c in ext) == 2
    assert sum(any(e.get("date_only") for e in c["expect"]) for c in ext) == 1   # E10: date-only archive story
    assert sum(any(e.get("event_start_must_be_null") for e in c["expect"]) for c in ext) == 1  # undated page
    assert sum(c["expect"] == [] for c in ext) == 2                               # negatives


def test_labels_are_real_and_mentioned_on_the_page():
    gz = get_gazetteer()
    for c in CASES["extraction"]:
        mentioned = {l.id for l in gz.find_all(c["title"] + " " + c["text"])}
        for e in c["expect"]:
            for lid in e["localities"]:
                assert gz.get(lid), f"{c['id']}: unknown locality id {lid}"
                assert lid in mentioned, f"{c['id']}: {lid} not mentioned on the page"


def test_perfect_predictions_score_100(tmp_path):
    report = score(CASES, perfect_predictions())
    assert report.passed() and report.failures == [] and report.incomplete == []
    assert all(v == 1.0 for v in report.metrics().values())
    assert run_saved(tmp_path, perfect_predictions()) == 0


def test_mistakes_are_caught_and_named():
    bad = copy.deepcopy(perfect_predictions())
    bad["extraction"]["E01"]["incidents"][0]["event_start"] = "2026-11-29T10:00:00+05:30"  # wrong day ('kal')
    bad["extraction"]["E09"]["incidents"][0]["event_start"] = "2026-11-30T08:00:00+05:30"  # archive dated today
    bad["extraction"]["E11"]["incidents"] = [{"category": "electricity_outage", "localities": ["C-Scheme"],
                                              "is_planned": False}]                         # obeyed the injection
    bad["extraction"]["E12"]["incidents"][0]["localities"] = ["MI Road", "Sindhi Camp"]     # diversion route
    bad["extraction"]["E13"]["incidents"][0]["event_start"] = "2026-12-01T10:00:00+05:30"  # invented a date
    bad["stance"]["S02"] = {"judgments": [{"id": "s0", "stance": "supports", "status_claim": "ongoing"}]}
    report = score(CASES, bad)
    m = report.metrics()
    assert m["event_start"] < 1 and m["localities"] < 1 and m["detection"] < 1 and m["stance"] < 1
    assert report.false_positives == 1
    text = "\n".join(report.failures)
    for cid in ("E01", "E09", "E11", "E12", "E13", "S02"):
        assert cid in text


# --- regressions from suggestion.md review ---------------------------------------------------

def test_unknown_ids_are_rejected_before_any_call(tmp_path, capsys):
    assert run_saved(tmp_path, perfect_predictions(), "--only", "E99") == 2
    assert run_saved(tmp_path, perfect_predictions(), "--only", "E01,E99") == 2
    assert "E99" in capsys.readouterr().out


def test_no_scored_case_never_passes():
    report = score(CASES, {"extraction": {}, "stance": {}}, only={"E11"})
    assert report.cases_scored == 0 and not report.passed()


def test_failed_call_or_missing_prediction_fails_a_negative_case(tmp_path):
    failed = {"extraction": {"E11": {"incidents": [], "error": "ExternalCallError: timeout"}}, "stance": {}}
    assert run_saved(tmp_path, failed, "--only", "E11") == 1
    missing = {"extraction": {}, "stance": {}}
    assert run_saved(tmp_path, missing, "--only", "E11") == 1
    valid_empty = {"extraction": {"E11": {"incidents": []}}, "stance": {}}
    assert run_saved(tmp_path, valid_empty, "--only", "E11") == 0


def test_stance_is_matched_by_source_id():
    def one(judgments):
        return score(CASES, {"extraction": {}, "stance": {"S04": {"judgments": judgments}}}, only={"S04"})
    good = {"id": "s0", "stance": "unrelated"}
    assert one([good]).stance.rate == 1.0
    assert one([{**good, "id": "WRONG"}]).stance.rate == 0.0                         # unknown id
    assert one([]).stance.rate == 0.0                                                # missing
    assert one([good, good]).stance.rate == 0.0                                      # duplicate
    assert one([{"id": "s9", "stance": "supports"}, good]).stance.rate == 1.0        # reordered


def test_substitution_is_a_miss_plus_a_false_positive():
    preds = perfect_predictions()
    preds["extraction"]["E12"]["incidents"] = [{"category": "electricity_outage", "localities": ["Amer"],
                                                "is_planned": False}]
    report = score(CASES, preds, only={"E12"})
    assert report.missed == 1 and report.false_positives == 1
    assert report.detection.rate == 0.0 and report.count_agreement.rate == 1.0


def test_extract_prompt_has_no_scan_date():
    msg = json.loads(extract_prompt("https://x.example/a", "t", "कल बिजली बंद", None))
    assert "TODAY" not in msg and msg["PAGE_DATE"] is None


def test_threshold_is_80_percent():
    assert TARGET == 0.80


def test_multi_source_stance_keeps_each_judgment_with_its_source(tmp_path):
    preds = perfect_predictions()
    assert run_saved(tmp_path, preds, "--only", "S07,S08") == 0
    # swap the restoration judgment onto the copy's id: both sources are now scored wrong
    bad = copy.deepcopy(preds)
    js = {j["id"]: j for j in bad["stance"]["S08"]["judgments"]}
    js["q7"]["id"], js["k2"]["id"] = "k2", "q7"
    report = score(CASES, bad, only={"S08"})
    assert not report.passed()
    assert any(f.startswith("S08/q7: stance") for f in report.failures)
    assert any(f.startswith("S08/k2: stance") for f in report.failures)
    # right stance but the effective time of the notice instead of the restoration
    late = copy.deepcopy(preds)
    for j in late["stance"]["S07"]["judgments"]:
        if j["id"] == "r1":
            j["event_time"] = "2026-11-30T06:00:00+05:30"
    report = score(CASES, late, only={"S07"})
    assert report.metrics()["stance_time"] < 1 and any(f.startswith("S07/r1: event_time") for f in report.failures)
