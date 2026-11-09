"""Branch tests for the P1-03 review fixes: a restored state must hold the shapes we wrote, an
answer wins over the step reserve, a terminal error is written once across a resume, a tool step
is discarded when a store write fails, and parallel tool tasks may all report a cancel."""

import asyncio
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages.tool import tool_call

from packages.py.core.tests.test_loop_runs_extra import ANSWER, World, execute
from packages.py.core.tests.test_loop_runs_extra import world as world
from threadhaven_contracts.events import ErrorEvent, StepDiscarded, ToolStarted
from threadhaven_contracts.model_io import Finished, ModelEvent, ToolCall, ToolCallReady, Usage
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import restored
from threadhaven_core.loop.graph import STEP_RESERVE, initial_state, route_next
from threadhaven_core.runs.store import RunStore
from threadhaven_providers.scripted_chat import ScriptedChatModel

USAGE = Usage(input_tokens=1, output_tokens=1)
LEASES = {"file": "leases.md", "snippet": "s"}


def read_calls(*ids: str) -> list[ModelEvent]:
    calls: list[ModelEvent] = [
        ToolCallReady(
            call=ToolCall(id=i, name="workspace.read_file", arguments_json='{"path": "a"}')
        )
        for i in ids
    ]
    return [*calls, USAGE, Finished(reason="tool_calls")]


@pytest.mark.parametrize(
    ("values", "ok"),
    [
        ({"messages": [HumanMessage(content="q")], "sources": [LEASES]}, True),
        ({"messages": [{"type": "human", "content": "q"}], "sources": []}, False),  # blocked type
        ({"messages": [HumanMessage(content="q")], "sources": [{"snippet": "s"}]}, False),
        ({"messages": "q", "sources": []}, False),
        ({"sources": []}, False),
    ],
)
def test_restored_accepts_only_the_shapes_we_wrote(values: dict[str, Any], ok: bool) -> None:
    assert restored(values) is ok


def test_an_answer_wins_over_the_step_reserve() -> None:
    state = initial_state([HumanMessage(content="q"), AIMessage(content="It renews.")])
    state["remaining_steps"] = STEP_RESERVE

    assert route_next(state, max_steps=8) == "finish"


async def test_a_terminal_error_already_written_before_a_crash_is_not_written_again(
    world: World,
) -> None:
    run_id = await world.new_run()
    message = "max_steps (1) reached before a final answer"
    await world.store().append(
        run_id, "error", {"category": "budget", "message": message, "retryable": False}
    )
    model = ScriptedChatModel(turns=[read_calls("c1"), ANSWER])

    await execute(world, world.loop(model, max_steps=1), run_id)

    events = await world.store().events_after(run_id, 0)
    assert [e.message for e in events if isinstance(e, ErrorEvent)] == [message]
    assert await world.store().get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS


async def test_a_store_failure_in_a_tool_step_discards_the_step_and_propagates(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = RunStore.append

    async def append(self: RunStore, run_id: Any, kind: str, *args: Any, **kw: Any) -> Any:  # noqa: ANN401
        if kind == "tool.started":
            raise OSError("disk full")
        return await original(self, run_id, kind, *args, **kw)

    monkeypatch.setattr(RunStore, "append", append)
    run_id = await world.new_run()
    model = ScriptedChatModel(turns=[read_calls("c1"), ANSWER])

    with pytest.raises(OSError, match="disk full"):
        await execute(world, world.loop(model), run_id)

    events = await world.store().events_after(run_id, 0)
    assert [e.reason for e in events if isinstance(e, StepDiscarded)] == ["interrupted"]


async def test_parallel_tool_tasks_may_all_report_the_cancel(world: World) -> None:
    run_id = await world.new_run()
    await world.store().transition(run_id, RunState.RUNNING)
    calls = [tool_call(name="workspace.read_file", args={"path": "a"}, id=i) for i in ("a", "b")]
    await world.seed(run_id, [HumanMessage(content="Question?"), AIMessage("", tool_calls=calls)])
    cancel = asyncio.Event()
    cancel.set()

    await execute(world, world.loop(ScriptedChatModel(turns=[])), run_id, cancel=cancel)

    events = await world.store().events_after(run_id, 0)
    assert [e for e in events if isinstance(e, ToolStarted)] == []
    assert await world.store().get_state(run_id) is RunState.RUNNING  # the supervisor settles
