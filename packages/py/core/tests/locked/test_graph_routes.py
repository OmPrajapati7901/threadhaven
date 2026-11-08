"""Locked tests for P1-02 (ADR-0005): the routes of the agent graph, the graph wired with stub
nodes, and the real tool node answering one call per step (each call its own checkpoint)."""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph.graph ships no type information; ADR-0005)

import asyncio
import uuid
from collections.abc import Callable
from typing import Any, Literal

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition
from threadhaven_core.loop.agent import AgentLoop
from threadhaven_core.loop.graph import (
    GRAPH_STATE_VERSION,
    LoopState,
    Node,
    Nodes,
    build_graph,
    route_after_model,
    route_next,
)
from threadhaven_core.runs.store import RunStore
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Outcome = Literal["budget", "failed", "cancelled"] | None
type MakeLoop = Callable[..., AgentLoop]

SYSTEM = SystemMessage(content="system")
ASK = HumanMessage(content="When does my lease renew?")
TEXT = AIMessage(content="It renews on 1 March.")


def asks(*ids: str) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": "notes.find", "args": {}, "id": i} for i in ids]
    )


def result(call_id: str) -> ToolMessage:
    return ToolMessage(content="ok", tool_call_id=call_id)


def state(*messages: AnyMessage, outcome: Outcome = None) -> LoopState:
    return {
        "v": GRAPH_STATE_VERSION,
        "messages": list(messages),
        "sources": [],
        "answer_step": None,
        "outcome": outcome,
        "error": None,
    }


STOP = "stop_max_steps"
NEXT_ROWS: list[tuple[str, LoopState, int, str]] = [
    ("start of a run", state(SYSTEM, ASK), 8, "model"),
    ("an answer", state(SYSTEM, ASK, TEXT), 8, "finish"),
    ("an unanswered call", state(SYSTEM, ASK, asks("a")), 8, "tool"),
    ("one of two answered", state(SYSTEM, ASK, asks("a", "b"), result("a")), 8, "tool"),
    ("every call answered", state(SYSTEM, ASK, asks("a"), result("a")), 8, "model"),
    ("calls at max_steps", state(SYSTEM, ASK, asks("a"), result("a"), asks("b")), 2, STOP),
    ("turns after the last human", state(SYSTEM, ASK, TEXT, ASK, asks("a")), 1, STOP),
    ("earlier turns do not count", state(SYSTEM, ASK, TEXT, ASK, asks("a")), 2, "tool"),
    ("cancelled before a tool", state(SYSTEM, ASK, asks("a"), outcome="cancelled"), 8, "__end__"),
    ("cancelled after an answer", state(SYSTEM, ASK, TEXT, outcome="cancelled"), 8, "__end__"),
]  # fmt: skip


@pytest.mark.parametrize(("case", "given", "max_steps", "route"), NEXT_ROWS)
def test_route_next(case: str, given: LoopState, max_steps: int, route: str) -> None:
    assert route_next(given, max_steps=max_steps) == route, case


AFTER_MODEL_ROWS: list[tuple[LoopState, str]] = [
    (state(SYSTEM, ASK, outcome="budget"), "stop_budget"),
    (state(SYSTEM, ASK, outcome="failed"), "fail"),
    (state(SYSTEM, ASK, outcome="cancelled"), "__end__"),
    (state(SYSTEM, ASK, TEXT), "finish"),
    (state(SYSTEM, ASK, asks("a")), "tool"),
    (state(SYSTEM, ASK, asks("a"), result("a"), asks("b")), "stop_max_steps"),
]


@pytest.mark.parametrize(("given", "route"), AFTER_MODEL_ROWS)
def test_route_after_model(given: LoopState, route: str) -> None:
    assert route_after_model(given, max_steps=2) == route


