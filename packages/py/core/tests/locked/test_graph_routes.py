"""Locked tests for P1-02 (ADR-0005): the routes of the agent graph and the graph wired with stub
nodes. P1-03: LangChain-native state with LangGraph's RemainingSteps; every unanswered call is
its own Send to the tool node (parallel tasks); stub nodes take (state, runtime)."""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph.graph ships no type information; ADR-0005)

from collections.abc import Callable
from typing import Any, Literal

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.tool import invalid_tool_call, tool_call
from langgraph.runtime import Runtime
from langgraph.types import Send

from threadhaven_core.loop.context import RunContext
from threadhaven_core.loop.graph import (
    GRAPH_STATE_VERSION,
    STEP_RESERVE,
    LoopState,
    Nodes,
    StateNode,
    TaskNode,
    build_graph,
    route_after_model,
    route_next,
)
from threadhaven_core.loop.history import ToolTask

type Outcome = Literal["budget", "failed", "cancelled"] | None

SYSTEM = SystemMessage(content="system")
ASK = HumanMessage(content="When does my lease renew?")
TEXT = AIMessage(content="It renews on 1 March.")
ROOM = 25  # remaining steps far from the reserve


def asks(*ids: str) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[tool_call(name="notes.find", args={}, id=i) for i in ids]
    )


def broken(call_id: str) -> AIMessage:
    call = invalid_tool_call(name="kb.search", args='{"query": "lea', id=call_id, error=None)
    return AIMessage(content="", invalid_tool_calls=[call])


def result(call_id: str) -> ToolMessage:
    return ToolMessage(content="ok", tool_call_id=call_id)


def state(*messages: AnyMessage, outcome: Outcome = None, remaining: int = ROOM) -> LoopState:
    return LoopState(
        messages=list(messages),
        v=GRAPH_STATE_VERSION,
        sources=[],
        answer_step=None,
        outcome=outcome,
        error=None,
        remaining_steps=remaining,
    )


def shown(route: str | list[Send]) -> str | list[str]:
    """A route as text: a node name, or "tool:<call id>" per Send."""
    if isinstance(route, str):
        return route
    assert all(send.node == "tool" for send in route)
    return [f"tool:{send.arg['id']}" for send in route]


STOP, LIMIT, END = "stop_max_steps", "stop_step_limit", "__end__"
NEXT_ROWS: list[tuple[str, LoopState, int, str | list[str]]] = [
    ("start of a run", state(SYSTEM, ASK), 8, "model"),
    ("an answer", state(SYSTEM, ASK, TEXT), 8, "finish"),
    ("an unanswered call", state(SYSTEM, ASK, asks("a")), 8, ["tool:a"]),
    ("two unanswered calls", state(SYSTEM, ASK, asks("a", "b")), 8, ["tool:a", "tool:b"]),
    ("one of two answered", state(SYSTEM, ASK, asks("a", "b"), result("a")), 8, ["tool:b"]),
    ("an invalid call", state(SYSTEM, ASK, broken("c")), 8, ["tool:c"]),
    ("every call answered", state(SYSTEM, ASK, asks("a"), result("a")), 8, "model"),
    ("calls at max_steps", state(SYSTEM, ASK, asks("a"), result("a"), asks("b")), 2, STOP),
    ("turns after the last human", state(SYSTEM, ASK, TEXT, ASK, asks("a")), 1, STOP),
    ("earlier turns do not count", state(SYSTEM, ASK, TEXT, ASK, asks("a")), 2, ["tool:a"]),
    ("cancelled before a tool", state(SYSTEM, ASK, asks("a"), outcome="cancelled"), 8, END),
    ("cancelled after an answer", state(SYSTEM, ASK, TEXT, outcome="cancelled"), 8, END),
    ("at the step reserve", state(SYSTEM, ASK, asks("a"), remaining=STEP_RESERVE), 8, LIMIT),
    ("cancel beats the reserve", state(SYSTEM, ASK, outcome="cancelled", remaining=0), 8, END),
]  # fmt: skip


@pytest.mark.parametrize(("case", "given", "max_steps", "route"), NEXT_ROWS)
def test_route_next(case: str, given: LoopState, max_steps: int, route: str | list[str]) -> None:
    assert shown(route_next(given, max_steps=max_steps)) == route, case


