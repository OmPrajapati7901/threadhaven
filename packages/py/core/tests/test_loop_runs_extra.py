"""Extra tests for P0-18: failure, no-op and cancel paths of the loop, load_history,
complete_run and assemble(tool_names=...). P1-03: World holds the run checkpointer, and
`seed` stores a graph state the way a crashed run leaves one."""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (World.seed compiles a langgraph graph, which ships no type information; ADR-0005)

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage, ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.events import ErrorEvent, FileCitation, StepDiscarded
from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ProviderError,
    TextDelta,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import NODES, AgentLoop, LoopConfig
from threadhaven_core.loop.checkpoints import Checkpointer, open_checkpointer
from threadhaven_core.loop.graph import build_graph, initial_state
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_core.runtime import assemble
from threadhaven_core.settings import Settings
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Message, UsageRecord, User, Workspace
from threadhaven_db.repositories.messages import MessageRepo
from threadhaven_db.scoping import scoped_session
from threadhaven_providers.errors import classify_error
from threadhaven_providers.scripted_chat import ScriptedChatModel
from threadhaven_tools.workspace import READ_FILE

DB_PACKAGE = Path(__file__).resolve().parents[2] / "db"
ANSWER: list[ModelEvent] = [
    TextDelta(text="Hi."),
    Usage(input_tokens=1, output_tokens=1),
    Finished(reason="stop"),
]


class World:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
        checkpointer: Checkpointer,
    ) -> None:
        self.factory, self.bus, self.tmp_path = factory, EventBus(), tmp_path
        self.checkpointer = checkpointer
        self.workspace_id, self.conversation_id = uuid.uuid7(), uuid.uuid7()
        self.registry = ToolRegistry()
        self.registry.register(READ_FILE)
        self.slept: list[float] = []

    def store(self) -> RunStore:
        return RunStore(self.factory, self.workspace_id, self.bus)

    async def say(self, text: str) -> None:
        async with scoped_session(self.factory, self.workspace_id, write=True) as session:
            await MessageRepo(session).append(self.conversation_id, "user", text)

    async def new_run(self, text: str = "Question?") -> uuid.UUID:
        await self.say(text)
        return await self.store().create_run(self.conversation_id, {})

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def loop(self, adapter: ScriptedChatModel, **config: Any) -> AgentLoop:  # noqa: ANN401 (heterogeneous LoopConfig keyword forwarding)
        return AgentLoop(
            chat_model=adapter,
            classify_error=classify_error,
            registry=self.registry,
            store_for=lambda _: self.store(),
            config=LoopConfig(model="m", tool_names=("workspace.read_file",), **config),
            workspace_dir=self.tmp_path,
            checkpointer=self.checkpointer,
            sleep=self.sleep,
        )

    async def seed(self, run_id: uuid.UUID, messages: list[AnyMessage]) -> None:
        """Store a graph state for the run, as a crash after a model step leaves one."""
        graph = build_graph(NODES, max_steps=8).compile(checkpointer=self.checkpointer)
        config: Any = {"configurable": {"thread_id": str(run_id)}}
        await graph.aupdate_state(config, initial_state(messages), as_node="model")


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_engine(database_url(tmp_path))
    async with open_checkpointer(tmp_path / "graph.sqlite") as saver:
        world = World(async_sessionmaker(engine, expire_on_commit=False), tmp_path, saver)
        await _seed_owner(world)
        yield world
    await engine.dispose()


async def _seed_owner(world: World) -> None:
    async with world.factory() as session:
        user = User(display_name="Owner", password_hash="x")  # noqa: S106
        session.add(user)
        await session.flush()
        session.add(Workspace(id=world.workspace_id, owner_user_id=user.id, name="w"))
        await session.flush()
        ids = {"id": world.conversation_id, "workspace_id": world.workspace_id}
        session.add(Conversation(**ids, title="c"))
        await session.commit()


async def execute(
    world: World,
    loop: AgentLoop,
    run_id: uuid.UUID,
    *,
    cancel: asyncio.Event | None = None,
) -> None:
    cancel = cancel or asyncio.Event()
    await loop.execute(world.workspace_id, run_id, cancel=cancel)


async def test_a_non_retryable_provider_error_fails_the_run_without_retrying(world: World) -> None:
    run_id = await world.new_run()
    denied: ModelEvent = ProviderError(kind="auth", retryable=False, message="bad key")
    adapter = ScriptedChatModel(turns=[[denied], ANSWER])
    await execute(world, world.loop(adapter), run_id)

    events = await world.store().events_after(run_id, 0)
    errors = [e for e in events if isinstance(e, ErrorEvent)]
    assert [(e.category, e.message, e.retryable) for e in errors] == [
        ("provider", "bad key", False)
    ]
    assert len([e for e in events if isinstance(e, StepDiscarded)]) == 1
    assert world.slept == []
    assert len(adapter.calls) == 1
    assert await world.store().get_state(run_id) is RunState.FAILED


