"""HTML/PDF/markdown -> plain text. trafilatura and pdfplumber are optional at import time."""
from __future__ import annotations

import html
import io
import re

MAX_CHARS = 12000


def _strip_tags(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    raw = html.unescape(raw)
    return re.sub(r"\s+", " ", raw).strip()


_PUBLISHED = [
    re.compile(r'"datePublished"\s*:\s*"([^"]+)"'),
    re.compile(r"""property=["']article:published_time["']\s+content=["']([^"']+)"""),
    re.compile(r"""content=["']([^"']+)["']\s+property=["']article:published_time"""),
    re.compile(r"""itemprop=["']datePublished["']\s+(?:content|datetime)=["']([^"']+)"""),
]


def html_published_at(raw: str) -> str | None:
    """The page's own publish time from its metadata (JSON-LD datePublished / article:published_time).
    Search engines rank old evergreen pages ("power cut today", 2017) for today's queries, and many
    article bodies carry no date, so this is the only reliable date for them."""
    from app.services.clock import parse_dt

    for pat in _PUBLISHED:
        m = pat.search(raw or "")
        if m:
            dt = parse_dt(m.group(1).strip().replace("Z", "+00:00"))
            if dt is not None:
                return dt.isoformat()
    return None


def html_to_text(raw: str) -> str:
    if not raw:
        return ""
    looks_html = "<html" in raw[:2000].lower() or "<body" in raw[:5000].lower() or "<div" in raw[:5000].lower()
    if not looks_html:
        return re.sub(r"[ \t]+", " ", raw).strip()[:MAX_CHARS]  # markdown or plain text already
    try:
        import trafilatura

        text = trafilatura.extract(raw, include_comments=False, include_tables=True)
        if text and len(text) > 200:
            return text[:MAX_CHARS]
    except Exception:  # noqa: BLE001 - extraction is best effort
        pass
    return _strip_tags(raw)[:MAX_CHARS]


def pdf_to_text(data: bytes) -> str:
    try:
        import pdfplumber

        parts: list[str] = []
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages[:10]:
                parts.append(page.extract_text() or "")
                if sum(len(p) for p in parts) > MAX_CHARS:
                    break
        return re.sub(r"[ \t]+", " ", "\n".join(parts)).strip()[:MAX_CHARS]
    except Exception:  # noqa: BLE001
        return ""


def is_pdf(url: str, content_type: str | None, data: bytes | None = None) -> bool:
    if content_type and "pdf" in content_type.lower():
        return True
    if url.lower().split("?")[0].endswith(".pdf"):
        return True
    return bool(data and data[:5] == b"%PDF-")
