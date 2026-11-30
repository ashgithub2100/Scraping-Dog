"""Action Recommendation Agent.

Precautions come from a fixed library (no source needed). Confirmed instructions come from the
LLM and must cite an evidence URL; a code guard drops any instruction whose URL is not in the
evidence, or that contains a phone number or time not present in that source's text.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from app import prompts
from app.services import llm
from app.services.budget import BudgetExceeded
from app.services.context import ScanContext
from app.services.transport import ExternalCallError, ReplayMiss, sha

PRECAUTIONS: dict[str, list[tuple[str, str, str]]] = {
    "water_disruption": [
        ("residents", "Check the latest official water department notice for your area", "Confirms the affected area and current status"),
        ("residents", "Store drinking water while the interruption lasts", "Reduces hardship during a confirmed interruption"),
        ("residents", "Use the official complaint channel if supply does not return", "Gets the issue logged with the authority"),
    ],
    "electricity_outage": [
        ("residents", "Check the electricity provider's outage or maintenance notice", "Confirms the affected area and expected restoration"),
        ("residents", "Stay away from fallen or damaged electrical wires", "Damaged lines can be live"),
        ("residents", "Unplug sensitive electronics until supply is stable", "Protects equipment from surges when power returns"),
    ],
    "road_closure": [
        ("commuters", "Check the latest traffic police advisory before travelling", "Closures and diversions can change during the day"),
        ("commuters", "Avoid the confirmed closed stretch", "Saves time and keeps diversion routes clear"),
        ("commuters", "Check live navigation before you leave", "Shows current congestion on diversion routes"),
    ],
}

PHONE_RE = re.compile(r"(?:\+?\d[\d\s\-]{7,}\d)")
TIME_RE = re.compile(r"\b\d{1,2}(?::\d{2})?\s?(?:am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b", re.I)


@dataclass
class Rec:
    audience: str
    action: str
    reason: str
    type: str  # precaution | instruction
    source_url: str | None


def _norm_time(t: str) -> str:
    return re.sub(r"[\s.]", "", t.lower())


def guard_instruction(item: dict, evidence_text: dict[str, str]) -> tuple[bool, str]:
    url = item.get("source_url")
    if not url or url not in evidence_text:
        return False, "cites a URL that is not in the evidence"
    text = evidence_text[url]
    blob = f"{item.get('action', '')} {item.get('reason', '')}"
    digits_in_source = re.sub(r"\D", "", text)
    for phone in PHONE_RE.findall(blob):
        if re.sub(r"\D", "", phone) not in digits_in_source:
            return False, f"phone number {phone.strip()} not in source"
    src_times = {_norm_time(t) for t in TIME_RE.findall(text)}
    for t in TIME_RE.findall(blob):
        if _norm_time(t) not in src_times:
            return False, f"time '{t}' not in source"
    return True, "ok"


async def recommend(
    ctx: ScanContext,
    *,
    incident_id: str,
    key: str,
    category: str,
    facts: dict,
    evidence: list[dict],  # [{url, quote, text}]
) -> list[Rec]:
    recs = [Rec(a, act, why, "precaution", None) for a, act, why in PRECAUTIONS.get(category, [])]
    if not evidence:
        return recs
    ev_for_llm = [{"url": e["url"], "quote": e["quote"], "excerpt": e["text"][:1200]} for e in evidence]
    user = json.dumps({"INCIDENT": facts, "EVIDENCE": ev_for_llm}, ensure_ascii=False)
    input_hash = sha(json.dumps(facts, sort_keys=True, ensure_ascii=False) + "|" +
                     "|".join(sorted(e["url"] + ":" + sha(e["text"]) for e in evidence)))
    try:
        data = await llm.generate_json(
            ctx, step="recommend", system=prompts.RECOMMEND_SYSTEM, prompt=user, input_hash=input_hash,
            prompt_version=prompts.RECOMMEND_VERSION, meta={"key": key},
        )
    except (llm.LLMOutputError, llm.LLMUnavailable, ExternalCallError, ReplayMiss, BudgetExceeded) as exc:
        ctx.bump("llm_skipped")
        await ctx.emit("recommendation", "instructions_skipped", {"incident_id": incident_id, "error": str(exc)[:200]})
        return recs

    texts = {e["url"]: e["text"] for e in evidence}
    for item in (data or {}).get("instructions", []):
        ok, why = guard_instruction(item, texts)
        if not ok:
            await ctx.emit("recommendation", "instruction_dropped", {"incident_id": incident_id, "reason": why,
                                                                    "action": str(item.get("action"))[:200]})
            continue
        recs.insert(0, Rec(item.get("audience") or "residents", item["action"], item.get("reason") or "",
                           "instruction", item["source_url"]))
    return recs
