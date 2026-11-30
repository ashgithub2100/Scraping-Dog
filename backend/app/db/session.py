"""Two SQLite databases: live (civicpulse.db) and demo (civicpulse_demo.db, rebuilt per demo scan, O4)."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings
from app.db import models  # noqa: F401  (register tables)

_engines: dict[str, Engine] = {}


def _make_engine(path: str) -> Engine:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):  # WAL + busy timeout (R4)
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    SQLModel.metadata.create_all(engine)
    add_missing_columns(engine)
    return engine


def add_missing_columns(engine: Engine) -> list[str]:
    """create_all never alters an existing table. The live database outlives code changes, so add any
    new column (all new columns are nullable or have a default) instead of breaking every read."""
    added = []
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = col.type.compile(dialect=engine.dialect)
                default = col.default.arg if col.default is not None and not callable(col.default.arg) else None
                if isinstance(default, bool):
                    default = int(default)
                tail = f" DEFAULT {default!r}" if isinstance(default, (int, float, str)) else ""
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl}{tail}'))
                added.append(f"{table.name}.{col.name}")
    return added


def db_key(mode: str) -> str:
    return "demo" if mode == "demo" else "live"


def get_engine(mode: str) -> Engine:
    key = db_key(mode)
    if key not in _engines:
        settings = get_settings()
        _engines[key] = _make_engine(settings.demo_db_path if key == "demo" else settings.live_db_path)
    return _engines[key]


def set_engine(mode: str, engine: Engine) -> None:
    """Tests inject in-memory/tmp engines."""
    _engines[db_key(mode)] = engine


def make_engine_at(path: str) -> Engine:
    return _make_engine(path)


@contextmanager
def session_scope(mode: str) -> Iterator[Session]:
    with Session(get_engine(mode), expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def reset_database(mode: str) -> None:
    engine = get_engine(mode)
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
