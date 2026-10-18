"""Async engine with SQLite pragmas and explicit BEGIN modes."""

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

BEGIN_OPTION: Final = "threadhaven_begin"
WRITE: Final[Mapping[str, str]] = MappingProxyType({BEGIN_OPTION: "IMMEDIATE"})
# Execution options for a write unit of work; scoped_session(..., write=True) applies them (P0-06).

BEGIN_MODES: Final = frozenset({"DEFERRED", "IMMEDIATE", "EXCLUSIVE"})
PRAGMAS: Final = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA journal_mode=WAL",
    "PRAGMA busy_timeout=5000",
)


def _on_connect(dbapi_connection: DBAPIConnection, _record: object) -> None:
    # Stop the driver emitting its own (late) BEGIN; the "begin" listener issues it instead.
    dbapi_connection.isolation_level = None
    cursor = dbapi_connection.cursor()
    try:
        for pragma in PRAGMAS:
            cursor.execute(pragma)
    finally:
        cursor.close()


def _on_begin(conn: Connection) -> None:
    mode = conn.get_execution_options().get(BEGIN_OPTION, "DEFERRED")
    if mode not in BEGIN_MODES:
        raise ValueError(f"unknown BEGIN mode: {mode!r}")
    conn.exec_driver_sql(f"BEGIN {mode}")


def create_engine(url: str) -> AsyncEngine:
    engine = create_async_engine(url)
    event.listen(engine.sync_engine, "connect", _on_connect)
    event.listen(engine.sync_engine, "begin", _on_begin)
    return engine


def database_url(data_dir: Path) -> str:
    return f"sqlite+aiosqlite:///{data_dir / 'threadhaven.db'}"
