"""Locked tests for P1-03 (ADR-0005): every unanswered tool call is its own LangGraph task (a Send
to the tool node), so the calls of one model turn run in parallel, each through policy and the
registry, each as its own step; a call whose arguments are not JSON is answered ok=False and the
other calls still run. The crash-between-calls case lives in test_agent_loop_resume.py."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence

from langchain_core.messages import ToolMessage

from threadhaven_contracts.events import MessageCompleted, RunEvent, ToolCompleted, ToolStarted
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
from threadhaven_core.runs.store import RunStore
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]

USAGE = Usage(input_tokens=20, output_tokens=8)


def calls(*specs: tuple[str, str]) -> list[ModelEvent]:
    ready = [
        ToolCallReady(call=ToolCall(id=call_id, name="kb.search", arguments_json=arguments))
        for call_id, arguments in specs
    ]
    return [*ready, USAGE, Finished(reason="tool_calls")]


def answer(text: str) -> list[ModelEvent]:
    return [TextDelta(text=text), USAGE, Finished(reason="stop")]


def of_type[T](events: Sequence[RunEvent], kind: type[T]) -> list[T]:
    return [event for event in events if isinstance(event, kind)]


def results(messages: Sequence[object]) -> dict[str, str]:
    return {m.tool_call_id: m.text for m in messages if isinstance(m, ToolMessage)}


async def run(
    make_loop: MakeLoop, scope: Scope, run_id: uuid.UUID, model: ScriptedChatModel
) -> None:
    await make_loop(model).execute(scope[0], run_id, cancel=asyncio.Event())


async def test_two_calls_of_one_turn_run_as_two_steps_and_both_files_are_cited(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop
) -> None:
    run_id = await new_run()
    both = calls(("c1", '{"query": "lease renewal"}'), ("c2", '{"query": "oil change"}'))
    model = ScriptedChatModel(turns=[both, answer("See leases.md and car.md.")])

    await run(make_loop, scope, run_id, model)

    events = await store.events_after(run_id, 0)
    started = of_type(events, ToolStarted)
    assert sorted(event.tool_call_id for event in started) == ["c1", "c2"]
    assert len({event.step_id for event in started}) == 2  # one step per call
    assert [e.ok for e in of_type(events, ToolCompleted)] == [True, True]
    seen = results(model.calls[1])
    assert sorted(seen) == ["c1", "c2"]
    assert "leases.md" in seen["c1"]
    assert "car.md" in seen["c2"]
    (completed,) = of_type(events, MessageCompleted)
    assert sorted(citation.file for citation in completed.citations) == ["car.md", "leases.md"]
    assert await store.get_state(run_id) is RunState.COMPLETED


async def test_a_call_whose_arguments_are_not_json_is_answered_and_the_other_still_runs(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop
) -> None:
    run_id = await new_run()
    mixed = calls(("bad", "not json at all"), ("good", '{"query": "lease renewal"}'))
    model = ScriptedChatModel(turns=[mixed, answer("See leases.md.")])

    await run(make_loop, scope, run_id, model)

    events = await store.events_after(run_id, 0)
    ok = {event.tool_call_id: event.ok for event in of_type(events, ToolCompleted)}
    assert ok == {"bad": False, "good": True}
    seen = results(model.calls[1])
    assert seen["bad"].startswith("invalid arguments")
    assert "leases.md" in seen["good"]
    assert await store.get_state(run_id) is RunState.COMPLETED