AFTER_MODEL_ROWS: list[tuple[LoopState, str | list[str]]] = [
    (state(SYSTEM, ASK, outcome="budget"), "stop_budget"),
    (state(SYSTEM, ASK, outcome="failed"), "fail"),
    (state(SYSTEM, ASK, outcome="cancelled"), "__end__"),
    (state(SYSTEM, ASK, TEXT), "finish"),
    (state(SYSTEM, ASK, asks("a")), ["tool:a"]),
    (state(SYSTEM, ASK, asks("a"), result("a"), asks("b")), "stop_max_steps"),
]


@pytest.mark.parametrize(("given", "route"), AFTER_MODEL_ROWS)
def test_route_after_model(given: LoopState, route: str | list[str]) -> None:
    assert shown(route_after_model(given, max_steps=2)) == route


class Stubs:
    """Stub nodes that record each visit; the model plays `replies` in order (the last one
    forever) and the tool node answers the call it was sent, as the real one does."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.visits: list[str] = []
        self.replies = list(replies)

    def nodes(self) -> Nodes:
        return Nodes(
            model=self.node("model", self.model),
            tool=self.tool,
            finish=self.node("finish"),
            stop_max_steps=self.node("stop_max_steps"),
            stop_budget=self.node("stop_budget"),
            stop_step_limit=self.node("stop_step_limit"),
            fail=self.node("fail"),
        )

    def node(
        self, name: str, body: Callable[[LoopState], dict[str, Any]] | None = None
    ) -> StateNode:
        async def visit(state: LoopState, runtime: Runtime[RunContext]) -> dict[str, Any]:
            self.visits.append(name)
            return body(state) if body else {}

        return visit

    def model(self, state: LoopState) -> dict[str, Any]:
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]

    @property
    def tool(self) -> TaskNode:
        async def answer(state: ToolTask, runtime: Runtime[RunContext]) -> dict[str, Any]:
            self.visits.append(f"tool:{state['id']}")
            return {"messages": [result(state["id"])]}

        return answer


async def visits_of(
    stubs: Stubs, start: LoopState, max_steps: int = 8, limit: int = 40
) -> list[str]:
    graph = build_graph(stubs.nodes(), max_steps=max_steps).compile()
    await graph.ainvoke(start, {"recursion_limit": limit})
    return stubs.visits


async def test_two_calls_run_as_two_tool_tasks_then_the_answer_finishes() -> None:
    stubs = Stubs({"messages": [asks("a", "b")]}, {"messages": [TEXT]})

    visits = await visits_of(stubs, state(SYSTEM, ASK))

    assert visits[0] == "model"
    assert sorted(visits[1:3]) == ["tool:a", "tool:b"]  # one superstep, order not fixed
    assert visits[3:] == ["model", "finish"]


async def test_a_resume_with_an_unanswered_call_starts_at_the_tool_node() -> None:
    stubs = Stubs({"messages": [TEXT]})

    visits = await visits_of(stubs, state(SYSTEM, ASK, asks("a", "b"), result("a")))

    assert visits == ["tool:b", "model", "finish"]


async def test_max_steps_stops_before_the_tool_node() -> None:
    stubs = Stubs({"messages": [asks("a")]})

    assert await visits_of(stubs, state(SYSTEM, ASK), max_steps=1) == ["model", "stop_max_steps"]


async def test_the_step_reserve_ends_a_long_run_without_a_recursion_error() -> None:
    stubs = Stubs({"messages": [asks("again")]})  # calls a tool every turn, forever

    visits = await visits_of(stubs, state(SYSTEM, ASK), max_steps=100, limit=9)

    assert visits[-1] == "stop_step_limit"
    assert visits.count("model") >= 2


@pytest.mark.parametrize(
    ("outcome", "terminal"),
    [("budget", ["stop_budget"]), ("failed", ["fail"]), ("cancelled", [])],
)
async def test_a_model_outcome_routes_to_its_terminal_node(
    outcome: Outcome, terminal: list[str]
) -> None:
    stubs = Stubs({"outcome": outcome})

    assert await visits_of(stubs, state(SYSTEM, ASK)) == ["model", *terminal]
