"""Cassette tools.

    python -m app.cassettes verify [scenario]   # list LLM entries recorded with an older prompt version
    python -m app.cassettes list                # scenarios and entry counts
"""
from __future__ import annotations

import sys
from collections import Counter

from app import prompts
from app.config import CASSETTE_DIR
from app.services.transport import CassetteStore

CURRENT = {
    "extract": prompts.EXTRACT_VERSION,
    "stance": prompts.STANCE_VERSION,
    "recommend": prompts.RECOMMEND_VERSION,
    "ask": prompts.ASK_VERSION,
}


def stale_entries(store: CassetteStore) -> list[tuple[str, str, str, str]]:
    out = []
    for key, e in store.entries.items():
        if e["service"] != "llm":
            continue
        want = CURRENT.get(e["op"])
        if want and e.get("prompt_version") != want:
            out.append((key, e["op"], e.get("prompt_version") or "?", want))
    return out


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        for d in sorted(p for p in CASSETTE_DIR.iterdir() if p.is_dir()) if CASSETTE_DIR.exists() else []:
            store = CassetteStore(d.name)
            counts = Counter(e["service"] for e in store.entries.values())
            print(f"{d.name}: {dict(counts)} recorded_at={store.recorded_at} synthetic={store.meta.get('synthetic')}")
        return 0
    if cmd == "verify":
        names = sys.argv[2:] or [d.name for d in CASSETTE_DIR.iterdir() if d.is_dir()]
        bad = 0
        for name in names:
            stale = stale_entries(CassetteStore(name))
            for key, op, have, want in stale:
                print(f"{name}: {op} {key} recorded with {have}, current {want}")
            bad += len(stale)
            if not stale:
                print(f"{name}: all LLM entries match current prompt versions")
        return 1 if bad else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
