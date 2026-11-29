"""SQLite engine and session helpers. SQLite is the source of truth."""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Iterator

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from . import config
from . import models  # noqa: F401  (registers tables)


@lru_cache
def engine(path: str | None = None) -> Engine:
    db_path = Path(path) if path else config.DB_PATH
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False, "timeout": 60})

    @event.listens_for(eng, "connect")
    def _pragmas(dbapi_conn, _):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=60000")  # pipeline, bot and app write concurrently
        cur.close()

    return eng


_migrated: set[str] = set()


def _add_missing_columns(eng: Engine) -> None:
    """Tiny forward-only migration: add columns that exist in the models but not in the DB."""
    from sqlalchemy import inspect, text
    insp = inspect(eng)
    with eng.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    ddl = col.type.compile(dialect=eng.dialect)
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl}'))


def init_db(path: str | None = None) -> Engine:
    eng = engine(path)
    key = str(eng.url)
    if key not in _migrated:
        SQLModel.metadata.create_all(eng)
        _add_missing_columns(eng)
        _migrated.add(key)
    return eng


@contextmanager
def session(path: str | None = None) -> Iterator[Session]:
    with Session(init_db(path), expire_on_commit=False) as s:
        yield s
