"""Branch tests for the loop paths the locked tests do not reach: many parallel calls fit the
step limit, a classifier that raises, a store failure mid-stream, a cancel before a tool node,
terminal_error and redact_keys. P1-03: graph states are seeded through the checkpointer."""

import asyncio
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages.tool import tool_call

from packages.py.core.tests.test_loop_runs_extra import ANSWER, World, execute
from packages.py.core.tests.test_loop_runs_extra import world as world
from threadhaven_contracts.events import ErrorEvent, StepDiscarded, ToolStarted
from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ProviderError,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import AgentLoop, LoopConfig
from threadhaven_core.loop.graph import LoopState, initial_state
from threadhaven_core.loop.redact import redact_keys
from threadhaven_core.loop.terminals import terminal_error
from threadhaven_core.runs.store import RunStore
from threadhaven_providers.scripted_chat import ScriptedChatModel

USAGE = Usage(input_tokens=1, output_tokens=1)


def read_calls(count: int) -> list[ModelEvent]:
    calls: list[ModelEvent] = [
        ToolCallReady(
            call=ToolCall(id=f"c{i}", name="workspace.read_file", arguments_json='{"path": "a"}')
        )
        for i in range(count)
    ]
    return [*calls, USAGE, Finished(reason="tool_calls")]


async def errors(world: World, run_id: Any) -> list[tuple[str, str]]:  # noqa: ANN401
    events = await world.store().events_after(run_id, 0)
    return [(e.category, e.message) for e in events if isinstance(e, ErrorEvent)]


async def test_forty_parallel_calls_in_a_turn_fit_the_graph_step_limit(world: World) -> None:
    run_id = await world.new_run()
    model = ScriptedChatModel(turns=[read_calls(40), ANSWER])  # the calls share one graph step

    await execute(world, world.loop(model, max_steps=2), run_id)

    assert await errors(world, run_id) == []
    started = [e for e in await world.store().events_after(run_id, 0) if isinstance(e, ToolStarted)]
    assert len(started) == 40
    assert await world.store().get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS


async def test_a_classifier_that_raises_fails_the_run_as_internal(world: World) -> None:
    def broken_classifier(exc: BaseException) -> ProviderError | None:
        raise KeyError("classifier bug")

    run_id = await world.new_run()
    denied = ProviderError(kind="auth", retryable=False, message="no")
    loop = AgentLoop(
        chat_model=ScriptedChatModel(turns=[[denied]]),
        classify_error=broken_classifier,
        registry=world.registry,
        store_for=lambda _: world.store(),
        config=LoopConfig(model="m", tool_names=("workspace.read_file",)),
        workspace_dir=world.tmp_path,
        checkpointer=world.checkpointer,
    )

    await execute(world, loop, run_id)

    assert await errors(world, run_id) == [("internal", "model call failed: ScriptedProviderError")]


async def test_a_store_failure_mid_stream_discards_the_step_and_propagates(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = RunStore.append

    async def append(self: RunStore, run_id: Any, kind: str, *args: Any, **kw: Any) -> Any:  # noqa: ANN401
        if kind == "message.delta":
            raise OSError("disk full")
        return await original(self, run_id, kind, *args, **kw)

    monkeypatch.setattr(RunStore, "append", append)
    run_id = await world.new_run()

    with pytest.raises(OSError, match="disk full"):
        await execute(world, world.loop(ScriptedChatModel(turns=[ANSWER])), run_id)

    events = await world.store().events_after(run_id, 0)
    assert [e.reason for e in events if isinstance(e, StepDiscarded)] == ["interrupted"]


async def test_a_cancel_before_a_tool_node_runs_no_tool(world: World) -> None:
    run_id = await world.new_run()
    await world.store().transition(run_id, RunState.RUNNING)
    call = tool_call(name="workspace.read_file", args={"path": "a"}, id="c1")
    await world.seed(run_id, [HumanMessage(content="Question?"), AIMessage("", tool_calls=[call])])
    cancel = asyncio.Event()
    cancel.set()

    await execute(world, world.loop(ScriptedChatModel(turns=[])), run_id, cancel=cancel)

    events = await world.store().events_after(run_id, 0)
    assert [e for e in events if isinstance(e, ToolStarted)] == []
    assert await world.store().get_state(run_id) is RunState.RUNNING  # the supervisor settles


def state_with(error: dict[str, Any] | None) -> LoopState:
    return {**initial_state([HumanMessage(content="q")]), "error": error}


@pytest.mark.parametrize(
    "error", [None, {"category": "policy", "message": "x", "retryable": False}]
)
def test_terminal_error_refuses_a_missing_or_foreign_error(error: dict[str, Any] | None) -> None:
    with pytest.raises(AssertionError, match="terminal node"):
        terminal_error(state_with(error=error), "provider", "internal")


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Incorrect API key provided: sk-proj-AbC123_x-y.", "sk-proj-AbC123_x-y"),
        ("key sk_live_0123456789 refused", "sk_live_0123456789"),
        ("Authorization: Bearer abc.def-123 rejected", "abc.def-123"),
        ("authorization: bearer lower-case-token", "lower-case-token"),
    ],
)
def test_redact_keys_masks_key_like_words_and_keeps_the_rest(text: str, secret: str) -> None:
    redacted = redact_keys(text)

    assert secret not in redacted
    assert "***" in redacted
    assert redacted.split("***")[0] == text.split(secret)[0]


def test_redact_keys_leaves_ordinary_text_alone() -> None:
    text = "task-runner failed: disk full, risk_score 0.4"
    assert redact_keys(text) == text
