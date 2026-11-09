"""Extra tests for the P0-18 review fixes: offered tools only, the max_steps stop, and a
cancellable retry backoff."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.events import ErrorEvent, ToolCompleted
from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition
from threadhaven_core.loop.agent import MAX_STEPS_TEXT, AgentLoop, LoopConfig
from threadhaven_core.loop.checkpoints import open_checkpointer
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Message, User, Workspace
from threadhaven_db.repositories.messages import MessageRepo, message_text
from threadhaven_db.scoping import scoped_session
from threadhaven_providers.errors import classify_error
from threadhaven_providers.scripted_chat import ScriptedChatModel
from threadhaven_tools.workspace import READ_FILE

DB_PACKAGE = Path(__file__).resolve().parents[2] / "db"
USAGE = Usage(input_tokens=1, output_tokens=1)
ANSWER: list[ModelEvent] = [TextDelta(text="Hi."), USAGE, Finished(reason="stop")]

type Sleep = Callable[[float], Awaitable[None]]


def calls(name: str, *, text: str = "") -> list[ModelEvent]:
    ready = ToolCallReady(call=ToolCall(id="c1", name=name, arguments_json="{}"))
    lead: list[ModelEvent] = [TextDelta(text=text)] if text else []
    return [*lead, ready, USAGE, Finished(reason="tool_calls")]


class NoArgs(BaseModel):
    pass


class Env:
    def __init__(self, factory: async_sessionmaker[AsyncSession], tmp_path: Path) -> None:
        self.factory, self.bus, self.tmp_path = factory, EventBus(), tmp_path
        self.workspace_id, self.conversation_id = uuid.uuid7(), uuid.uuid7()
        self.registry = ToolRegistry()
        self.registry.register(READ_FILE)
        self.handled: list[str] = []
        self.cancel = asyncio.Event()
        self.registry.register(
            ToolDefinition(
                name="notes.hidden",
                version="1",
                description="Read hidden notes. Example: {}",
                args_model=NoArgs,
                effect=EffectClass.READ_LOCAL,
                idempotent=True,
                timeout_s=5,
                handler=self.handle,
            )
        )

    async def handle(self, args: BaseModel, ctx: ToolContext) -> ToolResult:
        self.handled.append(ctx.tool_call_id)
        return ToolResult(ok=True, content="hidden")

    def store(self) -> RunStore:
        return RunStore(self.factory, self.workspace_id, self.bus)

    async def run(self, adapter: ScriptedChatModel, sleep: Sleep, **config: Any) -> uuid.UUID:  # noqa: ANN401 (heterogeneous LoopConfig keyword forwarding)
        async with scoped_session(self.factory, self.workspace_id, write=True) as session:
            await MessageRepo(session).append(self.conversation_id, "user", "Question?")
        run_id = await self.store().create_run(self.conversation_id, {})
        async with open_checkpointer(self.tmp_path / "graph.sqlite") as checkpointer:
            loop = AgentLoop(
                chat_model=adapter,
                classify_error=classify_error,
                registry=self.registry,
                store_for=lambda _: self.store(),
                config=LoopConfig(model="m", tool_names=("workspace.read_file",), **config),
                workspace_dir=self.tmp_path,
                checkpointer=checkpointer,
                sleep=sleep,
            )
            await loop.execute(self.workspace_id, run_id, cancel=self.cancel)
        return run_id

    async def answers(self, run_id: uuid.UUID) -> list[str]:
        async with scoped_session(self.factory, self.workspace_id) as session:
            rows = await session.execute(select(Message).where(Message.run_id == run_id))
            return [message_text(row) for row in rows.scalars()]


async def no_sleep(seconds: float) -> None:
    del seconds


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_engine(database_url(tmp_path))
    env = Env(async_sessionmaker(engine, expire_on_commit=False), tmp_path)
    async with env.factory() as session:
        user = User(display_name="Owner", password_hash="x")  # noqa: S106
        session.add(user)
        await session.flush()
        session.add(Workspace(id=env.workspace_id, owner_user_id=user.id, name="w"))
        await session.flush()
        ids = {"id": env.conversation_id, "workspace_id": env.workspace_id}
        session.add(Conversation(**ids, title="c"))
        await session.commit()
    yield env
    await engine.dispose()


async def test_a_registered_tool_the_run_did_not_offer_is_answered_as_unknown(env: Env) -> None:
    adapter = ScriptedChatModel(turns=[calls("notes.hidden"), ANSWER])
    run_id = await env.run(adapter, no_sleep)

    assert env.handled == []
    assert adapter.calls[1][-1].text == "unknown tool: notes.hidden"
    events = await env.store().events_after(run_id, 0)
    assert [e.ok for e in events if isinstance(e, ToolCompleted)] == [False]
    assert [e for e in events if isinstance(e, ErrorEvent)] == []  # never reached policy


@pytest.mark.parametrize(("text", "saved"), [("", MAX_STEPS_TEXT), ("Looking...", "Looking...")])
async def test_max_steps_names_the_limit_and_never_saves_an_empty_answer(
    env: Env, text: str, saved: str
) -> None:
    adapter = ScriptedChatModel(turns=[calls("workspace.read_file", text=text), ANSWER])
    run_id = await env.run(adapter, no_sleep, max_steps=1)

    events = await env.store().events_after(run_id, 0)
    errors = [(e.category, e.message) for e in events if isinstance(e, ErrorEvent)]
    assert errors == [("budget", "max_steps (1) reached before a final answer")]
    assert await env.answers(run_id) == [saved]
    assert await env.store().get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS


async def test_a_cancel_during_the_retry_backoff_ends_the_wait_and_the_run(env: Env) -> None:
    async def sleep_until_cancelled(seconds: float) -> None:
        env.cancel.set()  # the cancel arrives while the backoff waits
        await asyncio.Event().wait()  # a delay that would never end on its own

    busy: ModelEvent = ProviderError(kind="server", retryable=True, message="busy")
    adapter = ScriptedChatModel(turns=[[busy], ANSWER])
    async with asyncio.timeout(5):
        run_id = await env.run(adapter, sleep_until_cancelled)

    assert len(adapter.calls) == 1
    assert await env.answers(run_id) == []
    assert await env.store().get_state(run_id) is RunState.RUNNING  # the supervisor settles it