class Stubs:
    """Stub nodes that record each visit; the model plays `replies` in order and the tool node
    answers the first unanswered call, as the real one does."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.visits: list[str] = []
        self.replies = list(replies)

    def nodes(self) -> Nodes:
        return Nodes(
            model=self.node("model", self.model),
            tool=self.node("tool", self.tool),
            finish=self.node("finish"),
            stop_max_steps=self.node("stop_max_steps"),
            stop_budget=self.node("stop_budget"),
            fail=self.node("fail"),
        )

    def node(self, name: str, body: Callable[[LoopState], dict[str, Any]] | None = None) -> Node:
        async def visit(state: LoopState) -> dict[str, Any]:
            self.visits.append(name)
            return body(state) if body else {}

        return visit

    def model(self, state: LoopState) -> dict[str, Any]:
        return self.replies.pop(0)

    def tool(self, state: LoopState) -> dict[str, Any]:
        answered = {m.tool_call_id for m in state["messages"] if isinstance(m, ToolMessage)}
        last = next(m for m in reversed(state["messages"]) if isinstance(m, AIMessage))
        call = next(c for c in last.tool_calls if c["id"] not in answered)
        return {"messages": [result(str(call["id"]))]}


async def visits_of(stubs: Stubs, start: LoopState, max_steps: int = 8) -> list[str]:
    graph = build_graph(stubs.nodes(), max_steps=max_steps).compile()
    await graph.ainvoke(start, {"recursion_limit": 4 * max_steps + 8})
    return stubs.visits


async def test_two_calls_take_two_tool_node_runs_then_the_answer_finishes() -> None:
    stubs = Stubs({"messages": [asks("a", "b")]}, {"messages": [TEXT]})

    assert await visits_of(stubs, state(SYSTEM, ASK)) == [
        "model",
        "tool",
        "tool",
        "model",
        "finish",
    ]


async def test_a_resume_with_an_unanswered_call_starts_at_the_tool_node() -> None:
    stubs = Stubs({"messages": [TEXT]})

    visits = await visits_of(stubs, state(SYSTEM, ASK, asks("a", "b"), result("a")))

    assert visits == ["tool", "model", "finish"]


async def test_max_steps_stops_before_the_tool_node() -> None:
    stubs = Stubs({"messages": [asks("a")]})

    assert await visits_of(stubs, state(SYSTEM, ASK), max_steps=1) == ["model", "stop_max_steps"]


@pytest.mark.parametrize(
    ("outcome", "terminal"),
    [("budget", ["stop_budget"]), ("failed", ["fail"]), ("cancelled", [])],
)
async def test_a_model_outcome_routes_to_its_terminal_node(
    outcome: Outcome, terminal: list[str]
) -> None:
    stubs = Stubs({"outcome": outcome})

    assert await visits_of(stubs, state(SYSTEM, ASK)) == ["model", *terminal]


class NoArgs(BaseModel):
    pass


async def test_the_tool_node_checkpoints_each_call_before_the_next_runs(
    store: RunStore,
    scope: tuple[uuid.UUID, uuid.UUID],
    new_run: Callable[..., Any],
    make_loop: MakeLoop,
    registry: ToolRegistry,
) -> None:
    run_id: uuid.UUID = await new_run()
    answered_before: dict[str, list[str | None]] = {}

    async def handle(args: BaseModel, ctx: ToolContext) -> ToolResult:
        checkpoint = await store.last_checkpoint(run_id)
        messages: list[dict[str, Any]] = checkpoint.data["messages"] if checkpoint else []
        answered_before[ctx.tool_call_id] = [
            m["tool_call_id"] for m in messages if m["role"] == "tool"
        ]
        return ToolResult(ok=True, content=f"found {ctx.tool_call_id}")

    registry.register(
        ToolDefinition(
            name="notes.find",
            version="1",
            description="Find notes. Example: {}",
            args_model=NoArgs,
            effect=EffectClass.READ_LOCAL,
            idempotent=True,
            timeout_s=5,
            handler=handle,
        )
    )
    usage = Usage(input_tokens=5, output_tokens=2)
    two_calls: list[ModelEvent] = [
        *(ToolCallReady(call=ToolCall(id=i, name="notes.find", arguments_json="{}")) for i in "ab"),
        usage,
        Finished(reason="tool_calls"),
    ]
    reply: list[ModelEvent] = [TextDelta(text="Done."), usage, Finished(reason="stop")]
    loop = make_loop(ScriptedChatModel(turns=[two_calls, reply]), offer=("notes.find",))
    await loop.execute(scope[0], run_id, resume=None, cancel=asyncio.Event())

    assert answered_before == {"a": [], "b": ["a"]}
    events = await store.events_after(run_id, 0)
    tool_steps = [e.step_id for e in events if e.type == "tool.started"]
    assert len(tool_steps) == len(set(tool_steps)) == 2
