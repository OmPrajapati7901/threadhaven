"""P0-21 branches beyond the locked tests; scripted calls and injected time only."""

import asyncio
import sqlite3
import uuid
from contextlib import closing
from dataclasses import replace
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from hypothesis import given, strategies
from pydantic import ValidationError
from sqlalchemy import select

from packages.py.core.tests.test_loop_runs_extra import World, execute
from packages.py.core.tests.test_loop_runs_extra import world as world
from packages.py.db.tests.locked.test_baseline import seed
from threadhaven_contracts.events import ErrorEvent, RunEvent, UsageUpdated
from threadhaven_contracts.model_io import Finished, ModelEvent, ProviderError, TextDelta, Usage
from threadhaven_core.budget.guard import estimate_tokens
from threadhaven_core.loop.agent import AgentLoop, LoopConfig
from threadhaven_core.runs.store import RunNotFound, RunStore
from threadhaven_core.runtime import assemble
from threadhaven_core.settings import Settings
from threadhaven_db.models import Step, UsageRecord
from threadhaven_db.scoping import scoped_session
from threadhaven_providers.errors import classify_error
from threadhaven_providers.scripted_chat import ScriptedChatModel
from threadhaven_tools.workspace import READ_FILE

USAGE = Usage(input_tokens=1_800, output_tokens=100, cached_input_tokens=5)
BUSY = ProviderError(kind="server", retryable=True, message="busy")


@given(strategies.text(), strategies.text())
def test_estimator_is_positive_and_monotonic(text: str, suffix: str) -> None:
    assert estimate_tokens(text + suffix) >= estimate_tokens(text) > 0


@pytest.mark.parametrize("limit", ["tokens", "wall_seconds"])
async def test_retry_is_checked_before_opening_another_step(world: World, limit: str) -> None:
    run_id = await world.store().create_run(
        world.conversation_id, {"max_total_tokens": 2_000 if limit == "tokens" else 60_000}
    )
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += 601 if limit == "wall_seconds" else 0

    adapter = ScriptedChatModel(turns=[[USAGE, BUSY], [Finished(reason="stop")]])
    loop = AgentLoop(
        chat_model=adapter,
        classify_error=classify_error,
        registry=world.registry,
        store_for=lambda _: world.store(),
        config=LoopConfig(model="m", tool_names=("workspace.read_file",), max_output_tokens=100),
        workspace_dir=world.tmp_path,
        checkpointer=world.checkpointer,
        clock=lambda: now[0],
        sleep=sleep,
    )
    await execute(world, loop, run_id)
    errors = [e for e in await world.store().events_after(run_id, 0) if isinstance(e, ErrorEvent)]
    assert len(errors) == 1
    assert errors[0].message.startswith(limit)
    assert len(adapter.calls) == 1
    async with scoped_session(world.factory, world.workspace_id) as session:
        assert len(list(await session.scalars(select(Step).where(Step.run_id == run_id)))) == 1


@pytest.mark.parametrize("reported", [False, True])
@pytest.mark.parametrize("finish", ["stop", "cancelled", "error"])
async def test_usage_on_each_stream_outcome(
    world: World, reported: bool, finish: Literal["stop", "cancelled", "error"]
) -> None:
    ending = BUSY if finish == "error" else Finished(reason=finish)
    adapter = ScriptedChatModel(turns=[[*([USAGE] if reported else []), ending]])
    run_id = await world.new_run()
    await execute(world, world.loop(adapter, provider_retries=0), run_id)
    events = await world.store().events_after(run_id, 0)
    assert len([e for e in events if isinstance(e, UsageUpdated)]) == int(reported)
    assert await world.store().tokens_used(run_id) == (1_900 if reported else 0)


async def record(store: RunStore, run_id: uuid.UUID, step_id: uuid.UUID | None = None) -> None:
    await store.record_usage(
        run_id,
        step_id,
        USAGE,
        connection_label="local",
        model_name="m",
        latency_ms=7,
        tokens_remaining=58_100,
    )


