"""Source credibility classes, derived from the single sources.yaml list (review R7)."""
from __future__ import annotations

from urllib.parse import urlparse

from app.config import sources_config
from app.services.scrapingdog import domain_of


def classify(url: str) -> tuple[str, float]:
    cfg = sources_config()
    weights = cfg["classes"]
    parsed = urlparse(url if "//" in url else "//" + url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path = (parsed.path or "/").lower()
    for rule in cfg.get("hosts", []):
        prefix = rule.get("path", "").lower().rstrip("/")
        if host == rule["host"] and (not prefix or path == prefix or path.startswith(prefix + "/")):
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
