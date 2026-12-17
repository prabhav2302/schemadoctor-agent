"""Thin, traced access layer over the target database (SQLite toy DB)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from schemadoctor.config import get_settings
from schemadoctor.observability import get_tracer

_tracer = get_tracer(__name__)


class TargetDatabaseNotFound(FileNotFoundError):
    pass


def target_db_path() -> Path:
    path = Path(get_settings().target_db_path)
    if not path.exists():
        raise TargetDatabaseNotFound(
            f"Target database '{path}' does not exist. Run `make seed` "
            "(python -m data.seed_toy_db) to create the synthetic shop database."
        )
    return path


@contextmanager
def connect(readonly: bool = True) -> Iterator[sqlite3.Connection]:
    """Yield a connection; read-only by default so inspection tools cannot mutate."""
    path = target_db_path()
    uri = f"file:{path}?mode={'ro' if readonly else 'rw'}"
    with _tracer.start_as_current_span("db.connect") as span:
        span.set_attribute("db.system", "sqlite")
        span.set_attribute("db.readonly", readonly)
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r["name"] for r in rows]


def row_count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f'SELECT COUNT(*) AS n FROM "{table}"').fetchone()["n"])


def is_identifier(name: str) -> bool:
    return name.replace("_", "").isalnum() and not name[0].isdigit()
