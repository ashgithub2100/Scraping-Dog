"""Snapshot the live data for sharing: python -m app.export_snapshot

Writes to data/live-snapshot/ at the repo root:
  civicpulse.db  - consistent copy of the live SQLite database (SQLite backup API, safe while the
                   collector is writing). Copy it to backend/civicpulse.db to run the app on this data.
  incidents.json - every incident per city with its areas, scores, sources and quotes (readable)
  summary.json   - per city: scans, open / total incidents, last scan time
Scraped page text is in the database (pagecache); the JSON keeps quotes only.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from sqlmodel import Session, select

from app.api import serialize as ser
from app.config import BACKEND_DIR, get_settings
from app.db.models import Incident, Scan
from app.db.session import get_engine
from app.services.city import all_cities, use_city

OUT = BACKEND_DIR.parent / "data" / "live-snapshot"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{get_settings().live_db_path}?mode=ro", uri=True)
    dst_path = OUT / "civicpulse.db"
    dst_path.unlink(missing_ok=True)
    dst = sqlite3.connect(dst_path)
    src.backup(dst)
    dst.execute("PRAGMA journal_mode=DELETE")  # one self-contained file, no -wal/-shm
    dst.execute("VACUUM")
    dst.close()
    src.close()

    cities = all_cities()
    by_city: dict[str, list] = defaultdict(list)
    summary: dict[str, dict] = {}
    with Session(get_engine("live")) as s:
        for slug in sorted({i.city for i in s.exec(select(Incident)).all()} | {x.city for x in s.exec(select(Scan)).all()}):
            with use_city(slug):
                incs = s.exec(select(Incident).where(Incident.city == slug).order_by(Incident.id)).all()
                for inc in incs:
                    d = ser.incident_detail(s, inc)
                    chain = d.pop("evidence_chain")
                    d["sources"] = [{k: x[k] for k in ("url", "domain", "title", "published_at", "stance", "quote",
                                                        "language", "source_class")} for x in chain["sources"]]
                    d["recommendations"] = chain["recommendations"]
                    by_city[slug].append(d)
                scans = s.exec(select(Scan).where(Scan.city == slug)).all()
                done = [x for x in scans if x.status in ("completed", "partial")]
                c = cities.get(slug)
                summary[slug] = {"city": c.name if c else slug, "state": c.state if c else None,
                                 "scans": len(scans), "finished_scans": len(done),
                                 "incidents": len(incs), "open": sum(1 for i in incs if i.lifecycle != "RESOLVED"),
                                 "last_scan_at": ser.iso(max((x.finished_at for x in done if x.finished_at), default=None))}
    (OUT / "incidents.json").write_text(json.dumps(by_city, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {OUT}: {sum(len(v) for v in by_city.values())} incidents, {len(summary)} cities")


if __name__ == "__main__":
    main()
