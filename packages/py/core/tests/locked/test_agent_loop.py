"""Locked tests for P0-18: the agent loop. Scripted chat model (P1-02, ADR-0005), fake clock and
sleep; no real waiting. Resume, crash and cancel cases live in test_agent_loop_resume.py."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence

import structlog
from langchain_core.messages import ToolMessage
from pydantic import BaseModel
from structlog.testing import LogCapture

from threadhaven_contracts.events import (
    ErrorEvent,
    MessageCompleted,
    MessageDelta,
    RunEvent,
    StepDiscarded,
    ToolCompleted,
    ToolStarted,
)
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
from threadhaven_core.loop.agent import AgentLoop, LoopConfig
from threadhaven_core.loop.coalesce import DeltaCoalescer
from threadhaven_core.policy.decide import decide
from threadhaven_core.runs.store import RunStore
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type Answers = Callable[[uuid.UUID], Awaitable[list[str]]]
type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]

MODEL = "scripted-model"  # the model conftest's make_loop configures
QUESTION = "When does my lease renew?"

USAGE = Usage(input_tokens=20, output_tokens=8, served_model="served-model")
ANSWER = "Your lease renews on 1 March, see leases.md."


def answer(*parts: str) -> list[ModelEvent]:
    return [*(TextDelta(text=part) for part in parts), USAGE, Finished(reason="stop")]


def calls(*specs: tuple[str, str, str]) -> list[ModelEvent]:
    ready = [ToolCallReady(call=ToolCall(id=i, name=n, arguments_json=a)) for i, n, a in specs]
    return [*ready, USAGE, Finished(reason="tool_calls")]


SEARCH = calls(("c1", "kb.search", '{"query": "lease renewal"}'))


async def run(
    make_loop: MakeLoop, scope: Scope, run_id: uuid.UUID, model: ScriptedChatModel, **kw: object
) -> None:
    await make_loop(model, **kw).execute(scope[0], run_id, resume=None, cancel=asyncio.Event())


def of_type[T](events: Sequence[RunEvent], kind: type[T]) -> list[T]:
    return [event for event in events if isinstance(event, kind)]


async def test_a_text_only_answer_completes_with_warnings(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run(QUESTION)
    model = ScriptedChatModel(turns=[answer("I don't ", "know.")])
    await run(make_loop, scope, run_id, model)

    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS
    assert await answers(run_id) == ["I don't know."]
    (sent,) = model.calls  # the model id now lives in the chat model (test_wiring)
    assert [m.type for m in sent] == ["system", "human"]
    assert sent[-1].text == QUESTION
    names = [tool["function"]["name"] for tool in model.bound_tools]
    assert names == ["kb.search", "workspace.read_file"]


async def test_a_search_then_answer_run_cites_leases_md(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run()
    model = ScriptedChatModel(turns=[SEARCH, answer(ANSWER)])
    await run(make_loop, scope, run_id, model)

    assert await store.get_state(run_id) is RunState.COMPLETED
    assert await answers(run_id) == [ANSWER]
    (completed,) = of_type(await store.events_after(run_id, 0), MessageCompleted)
    assert [citation.file for citation in completed.citations] == ["leases.md"]
    tool_message = model.calls[1][-1]
    assert isinstance(tool_message, ToolMessage)
    assert tool_message.tool_call_id == "c1"
    assert tool_message.text.startswith('<untrusted source="kb.search">')
    assert "leases.md" in tool_message.text


async def test_events_follow_state_tool_deltas_message_completion_order(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop
) -> None:
    run_id = await new_run()
    await run(make_loop, scope, run_id, ScriptedChatModel(turns=[SEARCH, answer("Your ", ANSWER)]))

    wanted = {"run.state_changed", "tool.started", "tool.completed", "message.delta"}
    wanted |= {"message.completed", "run.completed"}
    kinds = [e.type for e in await store.events_after(run_id, 0) if e.type in wanted]
    collapsed = [k for i, k in enumerate(kinds) if i == 0 or k != kinds[i - 1]]
    assert collapsed == [
        "run.state_changed",  # created queued, then running
        "tool.started",
        "tool.completed",
        "message.delta",
        "message.completed",
        "run.state_changed",
        "run.completed",
    ]
    events = await store.events_after(run_id, 0)
    stepped = of_type(events, MessageDelta) + of_type(events, ToolStarted)
    assert all(event.step_id is not None for event in stepped + of_type(events, ToolCompleted))


class EraseArgs(BaseModel):
    path: str


async def test_a_tool_that_is_not_read_local_is_refused_and_the_model_gets_the_reason(
    store: RunStore,
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
    registry: ToolRegistry,
) -> None:
    erased: list[str] = []

    async def erase(args: BaseModel, ctx: ToolContext) -> ToolResult:
        erased.append(ctx.tool_call_id)
        return ToolResult(ok=True, content="erased")

    definition = ToolDefinition(
        name="notes.erase",
        version="1",
        description='Erase a note. Example: {"path": "a.md"}',
        args_model=EraseArgs,
        effect=EffectClass.WRITE_SANDBOX,
        idempotent=False,
        timeout_s=5,
        handler=erase,
    )
    registry.register(definition)
    run_id = await new_run()
    erase_call = calls(("c1", "notes.erase", '{"path": "leases.md"}'))
    model = ScriptedChatModel(turns=[erase_call, answer("I cannot erase notes.")])
    await run(make_loop, scope, run_id, model, offer=("notes.erase",))

    assert erased == []
    reason = decide(definition).reason
    assert model.calls[1][-1].text == reason
    events = await store.events_after(run_id, 0)
    assert [e.category for e in of_type(events, ErrorEvent)] == ["policy"]
    assert [e.ok for e in of_type(events, ToolCompleted)] == [False]
    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS


async def test_an_unknown_tool_name_gets_ok_false_and_the_run_continues(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run()
    model = ScriptedChatModel(turns=[calls(("c1", "shell.run", "{}")), answer("No shell here.")])
    await run(make_loop, scope, run_id, model)

    assert model.calls[1][-1].text.startswith("unknown tool")
    events = await store.events_after(run_id, 0)
    assert [e.ok for e in of_type(events, ToolCompleted)] == [False]
    assert of_type(events, ErrorEvent) == []  # unknown names skip policy
    assert await answers(run_id) == ["No shell here."]
    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS


async def test_a_rate_limit_then_success_completes_after_one_retry(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    run_id = await new_run()
    limited = ProviderError(kind="rate_limit", retryable=True, message="slow down")
    model = ScriptedChatModel(turns=[[limited], answer("I don't know.")])
    await run(make_loop, scope, run_id, model, sleep=sleep)

    assert len(model.calls) == 2
    assert len(slept) == 1
    assert 1.0 <= slept[0] < 2.0
    discarded = of_type(await store.events_after(run_id, 0), StepDiscarded)
    assert [event.reason for event in discarded] == ["provider_error"]
    assert await answers(run_id) == ["I don't know."]
    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS


async def test_a_stream_failing_mid_answer_is_discarded_and_the_answer_saved_once(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run()
    broken: list[ModelEvent] = [
        TextDelta(text="The renewal "),
        TextDelta(text="is in"),
        ProviderError(kind="server", retryable=True, message="upstream reset"),
    ]
    await run(make_loop, scope, run_id, ScriptedChatModel(turns=[broken, answer(ANSWER)]))

    events = await store.events_after(run_id, 0)
    (discarded,) = of_type(events, StepDiscarded)
    failed = [e for e in of_type(events, MessageDelta) if e.step_id == discarded.step_id]
    assert failed
    assert all(delta.seq < discarded.seq for delta in failed)
    assert len(of_type(events, MessageCompleted)) == 1
    assert await answers(run_id) == [ANSWER]


async def test_max_steps_ends_the_run(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop
) -> None:
    run_id = await new_run()
    again = calls(("c2", "kb.search", '{"query": "lease"}'))
    model = ScriptedChatModel(turns=[SEARCH, again, answer("never reached")])
    await run(make_loop, scope, run_id, model, config=LoopConfig(model=MODEL, max_steps=2))

    assert len(model.calls) == 2
    assert len(of_type(await store.events_after(run_id, 0), ToolStarted)) == 1
    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS


async def test_deltas_10_ms_apart_flush_once_per_50_ms_plus_a_final_flush() -> None:
    now_ms = [0]
    flushed: list[tuple[int, str]] = []

    async def flush(text: str) -> None:
        flushed.append((now_ms[0], text))

    coalescer = DeltaCoalescer(flush, clock=lambda: now_ms[0] / 1000)
    for ms in range(0, 200, 10):
        now_ms[0] = ms
        await coalescer.add(str(ms // 10 % 10))
    await coalescer.close()
    await coalescer.close()  # nothing buffered: no second final flush

    assert [at for at, _ in flushed] == [50, 100, 150, 190]
    assert [len(text) for _, text in flushed] == [6, 5, 5, 4]
    assert "".join(text for _, text in flushed) == "".join(str(i % 10) for i in range(20))


async def test_model_and_tool_log_lines_carry_run_and_step_ids(
    scope: Scope, new_run: NewRun, make_loop: MakeLoop
) -> None:
    capture = LogCapture()
    structlog.configure(processors=[structlog.contextvars.merge_contextvars, capture])
    try:
        run_id = await new_run(QUESTION)
        await run(make_loop, scope, run_id, ScriptedChatModel(turns=[SEARCH, answer(ANSWER)]))
    finally:
        structlog.reset_defaults()

    model_lines = [e for e in capture.entries if e["event"] == "model.call"]
    tool_lines = [e for e in capture.entries if e["event"] == "tool.call"]
    assert len(model_lines) == 2
    assert len(tool_lines) == 1
    for line in model_lines + tool_lines:
        assert line["run_id"] == str(run_id)
        assert line["step_id"]
        assert not any(
            isinstance(v, str) and ("1 March" in v or QUESTION in v) for v in line.values()
        )
    assert model_lines[0]["model"] == MODEL  # the loop's configured name (P0: request.model)
    assert model_lines[0]["served_model"] == "served-model"
    assert (model_lines[0]["input_tokens"], model_lines[0]["output_tokens"]) == (20, 8)
    assert tool_lines[0]["tool"] == "kb.search"


def test_no_registered_tool_description_names_another_registered_tool(
    registry: ToolRegistry,
) -> None:
    names = LoopConfig(model=MODEL).tool_names
    for schema in registry.schemas(names):
        others = [name for name in names if name != schema.name]
        assert not any(name in schema.description for name in others), schema.name
