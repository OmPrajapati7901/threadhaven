"""Shared fixtures for the P0-18 locked tests: a migrated database with one workspace and one
conversation, a folder of notes, and a registry with the P0 tools over that folder. P1-02
(ADR-0005): make_loop takes a LangChain chat model and the providers' classify_error. P1-03:
every loop in a test shares one checkpointer on its own file, as the app does."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.events import RunEvent
from threadhaven_core.loop.agent import AgentLoop, LoopConfig
from threadhaven_core.loop.checkpoints import open_checkpointer
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Message, User, Workspace
from threadhaven_db.repositories.messages import MessageRepo, message_text
from threadhaven_db.scoping import scoped_session
from threadhaven_providers.errors import classify_error
from threadhaven_tools.kb_search import KeywordIndex, make_kb_search
from threadhaven_tools.workspace import READ_FILE

DB_PACKAGE = Path(__file__).resolve().parents[3] / "db"
QUESTION = "When does my lease renew?"
MODEL = "scripted-model"
NOTES = {
    "leases.md": "# Apartment lease\n\nThe renewal date is 1 March; notice is due in January.\n",
    "car.md": "# Car\n\nThe sedan needs an oil change every 5000 miles.\n",
}

TOOL_NAMES = LoopConfig(model=MODEL).tool_names  # offered to every run; tests offer more

type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]


async def no_sleep(seconds: float) -> None:
    del seconds


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_engine(database_url(tmp_path))
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def scope(db: async_sessionmaker[AsyncSession]) -> tuple[uuid.UUID, uuid.UUID]:
    """(workspace_id, conversation_id)"""
    async with db() as session:
        user = User(display_name="Owner", password_hash="x")  # noqa: S106
        session.add(user)
        await session.flush()
        workspace = Workspace(owner_user_id=user.id, name="w")
        session.add(workspace)
        await session.flush()
        conversation = Conversation(workspace_id=workspace.id, title="c")
        session.add(conversation)
        await session.commit()
        return workspace.id, conversation.id


@pytest.fixture
async def checkpointer(tmp_path: Path) -> AsyncIterator[BaseCheckpointSaver[Any]]:
    async with open_checkpointer(tmp_path / "graph.sqlite") as saver:
        yield saver


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def store_for(
    db: async_sessionmaker[AsyncSession], bus: EventBus
) -> Callable[[uuid.UUID], RunStore]:
    return lambda workspace_id: RunStore(db, workspace_id, bus)


@pytest.fixture
def store(
    store_for: Callable[[uuid.UUID], RunStore], scope: tuple[uuid.UUID, uuid.UUID]
) -> RunStore:
    return store_for(scope[0])


@pytest.fixture
def notes_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "notes"
    folder.mkdir()
    for name, text in NOTES.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


@pytest.fixture
def registry(notes_dir: Path) -> Iterator[ToolRegistry]:
    index = KeywordIndex()
    index.index_folder(notes_dir)
    registry = ToolRegistry()
    registry.register(make_kb_search(index))
    registry.register(READ_FILE)
    yield registry
    index.close()


@pytest.fixture
def new_run(
    db: async_sessionmaker[AsyncSession], scope: tuple[uuid.UUID, uuid.UUID], store: RunStore
) -> NewRun:
    """Save a user message the way the API does, then create a queued run for it."""

    async def create(question: str = QUESTION) -> uuid.UUID:
        workspace_id, conversation_id = scope
        async with scoped_session(db, workspace_id, write=True) as session:
            await MessageRepo(session).append(conversation_id, "user", question)
        return await store.create_run(conversation_id, {"max_steps": 10})

    return create


@pytest.fixture
def make_loop(
    registry: ToolRegistry,
    store_for: Callable[[uuid.UUID], RunStore],
    notes_dir: Path,
    checkpointer: BaseCheckpointSaver[Any],
) -> MakeLoop:
    def build(
        chat_model: BaseChatModel,
        *,
        config: LoopConfig | None = None,
        offer: tuple[str, ...] = (),
        callbacks: Sequence[BaseCallbackHandler] = (),
        clock: Callable[[], float] = lambda: 0.0,
        sleep: Callable[[float], Awaitable[None]] = no_sleep,
    ) -> AgentLoop:
        return AgentLoop(
            chat_model=chat_model,
            classify_error=classify_error,
            registry=registry,
            store_for=store_for,
            config=config or LoopConfig(model=MODEL, tool_names=TOOL_NAMES + offer),
            workspace_dir=notes_dir,
            checkpointer=checkpointer,
            callbacks=callbacks,
            clock=clock,
            sleep=sleep,
        )

    return build


@pytest.fixture
def answers(
    db: async_sessionmaker[AsyncSession], scope: tuple[uuid.UUID, uuid.UUID]
) -> Callable[[uuid.UUID], Awaitable[list[str]]]:
    """The texts of the assistant messages saved for a run."""

    async def read(run_id: uuid.UUID) -> list[str]:
        async with scoped_session(db, scope[0]) as session:
            statement = (
                select(Message)
                .where(Message.run_id == run_id, Message.role == "assistant")
                .order_by(Message.seq)
            )
            return [message_text(row) for row in (await session.execute(statement)).scalars()]

    return read


async def all_events(store: RunStore, run_id: uuid.UUID) -> list[RunEvent]:
    return await store.events_after(run_id, 0)
