"""Source credibility classes, derived from the single sources.yaml list (review R7)."""
from __future__ import annotations

from app.config import sources_config
from app.services.scrapingdog import domain_of


def classify(url: str) -> tuple[str, float]:
    cfg = sources_config()
    weights = cfg["classes"]
    low = url.lower()
    for rule in cfg.get("url_contains", []):
        if rule["match"] in low:
            return rule["class"], weights[rule["class"]]
    domain = domain_of(url)
    for rule in cfg.get("domains", []):
        d = rule["domain"]
        if domain == d or domain.endswith("." + d):
            return rule["class"], weights[rule["class"]]
    for rule in cfg.get("domain_suffixes", []):
        if domain.endswith(rule["suffix"]):
            return rule["class"], weights[rule["class"]]
    return "unverified", weights["unverified"]


def search_hint_domains() -> list[str]:
    return [d["domain"] for d in sources_config().get("domains", []) if d.get("search_hint")]
