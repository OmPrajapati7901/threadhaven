"""Locked tests for P1-03 (ADR-0005 decision 2): LangGraph's checkpointer on its own SQLite file
owns the resume position. The file and its tables are created on open; a finished run's graph
state is stored in LangGraph's format with our `v` and round-trips with no warning; a stored
state with an unknown `v` fails the run with reason unsupported_checkpoint."""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph ships no type information; ADR-0005)

import asyncio
import logging
import sqlite3
import uuid
from collections.abc import Awaitable, Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.events import RunCompleted, RunStateChanged
from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import AgentLoop
from threadhaven_core.loop.checkpoints import open_checkpointer
from threadhaven_core.loop.context import RunContext
from threadhaven_core.loop.graph import GRAPH_STATE_VERSION, LoopState, Nodes, build_graph
from threadhaven_core.loop.history import ToolTask
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_core.runs.supervisor import RunSupervisor
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]

WAIT = 5  # seconds: the upper bound of a handshake, never a sleep
USAGE = Usage(input_tokens=20, output_tokens=8)
SEARCH = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "lease renewal"}')
TURNS: list[list[ModelEvent]] = [
    [ToolCallReady(call=SEARCH), USAGE, Finished(reason="tool_calls")],
    [TextDelta(text="It renews on 1 March, see leases.md."), USAGE, Finished(reason="stop")],
]


def thread(run_id: uuid.UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(run_id)}}


async def test_opening_creates_the_file_its_folder_and_the_tables(tmp_path: Path) -> None:
    path = tmp_path / "data" / "graph.sqlite"

    async with open_checkpointer(path) as saver:
        assert await saver.aget_tuple(thread(uuid.uuid7())) is None

    with closing(sqlite3.connect(path)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"checkpoints", "writes"} <= tables


async def test_a_finished_runs_state_round_trips_with_our_version_and_no_warning(
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
    checkpointer: BaseCheckpointSaver[Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = await new_run()
    with caplog.at_level(logging.WARNING):
        await make_loop(ScriptedChatModel(turns=TURNS)).execute(
            scope[0], run_id, cancel=asyncio.Event()
        )
        saved = await checkpointer.aget_tuple(thread(run_id))

    assert saved is not None
    values = saved.checkpoint["channel_values"]
    assert values["v"] == GRAPH_STATE_VERSION
    messages: list[object] = values["messages"]
    kinds = [type(m) for m in messages]
    assert kinds == [SystemMessage, HumanMessage, AIMessage, ToolMessage, AIMessage]
    assert [source["file"] for source in values["sources"]] == ["leases.md"]
    assert not [r for r in caplog.records if "unregistered" in r.getMessage().lower()]


async def nothing(state: LoopState, runtime: Runtime[RunContext]) -> dict[str, Any]:
    return {}


async def no_tool(state: ToolTask, runtime: Runtime[RunContext]) -> dict[str, Any]:
    return {}


def stub_nodes() -> Nodes:
    return Nodes(
        model=nothing,
        tool=no_tool,
        finish=nothing,
        stop_max_steps=nothing,
        stop_budget=nothing,
        stop_step_limit=nothing,
        fail=nothing,
    )


async def test_a_stored_state_with_an_unknown_version_fails_the_run_as_unsupported(
    db: async_sessionmaker[AsyncSession],
    bus: EventBus,
    store_for: Callable[[uuid.UUID], RunStore],
    store: RunStore,
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
    checkpointer: BaseCheckpointSaver[Any],
) -> None:
    parked = asyncio.Event()

    async def park(seconds: float) -> None:
        parked.set()
        await asyncio.Event().wait()

    run_id = await new_run()
    crashed = make_loop(ScriptedChatModel(turns=TURNS, sleep=park))
    task = asyncio.create_task(crashed.execute(scope[0], run_id, cancel=asyncio.Event()))
    async with asyncio.timeout(WAIT):
        await parked.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    graph = build_graph(stub_nodes(), max_steps=8).compile(checkpointer=checkpointer)
    await graph.aupdate_state(thread(run_id), {"v": GRAPH_STATE_VERSION + 98}, as_node="model")

    model = ScriptedChatModel(turns=TURNS)
    supervisor = RunSupervisor(store_for, make_loop(model), factory=db, owner_id="test")
    queue = bus.subscribe(run_id)
    try:
        await supervisor.submit(scope[0], run_id)
        async with asyncio.timeout(WAIT):
            while not isinstance(event := await queue.get(), RunCompleted):
                assert event is not None
    finally:
        await supervisor.shutdown()

    assert event.outcome == "failed"
    assert model.calls == []  # the run never reached the model again
    changes = [e for e in await store.events_after(run_id, 0) if isinstance(e, RunStateChanged)]
    assert (changes[-1].to_state, changes[-1].reason) == (RunState.FAILED, "unsupported_checkpoint")
