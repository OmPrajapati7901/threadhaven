"""ConversationRepo ordering, archived exclusion and the unscoped create; the db dependency."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, User, Workspace
from threadhaven_db.repositories.conversations import ConversationRepo
from threadhaven_db.scoping import (
    UnscopedQueryError,
    begin_write,
    install_workspace_guard,
    scoped_session,
)

DB_PACKAGE = Path(__file__).resolve().parents[1]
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


@pytest.fixture
async def workspace_id(factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with factory() as session:
        user = User(display_name="Owner", password_hash=PASSWORD_HASH)
        session.add(user)
        await session.flush()
        workspace = Workspace(owner_user_id=user.id, name="Default")
        session.add(workspace)
        await session.commit()
        return workspace.id


async def test_list_returns_newest_first(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID
) -> None:
    async with scoped_session(factory, workspace_id, write=True) as session:
        repo = ConversationRepo(session)
        for title in ("first", "second", "third"):
            await repo.create(title)
    async with scoped_session(factory, workspace_id) as session:
        titles = [conversation.title for conversation in await ConversationRepo(session).list()]
    assert titles == ["third", "second", "first"]


async def test_list_excludes_archived_conversations(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID
) -> None:
    async with scoped_session(factory, workspace_id, write=True) as session:
        repo = ConversationRepo(session)
        kept = await repo.create("kept")
        archived = await repo.create("archived")
        await session.execute(
            update(Conversation)
            .where(Conversation.id == archived.id)
            .values(archived_at=datetime.now(UTC))
        )
    async with scoped_session(factory, workspace_id) as session:
        listed = await ConversationRepo(session).list()
    assert [conversation.id for conversation in listed] == [kept.id]


async def test_create_without_a_workspace_raises(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        with pytest.raises(UnscopedQueryError):
            await ConversationRepo(session).create("orphan")


async def test_create_stamps_the_session_workspace(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID
) -> None:
    async with scoped_session(factory, workspace_id, write=True) as session:
        created = await ConversationRepo(session).create("hello")
    assert created.workspace_id == workspace_id


async def test_a_failed_unit_of_work_rolls_back(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID
) -> None:
    async def failing_unit_of_work() -> None:
        async with scoped_session(factory, workspace_id, write=True) as session:
            await ConversationRepo(session).create("lost")
            raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await failing_unit_of_work()
    async with scoped_session(factory, workspace_id) as session:
        assert await ConversationRepo(session).list() == []


async def test_begin_write_on_a_fresh_session_starts_the_transaction(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        await begin_write(session)
        assert session.in_transaction()


def test_install_workspace_guard_is_idempotent() -> None:
    install_workspace_guard()
    install_workspace_guard()
