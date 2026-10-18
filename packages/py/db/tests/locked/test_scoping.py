"""Locked tests for P0-06: workspace-scoped sessions and the write lock."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event as sa_event
from sqlalchemy import select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, User, Workspace
from threadhaven_db.repositories.conversations import ConversationRepo
from threadhaven_db.scoping import UnscopedQueryError, begin_write, scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[2]
# Event-loop turns (not wall-clock time) the first session gives the second's BEGIN to return.
YIELDS_BEFORE_COMMIT = 1000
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


@pytest.fixture
def factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


class Seeded:
    def __init__(self, a: uuid.UUID, b: uuid.UUID, a_conv: uuid.UUID, b_conv: uuid.UUID) -> None:
        self.workspace_a = a
        self.workspace_b = b
        self.conversation_a = a_conv
        self.conversation_b = b_conv


@pytest.fixture
async def seeded(factory: async_sessionmaker[AsyncSession]) -> Seeded:
    """Two workspaces with one conversation each."""
    async with factory() as session:
        user = User(display_name="Owner", password_hash=PASSWORD_HASH)
        session.add(user)
        await session.flush()
        workspaces = [Workspace(owner_user_id=user.id, name=name) for name in ("A", "B")]
        session.add_all(workspaces)
        await session.flush()
        conversations = [
            Conversation(workspace_id=ws.id, title=f"conversation {ws.name}") for ws in workspaces
        ]
        session.add_all(conversations)
        await session.commit()
        return Seeded(workspaces[0].id, workspaces[1].id, conversations[0].id, conversations[1].id)


async def test_a_scoped_session_lists_only_its_own_conversations(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded
) -> None:
    async with scoped_session(factory, seeded.workspace_a) as session:
        listed = await ConversationRepo(session).list()
    assert [conversation.id for conversation in listed] == [seeded.conversation_a]


async def test_get_of_another_workspaces_id_returns_none(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded
) -> None:
    async with scoped_session(factory, seeded.workspace_a) as session:
        repo = ConversationRepo(session)
        assert await repo.get(seeded.conversation_b) is None
        found = await repo.get(seeded.conversation_a)
    assert found is not None
    assert found.id == seeded.conversation_a


async def test_an_unscoped_select_raises(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded
) -> None:
    async with factory() as session:
        with pytest.raises(UnscopedQueryError):
            await session.execute(select(Conversation))


async def test_allow_unscoped_returns_every_workspace(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded
) -> None:
    async with factory() as session:
        result = await session.execute(
            select(Conversation.id).execution_options(allow_unscoped=True)
        )
    assert set(result.scalars()) == {seeded.conversation_a, seeded.conversation_b}


async def test_an_update_through_a_scoped_session_cannot_change_another_workspace(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded
) -> None:
    async with scoped_session(factory, seeded.workspace_a, write=True) as session:
        await session.execute(
            update(Conversation)
            .where(Conversation.id == seeded.conversation_b)
            .values(title="hijacked")
        )
    async with factory() as session:
        titles = (
            await session.execute(
                select(Conversation.title)
                .where(Conversation.id == seeded.conversation_b)
                .execution_options(allow_unscoped=True)
            )
        ).scalars()
        assert list(titles) == ["conversation B"]


class BeginWatcher:
    """Records, through engine events, when the second session's BEGIN starts and returns and when
    the first session commits (no timing)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.target = engine.sync_engine
        self.second: asyncio.Task[None] | None = None
        self.order: list[str] = []
        self.second_began = asyncio.Event()
        self.second_begin_returned = asyncio.Event()
        self.listeners = (
            ("before_cursor_execute", self.before),
            ("after_cursor_execute", self.after),
            ("commit", self.on_commit),
        )

    def is_second(self) -> bool:
        return self.second is not None and asyncio.current_task() is self.second

    def before(self, _conn: Connection, _cur: object, statement: str, *_args: object) -> None:
        if statement.startswith("BEGIN") and self.is_second():
            self.second_began.set()

    def after(self, _conn: Connection, _cur: object, statement: str, *_args: object) -> None:
        if statement.startswith("BEGIN") and self.is_second():
            self.order.append("second began")
            self.second_begin_returned.set()

    def on_commit(self, _conn: Connection) -> None:
        if not self.is_second():
            self.order.append("first committed")

    async def __aenter__(self) -> BeginWatcher:
        for name, listener in self.listeners:
            sa_event.listen(self.target, name, listener)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        for name, listener in self.listeners:
            sa_event.remove(self.target, name, listener)


async def test_a_write_session_holds_the_write_lock_from_its_first_statement(
    engine: AsyncEngine, factory: async_sessionmaker[AsyncSession], seeded: Seeded
) -> None:
    """The first write=True session has only run a SELECT. A second write=True session's BEGIN
    must still wait for the first to commit."""
    first_has_read = asyncio.Event()

    async def second_session(watcher: BeginWatcher) -> None:
        await first_has_read.wait()
        async with scoped_session(factory, seeded.workspace_b, write=True) as session:
            await ConversationRepo(session).list()

    async with BeginWatcher(engine) as watcher, asyncio.timeout(10):
        async with scoped_session(factory, seeded.workspace_a, write=True) as session:
            await ConversationRepo(session).list()  # a read: no write yet
            watcher.second = asyncio.create_task(second_session(watcher))
            first_has_read.set()
            await watcher.second_began.wait()
            for _ in range(YIELDS_BEFORE_COMMIT):  # event-loop turns, not wall-clock time
                if watcher.second_begin_returned.is_set():
                    break
                await asyncio.sleep(0)
            assert not watcher.second_begin_returned.is_set()
        await watcher.second
    assert watcher.order == ["first committed", "second began"]


async def test_a_default_session_does_not_hold_the_write_lock(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded
) -> None:
    async with asyncio.timeout(10):
        async with scoped_session(factory, seeded.workspace_a) as first:
            await ConversationRepo(first).list()
            # The first session is open and has run a statement; a write session is not blocked.
            async with scoped_session(factory, seeded.workspace_b, write=True) as second:
                created = await ConversationRepo(second).create("written meanwhile")
    assert created.title == "written meanwhile"


async def test_begin_write_after_a_statement_raises(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        await session.execute(text("SELECT 1"))
        with pytest.raises(RuntimeError):
            await begin_write(session)
