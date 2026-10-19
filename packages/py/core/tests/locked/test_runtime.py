"""Locked tests for P0-18: assemble() wires bus, store factory, loop and supervisor in one place."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.events import RunCompleted
from threadhaven_contracts.model_io import (
    Finished,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runtime import assemble
from threadhaven_core.settings import Settings
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_providers.fake import ScriptedAdapter

type NewRun = Callable[..., Awaitable[uuid.UUID]]

WAIT = 5  # seconds: the upper bound of a handshake, never a sleep


async def test_assemble_with_the_scripted_adapter_runs_a_submitted_run_to_completed(
    db: async_sessionmaker[AsyncSession],
    bus: EventBus,
    scope: tuple[uuid.UUID, uuid.UUID],
    new_run: NewRun,
    registry: ToolRegistry,
    notes_dir: Path,
    tmp_path: Path,
) -> None:
    search = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "lease renewal"}')
    adapter = ScriptedAdapter(
        [
            [ToolCallReady(call=search), Usage(input_tokens=9, output_tokens=3),
             Finished(reason="tool_calls")],
            [TextDelta(text="It renews on 1 March (leases.md)."),
             Usage(input_tokens=30, output_tokens=9), Finished(reason="stop")],
        ]
    )  # fmt: skip
    settings = Settings(data_dir=tmp_path, kb_dir=notes_dir, model_name="scripted-model")
    runtime = assemble(
        settings, session_factory=db, bus=bus, adapter=adapter, registry=registry, owner_id="t"
    )
    assert runtime.bus is bus
    run_id = await new_run()
    queue = bus.subscribe(run_id)
    try:
        await runtime.supervisor.submit(scope[0], run_id)
        async with asyncio.timeout(WAIT):
            while not isinstance(event := await queue.get(), RunCompleted):
                assert event is not None
    finally:
        await runtime.supervisor.shutdown()

    assert event.outcome == "completed"
    assert await runtime.store_for(scope[0]).get_state(run_id) is RunState.COMPLETED
    assert adapter.requests[0].model == "scripted-model"
