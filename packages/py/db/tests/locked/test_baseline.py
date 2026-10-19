"""Locked tests for P0-05: the Alembic baseline, connection pragmas and write transactions."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Coroutine
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, func, select, text
from sqlalchemy import event as sa_event
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from threadhaven_contracts.runs import RunState
from threadhaven_db.base import UTCDateTime
from threadhaven_db.engine import WRITE, create_engine, database_url
from threadhaven_db.models import (
    Conversation,
    Message,
    Run,
    RunEvent,
    User,
    Workspace,
)

DB_PACKAGE = Path(__file__).resolve().parents[2]
TABLES = {
    "workspaces",
    "users",
    "auth_sessions",
    "conversations",
    "messages",
    "runs",
    "steps",
    "run_events",
}
# Event-loop turns (not wall-clock time) the first writer gives the second's BEGIN to return.
YIELDS_BEFORE_FIRST_WRITES = 1000
PASSWORD_HASH = "argon2-placeholder"  # noqa: S105 (a column value, not a credential)


@pytest.fixture
def migrated_url(tmp_path: Path) -> str:
    url = database_url(tmp_path)
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    return url


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(migrated_url)
    yield engine
    await engine.dispose()


async def seed(engine: AsyncEngine) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Create a user, workspace, conversation and run; return (workspace, conversation, run)."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        user = User(display_name="Owner", password_hash=PASSWORD_HASH)
        session.add(user)
        await session.flush()
        workspace = Workspace(owner_user_id=user.id, name="Default")
        session.add(workspace)
        await session.flush()
        conversation = Conversation(workspace_id=workspace.id, title="Hello")
        session.add(conversation)
        await session.flush()
        run = Run(
            workspace_id=workspace.id,
            conversation_id=conversation.id,
            state=RunState.QUEUED,
            budget={},
        )
        session.add(run)
        await session.commit()
        return workspace.id, conversation.id, run.id


def event(workspace_id: uuid.UUID, run_id: uuid.UUID, seq: int) -> RunEvent:
    return RunEvent(workspace_id=workspace_id, run_id=run_id, seq=seq, v=1, type="t", payload={})


async def test_upgrade_creates_the_eight_tables(tmp_path: Path) -> None:
    # Pinned to the baseline revision (amended in P0-21): later revisions add their own tables.
    url = database_url(tmp_path)
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    await asyncio.to_thread(command.upgrade, config, "0001")
    engine = create_engine(url)
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))
        names = {row[0] for row in rows}
    await engine.dispose()
    assert names - {"alembic_version"} == TABLES


async def test_connections_enable_foreign_keys_and_wal(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        foreign_keys = (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one()
        journal_mode = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
    assert foreign_keys == 1
    assert journal_mode == "wal"


async def test_duplicate_run_event_seq_raises_integrity_error(engine: AsyncEngine) -> None:
    workspace_id, _, run_id = await seed(engine)
    async with AsyncSession(engine) as session:
        session.add(event(workspace_id, run_id, 1))
        await session.commit()
        session.add(event(workspace_id, run_id, 1))
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_deleting_a_conversation_deletes_its_messages_and_runs(engine: AsyncEngine) -> None:
    workspace_id, conversation_id, run_id = await seed(engine)
    async with AsyncSession(engine) as session:
        session.add(
            Message(
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                run_id=run_id,
                seq=1,
                role="user",
                content={"v": 1, "parts": []},
                taint="trusted",
            )
        )
        await session.commit()
        await session.execute(
            delete(Conversation)
            .where(Conversation.id == conversation_id)
            .execution_options(
                allow_unscoped=True
            )  # P0-06 guard: this test is deliberately unscoped
        )
        await session.commit()
    async with AsyncSession(engine) as session:
        messages = (await session.execute(select(func.count()).select_from(Message))).scalar_one()
        runs = (await session.execute(select(func.count()).select_from(Run))).scalar_one()
    assert messages == 0
    assert runs == 0


async def test_deleting_a_workspace_with_conversations_raises(engine: AsyncEngine) -> None:
    workspace_id, _, _ = await seed(engine)
    async with AsyncSession(engine) as session:
        with pytest.raises(IntegrityError):
            await session.execute(delete(Workspace).where(Workspace.id == workspace_id))


async def test_utc_datetime_round_trips_an_aware_datetime(engine: AsyncEngine) -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    moment = datetime(2026, 10, 18, 12, 30, 15, 123456, tzinfo=ist)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        user = User(display_name="A", password_hash=PASSWORD_HASH, locked_until=moment)
        session.add(user)
        await session.commit()
        user_id = user.id
    async with AsyncSession(engine) as session:
        loaded = await session.get_one(User, user_id)
    assert loaded.locked_until == moment
    assert loaded.locked_until is not None
    assert loaded.locked_until.tzinfo is UTC
    assert loaded.created_at.tzinfo is UTC


def test_utc_datetime_rejects_a_naive_datetime() -> None:
    with pytest.raises(ValueError, match="naive"):
        UTCDateTime().process_bind_param(datetime(2026, 10, 18, 12, 0), sqlite.dialect())


async def test_a_select_runs_inside_a_transaction(engine: AsyncEngine) -> None:
    async with AsyncSession(engine) as session:
        await session.execute(select(func.count()).select_from(User))
        conn = await session.connection()
        raw = await conn.get_raw_connection()
        assert raw.driver_connection is not None
        assert raw.driver_connection.in_transaction


class Interleaving:
    """Records, per writer task, when the second writer's BEGIN starts and returns and when the
    first writer commits, through engine events (no timing)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.target = engine.sync_engine
        self.tasks: dict[str, asyncio.Task[int]] = {}
        self.order: list[str] = []
        self.first_has_read = asyncio.Event()
        self.second_began = asyncio.Event()
        self.second_begin_returned = asyncio.Event()
        self.listeners = (
            ("before_cursor_execute", self.before),
            ("after_cursor_execute", self.after),
            ("commit", self.on_commit),
        )

    def writer(self) -> str | None:
        current = asyncio.current_task()
        return next((name for name, task in self.tasks.items() if task is current), None)

    def before(self, _conn: Connection, _cur: object, statement: str, *_args: object) -> None:
        if statement.startswith("BEGIN") and self.writer() == "second":
            self.second_began.set()

    def after(self, _conn: Connection, _cur: object, statement: str, *_args: object) -> None:
        if statement.startswith("BEGIN") and self.writer() == "second":
            self.order.append("second began")
            self.second_begin_returned.set()

    def on_commit(self, _conn: Connection) -> None:
        if self.writer() == "first":
            self.order.append("first committed")

    async def give_second_its_turn(self) -> None:
        await self.second_began.wait()
        for _ in range(YIELDS_BEFORE_FIRST_WRITES):  # event-loop turns, not wall-clock time
            if self.second_begin_returned.is_set():
                return
            await asyncio.sleep(0)

    async def run(
        self, first: Coroutine[None, None, int], second: Coroutine[None, None, int]
    ) -> list[int]:
        for name, listener in self.listeners:
            sa_event.listen(self.target, name, listener)
        try:
            async with asyncio.timeout(10):
                self.tasks["first"] = asyncio.create_task(first)
                self.tasks["second"] = asyncio.create_task(second)
                return list(await asyncio.gather(self.tasks["first"], self.tasks["second"]))
        finally:
            for name, listener in self.listeners:
                sa_event.remove(self.target, name, listener)


