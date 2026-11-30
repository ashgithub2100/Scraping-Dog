"""Run the prompt eval against the real model.

    python -m evals.run                        # call Gemini, score, save evals/results/run-<time>.json
    python -m evals.run --from <results>.json  # rescore saved predictions, no API calls
    python -m evals.run --only E05,S02         # subset (unknown ids are rejected)

Uses the production prompt builders (Discovery.extract_prompt, Verification.stance_prompt) and the
production LLM client, so a pass here means the shipped prompts work. Target: every metric >= 80%,
at least one case scored, and no incomplete case (failed call or missing prediction).
Exit code: 0 pass, 1 below target or incomplete, 2 cannot run (bad arguments, GEMINI_API_KEY missing).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

import yaml

from app import prompts
from app.agents.discovery import extract_prompt
from app.agents.verification import stance_prompt
from app.config import get_settings
from app.services import llm
from app.services.budget import ScanBudget
from app.services.clock import Clock
from app.services.context import ScanContext
from app.services.transport import LiveTransport
from evals.score import TARGET, Report, score_extraction, score_stance, stance_sources

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"


def load_cases() -> dict:
    with open(EVAL_DIR / "cases.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def all_ids(cases: dict) -> set[str]:
    return {c["id"] for c in cases["extraction"]} | {c["id"] for c in cases["stance"]}


def check_only(cases: dict, only: set[str] | None) -> str | None:
    if only is None:
        return None
    unknown = sorted(only - all_ids(cases))
    if unknown:
        return f"unknown case id(s): {', '.join(unknown)}"
    return None


async def predict(cases: dict, only: set[str] | None) -> dict:
    ctx = ScanContext(mode="eval", transport=LiveTransport(), clock=Clock(cases["today"] + "T12:00:00+05:30"),
                      budget=ScanBudget(stage_credits={}, daily_left=0, llm_calls_max=1000, enforce=False))
    out: dict = {"extraction": {}, "stance": {}}

    async def one_extract(c: dict) -> None:
        user = extract_prompt(c["url"], c["title"], " ".join(c["text"].split()), c.get("page_date"))
        try:
            data = await llm.generate_json(ctx, step="extract", system=prompts.EXTRACT_SYSTEM, prompt=user,
                                           prompt_version=prompts.EXTRACT_VERSION)
            out["extraction"][c["id"]] = {"incidents": (data or {}).get("incidents", [])}
        except Exception as exc:  # noqa: BLE001 - recorded as an incomplete case, never a silent pass
            out["extraction"][c["id"]] = {"incidents": [], "error": f"{exc.__class__.__name__}: {exc}"}

    async def one_stance(c: dict) -> None:
        user = stance_prompt(c["claim"], [{"id": sid, "url": f"https://eval.example/{c['id']}/{sid}", "excerpt": text}
                                          for sid, text, _ in stance_sources(c)])
        try:
            data = await llm.generate_json(ctx, step="stance", system=prompts.STANCE_SYSTEM, prompt=user,
                                           prompt_version=prompts.STANCE_VERSION)
            out["stance"][c["id"]] = {"judgments": (data or {}).get("judgments", [])}
        except Exception as exc:  # noqa: BLE001
            out["stance"][c["id"]] = {"judgments": [], "error": f"{exc.__class__.__name__}: {exc}"}

    tasks = [one_extract(c) for c in cases["extraction"] if not only or c["id"] in only]
    tasks += [one_stance(c) for c in cases["stance"] if not only or c["id"] in only]
    await asyncio.gather(*tasks)
    return out


def score(cases: dict, predictions: dict, only: set[str] | None = None) -> Report:
    report = Report()
    for c in cases["extraction"]:
        if only and c["id"] not in only:
            continue
        got = predictions.get("extraction", {}).get(c["id"])
        if got is None:
            report.incomplete.append(f"{c['id']}: no prediction")
            continue
        if got.get("error"):
            report.incomplete.append(f"{c['id']}: call failed: {got['error'][:160]}")
            continue
        score_extraction(report, c, [i for i in got.get("incidents", []) if isinstance(i, dict)])
    for c in cases["stance"]:
        if only and c["id"] not in only:
            continue
        got = predictions.get("stance", {}).get(c["id"])
        if got is None:
            report.incomplete.append(f"{c['id']}: no prediction")
            continue
        if got.get("error"):
            report.incomplete.append(f"{c['id']}: call failed: {got['error'][:160]}")
            continue
        score_stance(report, c, got.get("judgments"))
    return report


def print_report(report: Report) -> None:
    print(f"{'metric':<16}{'score':>8}   target {TARGET:.0%}")
    for name, value in report.metrics().items():
        if value is None:
            print(f"{name:<16}{'n/a':>8}")
        else:
            flag = "ok" if value >= TARGET else "BELOW"
            print(f"{name:<16}{value:>8.0%}   {flag}")
    agree = report.count_agreement.rate
    print(f"cases scored: {report.cases_scored}   false positives: {report.false_positives}   missed: {report.missed}"
          + (f"   count agreement: {agree:.0%}" if agree is not None else ""))
    if report.incomplete:
        print("\nincomplete (run cannot pass):")
        for f in report.incomplete:
            print("  " + f)
    if report.failures:
        print("\nfailures:")
        for f in report.failures:
            print("  " + f)
    if report.cases_scored == 0:
        print("\nno case was scored")
    print("\nRESULT:", "PASS" if report.passed() else ("INCOMPLETE" if report.incomplete or not report.cases_scored
                                                        else "BELOW TARGET"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="from_file")
    ap.add_argument("--only")
    args = ap.parse_args(argv)
    only = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None
    cases = load_cases()
    problem = check_only(cases, only)
    if problem:
        print(problem)
        return 2

    if args.from_file:
        saved = json.loads(Path(args.from_file).read_text(encoding="utf-8"))
        predictions = saved["predictions"]
    else:
        if not get_settings().gemini_api_key:
            print("GEMINI_API_KEY is not set in backend/.env; cannot call the model. "
                  "Rescore a saved run with --from evals/results/<file>.json")
            return 2
        predictions = asyncio.run(predict(cases, only))
        RESULTS_DIR.mkdir(exist_ok=True)
        out = RESULTS_DIR / f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        out.write_text(json.dumps({
            "model": get_settings().gemini_model,
            "prompt_versions": {"extract": prompts.EXTRACT_VERSION, "stance": prompts.STANCE_VERSION},
            "predictions": predictions,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"saved predictions to {out}")

    report = score(cases, predictions, only)
    print_report(report)
    return 0 if report.passed() else 1


if __name__ == "__main__":
    sys.exit(main())
