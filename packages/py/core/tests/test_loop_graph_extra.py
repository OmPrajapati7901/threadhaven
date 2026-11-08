"""Branch tests for the P1-02 loop paths the locked tests do not reach: the graph step limit, a
classifier that raises, a store failure mid-stream, a cancel before a tool node, invalid calls
in the routes, terminal_error and redact_keys."""

import asyncio
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage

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
from threadhaven_core.loop.agent import GRAPH_STEPS_PER_TURN, AgentLoop, LoopConfig, terminal_error
from threadhaven_core.loop.graph import GRAPH_STATE_VERSION, LoopState, route_next
from threadhaven_core.loop.redact import redact_keys
from threadhaven_core.runs.store import Checkpoint, RunStore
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


async def test_passing_the_graph_step_limit_fails_the_run_with_an_error_event(
    world: World,
) -> None:
    run_id = await world.new_run()
    limit = GRAPH_STEPS_PER_TURN * 2 + 8  # max_steps=2
    model = ScriptedChatModel(turns=[read_calls(limit + 1), ANSWER])  # one tool node per call

    await execute(world, world.loop(model, max_steps=2), run_id)

    assert await errors(world, run_id) == [
        ("internal", f"the run passed its graph step limit ({limit})")
    ]
    assert await world.store().get_state(run_id) is RunState.FAILED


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
    call = {"id": "c1", "name": "workspace.read_file", "arguments_json": '{"path": "a"}'}
    messages = [
        {"role": "user", "content": "Question?"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
    ]
    resume = Checkpoint(step_idx=1, data={"messages": messages, "sources": []})
    cancel = asyncio.Event()
    cancel.set()

    await execute(
        world, world.loop(ScriptedChatModel(turns=[])), run_id, resume=resume, cancel=cancel
    )

    events = await world.store().events_after(run_id, 0)
    assert [e for e in events if isinstance(e, ToolStarted)] == []
    assert await world.store().get_state(run_id) is RunState.RUNNING  # the supervisor settles


def state_with(*messages: Any, error: dict[str, Any] | None = None) -> LoopState:  # noqa: ANN401
    return {
        "v": GRAPH_STATE_VERSION,
        "messages": list(messages),
        "sources": [],
        "answer_step": None,
        "outcome": None,
        "error": error,
    }


def test_an_invalid_call_is_still_an_unanswered_call() -> None:
    broken = AIMessage(
        content="",
        invalid_tool_calls=[{"id": "c1", "name": "kb.search", "args": "{", "error": None}],
    )

    assert route_next(state_with(HumanMessage(content="q"), broken), max_steps=8) == "tool"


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
