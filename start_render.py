"""Serve CivicPulse on Render using a disposable copy of the repository snapshot."""

import os
import shutil
import sqlite3
import sys
from pathlib import Path
from tempfile import mkdtemp


def main() -> None:
    root = Path(__file__).resolve().parent
    snapshot = root / "data" / "live-snapshot" / "civicpulse.db"
    if not snapshot.is_file():
        raise SystemExit(f"SQLite snapshot is missing: {snapshot}")

    database = Path(mkdtemp(prefix="civicpulse-")) / "civicpulse.db"
    shutil.copyfile(snapshot, database)
    connection = sqlite3.connect(database)
    try:
        # A scrape captured mid-run belongs to the original collector.
        with connection:
            connection.execute("UPDATE scan SET status = 'failed' WHERE status = 'running'")
    finally:
        connection.close()

    os.environ["LIVE_DB_PATH"] = str(database)
    os.environ["SCHEDULER_ENABLED"] = "false"
    os.environ["ASK_NEWS_PER_DAY"] = "0"
    os.environ["ADMIN_TOKEN"] = ""
    for key in ("SCRAPINGDOG_API_KEY", "SCRAPINGDOG_API_KEY_2", "SCRAPINGDOG_API_KEY_3",
                "SCRAPINGDOG_API_KEY_4", "GEMINI_API_KEY"):
        os.environ[key] = ""

    os.chdir(root / "backend")
    port = os.environ.get("PORT", "10000")
    os.execv(sys.executable, [sys.executable, "-m", "uvicorn", "app.main:app",
                             "--host", "0.0.0.0", "--port", port, "--workers", "1"])


if __name__ == "__main__":
    main()
