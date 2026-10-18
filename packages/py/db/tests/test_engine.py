"""Branches the locked baseline tests do not reach: BEGIN modes, NULL datetimes, default URL."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.dialects import sqlite

from threadhaven_db.base import UTCDateTime
from threadhaven_db.engine import BEGIN_OPTION, create_engine, database_url

DB_PACKAGE = Path(__file__).resolve().parents[1]


def test_database_url_points_at_threadhaven_db_in_the_data_dir(tmp_path: Path) -> None:
    assert database_url(tmp_path) == f"sqlite+aiosqlite:///{tmp_path}/threadhaven.db"


async def test_an_unknown_begin_mode_is_rejected(tmp_path: Path) -> None:
    engine = create_engine(database_url(tmp_path))
    try:
        bad = engine.execution_options(**{BEGIN_OPTION: "IMMEDIATE; DROP TABLE x"})
        async with bad.connect() as conn:
            with pytest.raises(ValueError, match="unknown BEGIN mode"):
                await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()


async def test_busy_timeout_is_set_on_every_connection(tmp_path: Path) -> None:
    engine = create_engine(database_url(tmp_path))
    try:
        async with engine.connect() as conn:
            timeout = (await conn.execute(text("PRAGMA busy_timeout"))).scalar_one()
    finally:
        await engine.dispose()
    assert timeout == 5000


def test_utc_datetime_passes_null_through_both_ways() -> None:
    column = UTCDateTime()
    assert column.process_bind_param(None, sqlite.dialect()) is None
    assert column.process_result_value(None, sqlite.dialect()) is None


def test_migrate_defaults_to_dot_data_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    assert (tmp_path / ".data" / "threadhaven.db").is_file()