@pytest.mark.parametrize("foreign", [False, True])
async def test_unknown_or_inaccessible_runs_fail_closed(world: World, foreign: bool) -> None:
    run_id = await world.new_run() if foreign else uuid.uuid7()
    store = RunStore(world.factory, uuid.uuid7(), world.bus) if foreign else world.store()
    with pytest.raises(RunNotFound):
        await record(store, run_id)
    for operation in (store.load_budget, store.tokens_used):
        with pytest.raises(RunNotFound):
            await operation(run_id)


async def test_invalid_stored_budget_is_rejected(world: World) -> None:
    run_id = await world.store().create_run(world.conversation_id, {"max_steps": 0})
    with pytest.raises(ValidationError):
        await world.store().load_budget(run_id)


async def test_usage_rollback(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    store = world.store()
    run_id = await world.new_run()
    before = await store.events_after(run_id, 0)
    queue = world.bus.subscribe(run_id)
    monkeypatch.setattr(store, "_append", AsyncMock(side_effect=RuntimeError("event failed")))
    with pytest.raises(RuntimeError, match="event failed"):
        await record(store, run_id)
    assert await store.tokens_used(run_id) == 0
    assert await store.events_after(run_id, 0) == before
    assert queue.empty()


@pytest.mark.parametrize("tools", [None, ("workspace.read_file",)])
async def test_runtime_boundary_and_usage_publication(
    world: World, tools: tuple[str, ...] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = await world.new_run()
    world.registry.register(replace(READ_FILE, name="kb.search"))
    adapter = ScriptedChatModel(turns=[[USAGE, Finished(reason="stop")]])
    queue = world.bus.subscribe(run_id)
    publish = world.bus.publish

    def observe(event: RunEvent) -> None:
        if isinstance(event, UsageUpdated):
            with closing(sqlite3.connect(world.tmp_path / "threadhaven.db")) as connection:
                assert connection.execute("SELECT count(*) FROM usage_records").fetchone() == (1,)
        publish(event)

    monkeypatch.setattr(world.bus, "publish", observe)
    runtime = assemble(
        Settings(data_dir=world.tmp_path, kb_dir=world.tmp_path, model_data_boundary="paid-api"),
        session_factory=world.factory,
        bus=world.bus,
        chat_model=adapter,
        classify_error=classify_error,
        registry=world.registry,
        owner_id="worker",
        checkpointer=world.checkpointer,
        tool_names=tools,
    )
    await execute(world, runtime.loop, run_id)
    published = [queue.get_nowait() for _ in range(queue.qsize())]
    assert len([e for e in published if isinstance(e, UsageUpdated)]) == 1
    async with scoped_session(world.factory, world.workspace_id) as session:
        row = (await session.scalars(select(UsageRecord).where(UsageRecord.run_id == run_id))).one()
    assert row.connection_label == "paid-api"
    assert row.cached_tokens == 5


async def test_cancel_keeps_usage_reported_before_it_but_suppresses_later_text(
    world: World,
) -> None:
    cancel = asyncio.Event()
    sleeps = [0]

    async def cancel_before_the_text(seconds: float) -> None:
        sleeps[0] += 1
        if sleeps[0] == 2:
            cancel.set()

    turn: list[ModelEvent] = [USAGE, TextDelta(text="ignored")]
    adapter = ScriptedChatModel(turns=[turn], sleep=cancel_before_the_text)
    run_id = await world.new_run()
    await execute(world, world.loop(adapter), run_id, cancel=cancel)
    events = await world.store().events_after(run_id, 0)
    assert not any(e.type == "message.delta" for e in events)
    assert len([e for e in events if isinstance(e, UsageUpdated)]) == 1


@pytest.mark.parametrize("kind", ["missing", "other_run", "other_workspace"])
async def test_usage_rejects_a_step_outside_its_run(world: World, kind: str) -> None:
    run_id = await world.new_run()
    step_id = uuid.uuid7()
    if kind != "missing":
        workspace_id, _, other_run = await seed(world.factory.kw["bind"])
        if kind == "other_run":
            workspace_id, other_run = world.workspace_id, await world.new_run()
        other = RunStore(world.factory, workspace_id, world.bus)
        step_id, _ = await other.start_step(other_run, "model")
    with pytest.raises(ValueError, match="step"):
        await record(world.store(), run_id, step_id)
    assert await world.store().tokens_used(run_id) == 0
    assert len(await world.store().events_after(run_id, 0)) == 1
