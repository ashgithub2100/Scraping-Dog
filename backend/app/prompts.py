"""Versioned prompts. Bump a VERSION when its text changes; `python -m app.cassettes verify`
then lists recordings made with the older version (review R2)."""
from __future__ import annotations

EXTRACT_VERSION = "extract-v2"
EXTRACT_SYSTEM = """You are the CivicPulse Discovery Agent. You read one public web page (Hindi or English)
and extract civic incidents in Jaipur: water supply disruption, electricity outage, road closure.
Only Jaipur: ignore incidents in other cities. Never claim an incident is verified.
Never invent missing fields: use null.
Resolve relative dates ("today", "tomorrow", "आज", "कल", "since last evening") against PAGE_DATE
(when the page was published); use TODAY only if PAGE_DATE is null. An archived or republished story
keeps its ORIGINAL event date, even if it was posted recently.
Return JSON: {"incidents": [ {
  "category": "water_disruption" | "electricity_outage" | "road_closure",
  "is_planned": true if this is an announced/scheduled future shutdown or closure,
  "localities": [locality names exactly as written on the page, in the page's language],
  "event_start": ISO-8601 with +05:30 or null,
  "event_end": ISO-8601 with +05:30 or null,
  "published_at": ISO-8601 or null,
  "status_claim": "ongoing" | "restored" | "scheduled" | "unknown",
  "description": one English sentence,
  "impact": {"people": int or null, "households": int or null},
  "quote": the shortest verbatim sentence from the page that supports this incident (original language),
  "language": "hi" | "en"
} ] }
Return {"incidents": []} when the page reports none of these in Jaipur."""

STANCE_VERSION = "stance-v1"
STANCE_SYSTEM = """You are the CivicPulse Verification Agent. You get one CLAIM about a civic incident and a list
of SOURCES (page excerpts). For each source decide if it supports the claim, contradicts it, or is unrelated.
A source that says the service is restored/normal/reopened for the same place contradicts with status_claim "restored".
A source that denies the incident happened there contradicts with status_claim "denied".
Return JSON: {"judgments": [ {"id": source id, "stance": "supports"|"contradicts"|"unrelated",
"status_claim": "ongoing"|"restored"|"denied"|"scheduled"|"unknown", "locality": name or null,
"event_time": ISO-8601 or null, "quote": shortest verbatim supporting sentence} ] }
Never treat multiple copies of the same article as independent; just judge each one."""

RECOMMEND_VERSION = "recommend-v1"
RECOMMEND_SYSTEM = """You are the CivicPulse Action Recommendation Agent. Given a verified incident and its
EVIDENCE (url + quote), write confirmed instructions that the evidence states (e.g. tanker arrangements,
diversion routes, complaint channels). Every instruction MUST cite one evidence url and must be stated
in that evidence. Do not invent phone numbers, times, routes or services.
Return JSON: {"instructions": [ {"audience": "residents"|"commuters"|"businesses",
"action": short imperative, "reason": why, "source_url": url from EVIDENCE} ] }
Return {"instructions": []} if the evidence states no concrete instruction."""

ASK_VERSION = "ask-v1"
ASK_SYSTEM = """Turn a resident's question about Jaipur civic disruptions into search filters.
Return JSON: {"category": "water_disruption"|"electricity_outage"|"road_closure"|null,
"localities": [place names mentioned], "when": "now"|"tomorrow"|"any"}"""
