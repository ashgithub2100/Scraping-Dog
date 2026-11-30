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
os.environ["GEMINI_API_KEY"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()


@pytest.fixture
def anyio_backend():
    return "asyncio"
