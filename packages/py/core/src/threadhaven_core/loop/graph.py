"""The agent loop as a LangGraph StateGraph: the state, the nodes it needs and the routes.

Each node does one unit of work (one model call, one tool call or one terminal write), because a
node re-runs from its top on resume (ADR-0005). Every unanswered tool call is its own task (a
Send to the tool node), so the calls of a turn run in parallel and a resume repeats only the
calls that had not finished. LangGraph's checkpointer stores the state between nodes.
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph.graph ships no type information; ADR-0005)

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal, Protocol

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.managed import RemainingSteps
from langgraph.runtime import Runtime
from langgraph.types import Send

from threadhaven_core.loop.context import RunContext
from threadhaven_core.loop.history import ToolTask, unanswered_calls

GRAPH_STATE_VERSION: Final = 1
JOIN: Final = "after_tools"  # where the parallel tool tasks meet before the next route
STEP_RESERVE: Final = 2  # graph steps kept back so a long run ends with an error, not a crash

type NextRoute = Literal["model", "finish", "stop_max_steps", "stop_step_limit", "__end__"]
type ModelRoute = NextRoute | Literal["stop_budget", "fail"]


def add_sources(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reducer for `sources`: parallel tool tasks append; a file is kept once, first snippet."""
    seen = {item["file"] for item in left}
    added: list[dict[str, Any]] = []
    for item in right:
        if item["file"] not in seen:
            seen.add(item["file"])
            added.append(item)
    return left + added


type Outcome = Literal["budget", "failed", "cancelled"] | None


def latest(left: Outcome, right: Outcome) -> Outcome:
    """Reducer for `outcome`: parallel tool tasks may all report the cancel in one step."""
    return right


class LoopState(MessagesState):
    v: int
    sources: Annotated[list[dict[str, Any]], add_sources]  # FileCitation dumps
    answer_step: str | None  # step id of the last model step, for message.completed
    outcome: Annotated[Outcome, latest]
    error: dict[str, Any] | None  # {"category", "message", "retryable"} when failed or budget
    remaining_steps: RemainingSteps


class StateNode(Protocol):
    def __call__(
        self, state: LoopState, runtime: Runtime[RunContext]
    ) -> Awaitable[dict[str, Any]]: ...


class TaskNode(Protocol):
    def __call__(
        self, state: ToolTask, runtime: Runtime[RunContext]
    ) -> Awaitable[dict[str, Any]]: ...


@dataclass(frozen=True)
class Nodes:
    model: StateNode
    tool: TaskNode  # answers the one call it is sent
    finish: StateNode
    stop_max_steps: StateNode
    stop_budget: StateNode
    stop_step_limit: StateNode
    fail: StateNode


def initial_state(messages: Sequence[AnyMessage]) -> LoopState:
    return LoopState(
        messages=list(messages),
        v=GRAPH_STATE_VERSION,
        sources=[],
        answer_step=None,
        outcome=None,
        error=None,
        remaining_steps=0,  # managed by LangGraph; the input value is ignored
    )


def model_turns(messages: Sequence[AnyMessage]) -> int:
    """Model calls made by this run: AI messages after the last human message (P0)."""
    turns = 0
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        turns += isinstance(message, AIMessage)
    return turns


def route_next(state: LoopState, *, max_steps: int) -> NextRoute | list[Send]:
    if state["outcome"] == "cancelled":
        return "__end__"
    messages = state["messages"]
    last = messages[-1]
    if isinstance(last, AIMessage) and not last.tool_calls and not last.invalid_tool_calls:
        return "finish"  # an answer wins over the step reserve: finishing takes one step
    if state["remaining_steps"] <= STEP_RESERVE:
        return "stop_step_limit"
    if tasks := unanswered_calls(messages):
        if model_turns(messages) >= max_steps:
            return "stop_max_steps"
        return [Send("tool", task) for task in tasks]
    return "model"


def route_after_model(state: LoopState, *, max_steps: int) -> ModelRoute | list[Send]:
    match state["outcome"]:
        case "budget":
            return "stop_budget"
        case "failed":
            return "fail"
        case "cancelled":
            return "__end__"
        case None:
            return route_next(state, max_steps=max_steps)


async def _join(state: LoopState) -> dict[str, Any]:
    """No work: it runs once after every tool task of a step has written, so the next route sees
    all their results. A route attached to the tool node itself would run inside each task and
    see only that task's write (each would send its siblings' calls again)."""
    return {}


def build_graph(nodes: Nodes, *, max_steps: int) -> StateGraph[LoopState, RunContext]:
    """START -> route_next; model -> route_after_model; tool -> JOIN -> route_next;
    terminals -> END."""

    def after_tool(state: LoopState) -> NextRoute | list[Send]:
        return route_next(state, max_steps=max_steps)

    def after_model(state: LoopState) -> ModelRoute | list[Send]:
        return route_after_model(state, max_steps=max_steps)

    graph = StateGraph(LoopState, context_schema=RunContext)
    graph.add_node("model", nodes.model)
    graph.add_node("tool", nodes.tool)
    terminals: dict[str, StateNode] = {
        "finish": nodes.finish,
        "stop_max_steps": nodes.stop_max_steps,
        "stop_budget": nodes.stop_budget,
        "stop_step_limit": nodes.stop_step_limit,
        "fail": nodes.fail,
    }
    for name, node in terminals.items():
        graph.add_node(name, node)
        graph.add_edge(name, END)
    graph.add_conditional_edges(START, after_tool)
    graph.add_conditional_edges("model", after_model)
    graph.add_node(JOIN, _join)
    graph.add_edge("tool", JOIN)
    graph.add_conditional_edges(JOIN, after_tool)
    return graph
