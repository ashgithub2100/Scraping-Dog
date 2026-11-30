import os
import sys
import tempfile
from pathlib import Path

# Isolated databases and deterministic settings BEFORE the app is imported.
_TMP = Path(tempfile.mkdtemp(prefix="civicpulse-test-"))
os.environ["DEMO_DB_PATH"] = str(_TMP / "demo.db")
os.environ["LIVE_DB_PATH"] = str(_TMP / "live.db")
os.environ["ADMIN_TOKEN"] = "test-token"
os.environ["DEMO_STEP_DELAY_MS"] = "0"
os.environ["CIVICPULSE_MODE"] = "demo"
os.environ["DEMO_SCENARIO"] = "jaipur-synthetic"  # golden tests pin their scenario; test_real_demo overrides
os.environ["SCRAPINGDOG_API_KEY"] = ""
for _k in ("SCRAPINGDOG_API_KEY_2", "SCRAPINGDOG_API_KEY_3", "SCRAPINGDOG_API_KEY_4"):
    os.environ[_k] = ""  # tests never use real keys
os.environ["GEMINI_API_KEY"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()


@pytest.fixture
def anyio_backend():
    return "asyncio"

# Recorded scenarios have no News / X / Maps calls; keep those APIs off in tests and keep Maps places
# out of the real data folder.
os.environ.setdefault("SCRAPINGDOG_NEWS_ENABLED", "false")
os.environ.setdefault("SCRAPINGDOG_X_ENABLED", "false")
os.environ.setdefault("MAPS_LOOKUPS_PER_SCAN", "0")
from app.services import gazetteer as _gz  # noqa: E402

_gz.PLACES_FILE = _TMP / "places_from_maps.json"
get_settings.cache_clear()