async def test_interleaved_write_sessions_get_distinct_seqs(engine: AsyncEngine) -> None:
    """Both writers read max(seq) and insert max + 1, interleaved: the first reads, then the second
    issues its BEGIN, then the first writes and commits. With WRITE (BEGIN IMMEDIATE) the second's
    BEGIN returns only after the first commits, so it reads the new max; a deferred BEGIN would
    return at once, read the stale max and collide on UNIQUE(run_id, seq)."""
    workspace_id, _, run_id = await seed(engine)
    write_engine = engine.execution_options(**WRITE)
    max_seq = (
        select(func.coalesce(func.max(RunEvent.seq), 0))
        .where(RunEvent.run_id == run_id)
        .execution_options(allow_unscoped=True)  # P0-06 guard: this test is deliberately unscoped
    )
    steps = Interleaving(engine)

    async def first() -> int:
        async with AsyncSession(write_engine) as session:
            seq = (await session.execute(max_seq)).scalar_one() + 1
            steps.first_has_read.set()
            await steps.give_second_its_turn()
            session.add(event(workspace_id, run_id, seq))
            await session.commit()
            return seq

    async def second() -> int:
        await steps.first_has_read.wait()
        async with AsyncSession(write_engine) as session:
            seq = (await session.execute(max_seq)).scalar_one() + 1
            session.add(event(workspace_id, run_id, seq))
            await session.commit()
            return seq

    results = await steps.run(first(), second())
    assert results == [1, 2]
    assert steps.order == ["first committed", "second began"]