async def test_retries_stop_after_provider_retries_and_fail_the_run(world: World) -> None:
    run_id = await world.new_run()
    busy: ModelEvent = ProviderError(kind="server", retryable=True, message="busy")
    adapter = ScriptedChatModel(turns=[[busy], [busy], [busy], ANSWER])
    await execute(world, world.loop(adapter, provider_retries=2), run_id)

    assert len(adapter.calls) == 3
    assert [int(seconds) for seconds in world.slept] == [1, 2]  # jitter adds under 50 %
    assert await world.store().get_state(run_id) is RunState.FAILED


@pytest.mark.parametrize("state", [RunState.CANCELLING, RunState.COMPLETED])
async def test_a_run_that_is_not_queued_or_running_is_left_alone(
    world: World, state: RunState
) -> None:
    run_id = await world.new_run()
    await world.store().transition(run_id, RunState.RUNNING)
    await world.store().transition(run_id, state)
    before = await world.store().events_after(run_id, 0)
    adapter = ScriptedChatModel(turns=[ANSWER])
    await execute(world, world.loop(adapter), run_id)

    assert adapter.calls == []
    assert await world.store().events_after(run_id, 0) == before


async def test_a_cancel_set_before_the_first_step_calls_nothing(world: World) -> None:
    run_id = await world.new_run()
    cancel = asyncio.Event()
    cancel.set()
    adapter = ScriptedChatModel(turns=[ANSWER])
    await execute(world, world.loop(adapter), run_id, cancel=cancel)

    assert adapter.calls == []
    assert await world.store().get_state(run_id) is RunState.RUNNING  # the supervisor settles it


async def test_an_invalid_history_fails_the_run_as_an_internal_error(world: World) -> None:
    run_id = await world.new_run()
    await world.store().transition(run_id, RunState.RUNNING)
    orphan = ToolMessage(content="r", tool_call_id="zzz")
    await world.seed(run_id, [SystemMessage(content=""), orphan, HumanMessage(content="q")])
    adapter = ScriptedChatModel(turns=[ANSWER])
    await execute(world, world.loop(adapter), run_id)

    events = await world.store().events_after(run_id, 0)
    assert [e.category for e in events if isinstance(e, ErrorEvent)] == ["internal"]
    assert adapter.calls == []
    assert await world.store().get_state(run_id) is RunState.FAILED


async def test_load_history_holds_earlier_runs_and_stops_at_this_runs_question(
    world: World,
) -> None:
    store = world.store()
    first = await world.new_run("First?")
    await store.transition(first, RunState.RUNNING)
    await store.complete_run(
        first, text="One.", citations=[], outcome="completed_with_warnings", step_id=None
    )
    second = await world.new_run("Second?")
    await world.say("Later message")

    history = await store.load_history(second)

    assert [(m.type, m.text) for m in history] == [
        ("human", "First?"),
        ("ai", "One."),
        ("human", "Second?"),
    ]


async def test_complete_run_saves_an_untrusted_answer_and_publishes_after_commit(
    world: World,
) -> None:
    store = world.store()
    run_id = await world.new_run()
    await store.transition(run_id, RunState.RUNNING)
    queue = world.bus.subscribe(run_id)
    citation = FileCitation(file="leases.md", snippet="1 March")
    await store.complete_run(
        run_id, text="1 March.", citations=[citation], outcome="completed", step_id=None
    )

    published = [queue.get_nowait() for _ in range(queue.qsize())]
    assert [e.type for e in published if e is not None] == [
        "message.completed",
        "run.state_changed",
        "run.completed",
    ]
    async with scoped_session(world.factory, world.workspace_id) as session:
        saved = (
            await session.execute(select(Message).where(Message.run_id == run_id))
        ).scalar_one()
    assert (saved.role, saved.taint, saved.content) == (
        "assistant",
        "untrusted",
        {"v": 1, "text": "1 March."},
    )


async def test_assemble_passes_tool_names_to_the_loop(world: World) -> None:
    run_id = await world.new_run()
    adapter = ScriptedChatModel(turns=[ANSWER])
    runtime = assemble(
        Settings(data_dir=world.tmp_path, kb_dir=world.tmp_path, model_name="pinned"),
        session_factory=world.factory,
        bus=world.bus,
        chat_model=adapter,
        classify_error=classify_error,
        registry=world.registry,
        owner_id="worker",
        checkpointer=world.checkpointer,
        tool_names=("workspace.read_file",),
    )
    await execute(world, runtime.loop, run_id)

    assert [tool["function"]["name"] for tool in adapter.bound_tools] == ["workspace.read_file"]
    async with scoped_session(world.factory, world.workspace_id) as session:
        names = (await session.scalars(select(UsageRecord.model_name))).all()
    assert list(names) == ["pinned"]
