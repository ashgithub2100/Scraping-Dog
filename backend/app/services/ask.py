"""Ask CivicPulse: answer only from stored incidents, citing incident IDs.

The LLM (when available) only turns the question into filters. If it is unavailable or the
demo replay has no recording for this question, a rule-based parser does it (review O5).
The answer text is always built by code from database rows.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from sqlmodel import Session, select

from app import prompts
from app.config import queries_config
from app.db.models import Incident, IncidentLocality, Source
from app.scoring.lifecycle import RESOLVED
from app.services import llm
from app.services.city import current
from app.services.budget import ScanBudget
from app.services.clock import Clock, from_db
from app.services.context import ScanContext
from app.services.gazetteer import get_gazetteer
from app.services.transport import ExternalCallError, ReplayMiss, Transport

EXTRA_KEYWORDS = {
    "electricity_outage": ["light", "current", "बत्ती", "लाइट", "power cut", "blackout"],
    "water_disruption": ["tap", "नल", "tanker", "टैंकर"],
    "road_closure": ["jam", "जाम", "route", "diversion", "closed road", "flyover"],
}
TOMORROW_WORDS = ["tomorrow", "कल", "next day", "planned", "scheduled", "शटडाउन"]
CATEGORY_LABEL = {"water_disruption": "water supply disruption", "electricity_outage": "electricity outage",
                  "road_closure": "road closure"}


def rule_parse(question: str) -> dict:
    q = question.lower()
    cat_scores: dict[str, int] = {}
    cfg = queries_config()["categories"]
    for cat, c in cfg.items():
        words = [k.lower() for k in c["keywords"]] + EXTRA_KEYWORDS.get(cat, [])
        cat_scores[cat] = sum(1 for w in words if w in q)
    best = max(cat_scores, key=cat_scores.get)
    category = best if cat_scores[best] > 0 else None
    localities = [l.id for l in get_gazetteer().find_all(question)]
    when = "tomorrow" if any(w in q for w in TOMORROW_WORDS) else "now"
    return {"category": category, "locality_ids": localities, "when": when, "parser": "rules"}


async def llm_parse(question: str, transport: Transport, clock: Clock) -> dict | None:
    ctx = ScanContext(mode="ask", transport=transport, clock=clock,
                      budget=ScanBudget(stage_credits={}, daily_left=0, llm_calls_max=1))
    try:
        data = await llm.generate_json(
            ctx, step="ask", system=prompts.ASK_SYSTEM, prompt=json.dumps({"QUESTION": question}, ensure_ascii=False),
            prompt_version=prompts.ASK_VERSION, meta={"question": question},
        )
    except (llm.LLMUnavailable, llm.LLMOutputError, ExternalCallError, ReplayMiss):
        return None
    if not isinstance(data, dict):
        return None
    gz = get_gazetteer()
    ids = []
    for name in data.get("localities") or []:
        loc = gz.resolve(name) or next(iter(gz.find_all(name)), None)
        if loc and loc.id not in ids:
            ids.append(loc.id)
    cat = data.get("category") if data.get("category") in CATEGORY_LABEL else None
    return {"category": cat, "locality_ids": ids, "when": data.get("when") or "now", "parser": "llm"}


def find_incidents(session: Session, filters: dict, now: datetime) -> list[Incident]:
    stmt = select(Incident).where(Incident.city == current().slug, Incident.lifecycle != RESOLVED,
                                  Incident.locality_id.is_not(None))
    if filters.get("category"):
        stmt = stmt.where(Incident.category == filters["category"])
    rows = session.exec(stmt).all()
    if filters.get("locality_ids"):
        wanted = set(filters["locality_ids"])
        keep = []
        for inc in rows:
            locs = set(session.exec(select(IncidentLocality.locality_id)
                                    .where(IncidentLocality.incident_id == inc.id)).all())
            if locs & wanted:
                keep.append(inc)
        rows = keep
    tomorrow = (now + timedelta(days=1)).date()
    if filters.get("when") == "tomorrow":
        rows = [i for i in rows if i.event_start and from_db(i.event_start).date() == tomorrow]
    elif filters.get("when") == "now":
        rows = [i for i in rows if not (i.kind == "planned" and i.event_start and from_db(i.event_start) > now)]
    return sorted(rows, key=lambda i: -(i.severity_score or 0))


def compose_answer(session: Session, incidents: list[Incident], filters: dict, now: datetime) -> dict:
    gz = get_gazetteer()
    where = ", ".join(gz.get(i).name_en for i in filters.get("locality_ids", []) if gz.get(i)) or current().name
    what = CATEGORY_LABEL.get(filters.get("category") or "", "civic disruption")
    as_of = now.strftime("%d %b %Y, %I:%M %p")
    if not incidents:
        return {"answer": f"No verified reports found for {what} in {where} as of {as_of}.", "citations": []}
    lines, cites = [], []
    for inc in incidents[:5]:
        status = inc.verification_status.replace("_", " ")
        extra = " Sources disagree; treat with caution." if inc.verification_status == "conflicting" else ""
        src = session.exec(select(Source).where(Source.incident_id == inc.id,
                                                Source.stance.in_(["origin", "supports"]))
                           .order_by(Source.weight.desc())).first()
        lines.append(f"{inc.id}: {inc.description} ({status}, verification {inc.verification_score}).{extra}")
        cites.append({"incident_id": inc.id, "source_url": src.url if src else None})
    head = f"As of {as_of}, {len(incidents)} matching report(s) for {what} in {where}:"
    return {"answer": head + "\n" + "\n".join(lines), "citations": cites}


# ---------------------------------------------------------------- latest coverage (Scrapingdog)
NEWS_TERM = {"electricity_outage": ("power cut", "बिजली कटौती"), "water_disruption": ("water supply", "पानी सप्लाई"),
             "road_closure": ("traffic diversion", "ट्रैफिक डायवर्जन")}
DEVANAGARI_RE = re.compile("[ऀ-ॿ]")


def coverage_query(question: str, filters: dict, city: str, city_hi: str) -> tuple[str, str]:
    """A Google News query for the question: city + area + category, last 7 days. Hindi if asked in Hindi."""
    lang = "hi" if DEVANAGARI_RE.search(question) else "en"
    gz = get_gazetteer()
    area = " ".join((gz.get(i).name_hi if lang == "hi" else gz.get(i).name_en)
                    for i in (filters.get("locality_ids") or [])[:2] if gz.get(i))
    term = NEWS_TERM.get(filters.get("category") or "")
    if term:
        words = term[1] if lang == "hi" else term[0]
    else:
        words = "बिजली पानी सड़क" if lang == "hi" else "power cut water supply road"
    city_word = city_hi if lang == "hi" else city
    return " ".join(x for x in [city_word, area, words, "when:7d"] if x), lang


async def latest_coverage(session: Session, question: str, filters: dict, clock: Clock) -> dict:
    """Fresh Google News results (Scrapingdog) for the question, shown BELOW the evidence-based answer and
    labeled unverified. 5 credits, written to the credit ledger (so it counts against the daily cap) and
    limited to ask_news_per_day lookups."""
    from app.agents.orchestrator import daily_credit_cap, daily_credits_used
    from app.config import get_settings, scoring_config
    from app.db.models import CreditLedger
    from app.services import scrapingdog
    from app.services.transport import LiveTransport

    s = get_settings()
    out = {"label": "Latest news coverage. Not verified by CivicPulse.", "query": None, "items": [], "skipped": None}
    if not s.scrapingdog_api_key or s.ask_news_per_day <= 0:
        out["skipped"] = "news lookup disabled"
        return out
    day = clock.today_str()
    asks_today = session.exec(select(CreditLedger).where(CreditLedger.day == day, CreditLedger.stage == "ask")).all()
    daily_left = daily_credit_cap() - daily_credits_used(session, day)
    if len(asks_today) >= s.ask_news_per_day or daily_left < scrapingdog.NEWS_CREDITS:
        out["skipped"] = "daily news lookup limit reached"
        return out
    query, lang = coverage_query(question, filters, current().name, current().name_hi)
    out["query"] = query
    ctx = ScanContext(mode="ask", transport=LiveTransport(), clock=clock,
                      budget=ScanBudget(stage_credits={"ask": scrapingdog.NEWS_CREDITS}, daily_left=daily_left,
                                        llm_calls_max=0))
    try:
        items = await scrapingdog.news(ctx, query, stage="ask", language=lang)
    except (ExternalCallError, ReplayMiss) as exc:
        out["skipped"] = f"news lookup failed: {str(exc)[:120]}"
        return out
    session.add(CreditLedger(day=day, scan_id=0, stage="ask", credits=scrapingdog.NEWS_CREDITS, mode="live"))
    session.commit()
    city_words = [current().name.lower(), current().name_hi]

    def local(r: dict) -> bool:
        return any(w and w in (r.get("title") or "").lower() for w in city_words)

    ranked = sorted([r for r in items if local(r)] or items, key=lambda r: str(r.get("date") or ""), reverse=True)
    out["items"] = [{"title": r["title"], "url": r["url"], "date": r.get("date"), "outlet": r.get("outlet") or r["domain"]}
                    for r in ranked[:5]]
    return out
