"""The agent loop as a LangGraph StateGraph: the state, the nodes it needs and the routes.

Each node does one unit of work (one model call, one tool call or one terminal write), because a
node re-runs from its top on resume (ADR-0005). The graph compiles without a checkpointer here:
resume still comes from the RunStore transcript checkpoint (P1-03 moves it).
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph.graph ships no type information; ADR-0005)

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal, Protocol, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from threadhaven_contracts.events import FileCitation
from threadhaven_core.loop.context import Transcript
from threadhaven_core.loop.messages import from_langchain, to_langchain

GRAPH_STATE_VERSION: Final = 1

type NextRoute = Literal["model", "tool", "finish", "stop_max_steps", "__end__"]
type ModelRoute = Literal[
    "model", "tool", "finish", "stop_max_steps", "__end__", "stop_budget", "fail"
]


class LoopState(TypedDict):
    v: int
    # add_messages appends a message without an id (it assigns one) and replaces one whose id
    # is already present: nodes return fresh messages from to_langchain, so they append.
    messages: Annotated[list[AnyMessage], add_messages]
    sources: list[dict[str, Any]]  # FileCitation dumps, replaced whole by each tool node
    answer_step: str | None  # step id of the last model step, for message.completed
    outcome: Literal["budget", "failed", "cancelled"] | None
    error: dict[str, Any] | None  # {"category", "message", "retryable"} when failed or budget


class Node(Protocol):
    def __call__(self, state: LoopState) -> Awaitable[dict[str, Any]]: ...


@dataclass(frozen=True)
class Nodes:
    model: Node
    tool: Node  # answers exactly one unanswered call per run
    finish: Node
    stop_max_steps: Node
    stop_budget: Node
    fail: Node


def initial_state(transcript: Transcript) -> LoopState:
    return {
        "v": GRAPH_STATE_VERSION,
        "messages": to_langchain(transcript.messages),
        "sources": [source.model_dump(mode="json") for source in transcript.sources],
        "answer_step": None,
        "outcome": None,
        "error": None,
    }


def transcript_of(state: LoopState) -> Transcript:
    """The state as the P0 transcript, for the step modules and the checkpoint."""
    sources = [FileCitation.model_validate(item) for item in state["sources"]]
    return Transcript(from_langchain(state["messages"]), sources)


def model_turns(messages: Sequence[AnyMessage]) -> int:
    """Model calls made by this run: AI messages after the last human message (P0)."""
    turns = 0
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        turns += isinstance(message, AIMessage)
    return turns


def _has_unanswered_call(messages: Sequence[AnyMessage]) -> bool:
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AIMessage):
            answered = {m.tool_call_id for m in messages[index + 1 :] if isinstance(m, ToolMessage)}
            ids = [call["id"] for call in message.tool_calls]
            ids += [call["id"] for call in message.invalid_tool_calls]
            return any(call_id not in answered for call_id in ids)
    return False


def route_next(state: LoopState, *, max_steps: int) -> NextRoute:
    if state["outcome"] == "cancelled":
        return "__end__"
    messages = state["messages"]
    last = messages[-1]
    if isinstance(last, AIMessage) and not last.tool_calls and not last.invalid_tool_calls:
        return "finish"
    if _has_unanswered_call(messages):
        return "stop_max_steps" if model_turns(messages) >= max_steps else "tool"
    return "model"


def route_after_model(state: LoopState, *, max_steps: int) -> ModelRoute:
    match state["outcome"]:
        case "budget":
            return "stop_budget"
        case "failed":
            return "fail"
        case "cancelled":
            return "__end__"
        case None:
            return route_next(state, max_steps=max_steps)


def build_graph(nodes: Nodes, *, max_steps: int) -> StateGraph[LoopState]:
    """START -> route_next; model -> route_after_model; tool -> route_next; terminals -> END."""

    def after_tool(state: LoopState) -> NextRoute:
        return route_next(state, max_steps=max_steps)

    def after_model(state: LoopState) -> ModelRoute:
        return route_after_model(state, max_steps=max_steps)

    graph = StateGraph(LoopState)
    graph.add_node("model", nodes.model)
    graph.add_node("tool", nodes.tool)
    terminals = {
        "finish": nodes.finish,
        "stop_max_steps": nodes.stop_max_steps,
        "stop_budget": nodes.stop_budget,
        "fail": nodes.fail,
    }
    for name, node in terminals.items():
        graph.add_node(name, node)
        graph.add_edge(name, END)
    graph.add_conditional_edges(START, after_tool)
    graph.add_conditional_edges("model", after_model)
    graph.add_conditional_edges("tool", after_tool)
    return graph
