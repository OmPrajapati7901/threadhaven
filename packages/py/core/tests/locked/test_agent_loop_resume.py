"""Locked tests for P0-18: the agent loop across crashes, resumes and cancels. A crash is the
executor task cancelled at an await point; the resume is a new loop given the last checkpoint.
P1-02 (ADR-0005): a scripted chat model replaces the adapter; a resumed loop gets a fresh model
holding only the turns that remain, since a model node that re-runs plays the next turn.
P1-03: the resume is `execute` again on the same LangGraph checkpointer; tool calls run as
parallel tasks, so a finished call's write is awaited before the crash."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, cast

import pytest
from langchain_core.messages import BaseMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.events import MessageCompleted, MessageDelta, RunCompleted, StepDiscarded
from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition
from threadhaven_core.loop.agent import AgentLoop
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_core.runs.supervisor import RunSupervisor
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type Answers = Callable[[uuid.UUID], Awaitable[list[str]]]
type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]

WAIT = 5  # seconds: the upper bound of a handshake, never a sleep
USAGE = Usage(input_tokens=20, output_tokens=8)
OFFER = ("notes.find",)  # offered on top of the default tools
ANSWER = "Your lease renews on 1 March, see leases.md."


def answer(*parts: str) -> list[ModelEvent]:
    return [*(TextDelta(text=part) for part in parts), USAGE, Finished(reason="stop")]


def calls(*ids: str, tool: str = "notes.find") -> list[ModelEvent]:
    ready = [ToolCallReady(call=ToolCall(id=i, name=tool, arguments_json="{}")) for i in ids]
    return [*ready, USAGE, Finished(reason="tool_calls")]


class Gate:
    """ScriptedChatModel's sleep: each call advances the fake clock 20 ms; call `park_at` parks
    until `release` is set (a crash or a cancel lands there)."""

    def __init__(self, park_at: int) -> None:
        self.now, self.calls, self.park_at = 0.0, 0, park_at
        self.parked, self.release = asyncio.Event(), asyncio.Event()

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.calls += 1
        self.now += 0.02
        if self.calls == self.park_at:
            self.parked.set()
            await self.release.wait()


async def wait_for(event: asyncio.Event) -> None:
    async with asyncio.timeout(WAIT):
        await event.wait()


async def crash(task: asyncio.Task[None], parked: asyncio.Event) -> None:
    await wait_for(parked)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


class NoArgs(BaseModel):
    pass


class NotesTool:
    """A read_local tool that records each call id and reports a hit in leases.md; while
    `park_on` names a call id, that call parks forever (the crash lands there)."""

    def __init__(self, park_on: str | None = None) -> None:
        self.seen: list[str] = []
        self.park_on = park_on
        self.parked = asyncio.Event()

    async def handle(self, args: BaseModel, ctx: ToolContext) -> ToolResult:
        self.seen.append(ctx.tool_call_id)
        if ctx.tool_call_id == self.park_on:
            self.parked.set()
            await asyncio.Event().wait()
        hits = [{"file": "leases.md", "snippet": "renewal date is 1 March", "score": -1.0}]
        return ToolResult(ok=True, content="1. leases.md: renewal", data={"hits": hits})

    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="notes.find",
            version="1",
            description="Find notes. Example: {}",
            args_model=NoArgs,
            effect=EffectClass.READ_LOCAL,
            idempotent=True,
            timeout_s=60,
            handler=self.handle,
        )


def call_id(message: BaseMessage) -> str | None:
    return message.tool_call_id if isinstance(message, ToolMessage) else None


def start(loop: AgentLoop, scope: Scope, run_id: uuid.UUID) -> asyncio.Task[None]:
    return asyncio.create_task(loop.execute(scope[0], run_id, cancel=asyncio.Event()))


async def resume(loop: AgentLoop, scope: Scope, run_id: uuid.UUID) -> None:
    await loop.execute(scope[0], run_id, cancel=asyncio.Event())


def on_result_saved(
    monkeypatch: pytest.MonkeyPatch, saver: BaseCheckpointSaver[Any], call_id: str
) -> asyncio.Event:
    """An event set once the checkpointer has stored the tool result of `call_id` (a pending
    write of the running step), so a crash after it cannot lose that result."""
    saved = asyncio.Event()
    original = saver.aput_writes

    async def aput_writes(
        config: Any,  # noqa: ANN401 (RunnableConfig, passed through)
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await original(config, writes, task_id, task_path)
        for _, value in writes:
            items = cast(list[object], value) if isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, ToolMessage) and item.tool_call_id == call_id:
                    saved.set()

    monkeypatch.setattr(saver, "aput_writes", aput_writes)
    return saved
    values: list[Any] = [value for _, _, value in saved.pending_writes or []]
    values.append(saved.checkpoint["channel_values"].get("messages", []))
    for value in values:
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, ToolMessage) and item.tool_call_id == call_id:
                return True
    return False


async def test_resume_from_a_checkpoint_does_not_repeat_finished_steps(
    store: RunStore,
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
    registry: ToolRegistry,
    answers: Answers,
) -> None:
    notes = NotesTool()
    registry.register(notes.definition())
    run_id = await new_run()
    gate = Gate(park_at=5)  # turn 1 has three events; park inside turn 2's answer
    first = ScriptedChatModel(
        turns=[calls("c1"), answer("Your lease ", "renews")], sleep=gate.sleep
    )
    await crash(start(make_loop(first, clock=gate.clock, offer=OFFER), scope, run_id), gate.parked)

    second = ScriptedChatModel(turns=[answer(ANSWER)])
    await resume(make_loop(second, offer=OFFER), scope, run_id)

    assert notes.seen == ["c1"]
    assert len(second.calls) == 1
    assert [m.type for m in second.calls[0]][-2:] == ["ai", "tool"]
    assert await answers(run_id) == [ANSWER]
    assert await store.get_state(run_id) is RunState.COMPLETED  # the hit survived the crash


async def test_resume_after_a_crash_while_streaming_discards_the_step_and_saves_one_answer(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run()
    gate = Gate(park_at=4)  # three deltas streamed (one flush at 60 ms), then the crash
    first = ScriptedChatModel(turns=[answer("The ", "renewal ", "is ", "March")], sleep=gate.sleep)
    await crash(start(make_loop(first, clock=gate.clock), scope, run_id), gate.parked)
    streamed = [e for e in await store.events_after(run_id, 0) if isinstance(e, MessageDelta)]
    assert streamed

    await resume(make_loop(ScriptedChatModel(turns=[answer(ANSWER)])), scope, run_id)

    events = await store.events_after(run_id, 0)
    discarded = [e for e in events if isinstance(e, StepDiscarded)]
    assert [(e.step_id, e.reason) for e in discarded] == [(streamed[0].step_id, "interrupted")]
    assert len([e for e in events if isinstance(e, MessageCompleted)]) == 1
    assert await answers(run_id) == [ANSWER]


async def test_resume_with_one_of_two_tool_calls_answered_runs_only_the_other(
    store: RunStore,
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
    registry: ToolRegistry,
    answers: Answers,
    checkpointer: BaseCheckpointSaver[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes = NotesTool(park_on="b")
    a_saved = on_result_saved(monkeypatch, checkpointer, "a")
    registry.register(notes.definition())
    run_id = await new_run()
    model = ScriptedChatModel(turns=[calls("a", "b")])
    task = start(make_loop(model, offer=OFFER), scope, run_id)
    await wait_for(notes.parked)
    await wait_for(a_saved)  # "a" runs in parallel with "b"; its result is stored
    await crash(task, notes.parked)

    notes.park_on = None
    resumed = ScriptedChatModel(turns=[answer(ANSWER)])
    await resume(make_loop(resumed, offer=OFFER), scope, run_id)

    assert sorted(notes.seen) == ["a", "b", "b"]  # "a" once, "b" again after the crash
    assert notes.seen[-1] == "b"
    tail = resumed.calls[0][-3:]
    assert [(m.type, call_id(m)) for m in tail] == [
        ("ai", None),
        ("tool", "a"),
        ("tool", "b"),
    ]
    assert await answers(run_id) == [ANSWER]


async def test_a_run_that_crashed_while_running_before_any_checkpoint_resumes(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run()
    await store.transition(run_id, RunState.RUNNING)

    await make_loop(ScriptedChatModel(turns=[answer("I don't know.")])).execute(
        scope[0], run_id, cancel=asyncio.Event()
    )

    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS
    assert await answers(run_id) == ["I don't know."]


async def never(seconds: float) -> None:
    del seconds
    await asyncio.Event().wait()


async def test_cancel_mid_stream_ends_the_run_cancelled(
    db: async_sessionmaker[AsyncSession],
    bus: EventBus,
    store_for: Callable[[uuid.UUID], RunStore],
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
    answers: Answers,
) -> None:
    run_id = await new_run()
    gate = Gate(park_at=3)
    model = ScriptedChatModel(turns=[answer("The ", "renewal ", "is ", "March")], sleep=gate.sleep)
    loop = make_loop(model, clock=gate.clock)
    supervisor = RunSupervisor(store_for, loop, factory=db, owner_id="test", sleep=never)
    queue = bus.subscribe(run_id)
    try:
        await supervisor.submit(scope[0], run_id)
        await wait_for(gate.parked)
        assert await supervisor.cancel(scope[0], run_id)
        gate.release.set()
        async with asyncio.timeout(WAIT):
            while not isinstance(event := await queue.get(), RunCompleted):
                assert event is not None
    finally:
        await supervisor.shutdown()

    assert event.outcome == "cancelled"
    assert await answers(run_id) == []
