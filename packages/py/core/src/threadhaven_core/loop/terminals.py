"""The graph's terminal nodes: P0's terminal writes, read from the run context. `complete_run`
stays the one atomic write of the answer, message.completed and the final state. Once the cancel
is set, a terminal node writes nothing: the supervisor settles the run."""

import uuid
from typing import Any, Final, Literal

import structlog
from langchain_core.messages import AIMessage, AnyMessage
from langgraph.runtime import Runtime

from threadhaven_contracts.events import ErrorEvent
from threadhaven_contracts.runs import RunState
from threadhaven_core.budget.guard import BudgetExceeded
from threadhaven_core.loop.context import RunContext, citations
from threadhaven_core.loop.graph import LoopState

log = structlog.get_logger(__name__)

MAX_STEPS_TEXT: Final = (
    "I stopped before finishing: this question needed more steps than I may take."
)
BUDGET_TEXT: Final = "I stopped before finishing: this run reached its budget."
STEP_LIMIT_MESSAGE: Final = "the run passed its graph step limit"

type Category = Literal["provider", "internal"]


def last_answer(messages: list[AnyMessage]) -> str:
    """The text of the last AI message (content blocks read as text), or "" when none."""
    return next((m.text for m in reversed(messages) if isinstance(m, AIMessage)), "")


async def finish(state: LoopState, runtime: Runtime[RunContext]) -> dict[str, Any]:
    ctx = runtime.context
    if not ctx.cancel.is_set():
        step = state["answer_step"]
        await _complete(
            ctx, state, last_answer(state["messages"]), uuid.UUID(step) if step else None
        )
    return {}


async def stop_max_steps(state: LoopState, runtime: Runtime[RunContext]) -> dict[str, Any]:
    """Card rule 7 (P0-18): max_steps finishes the run like an answer (completed_with_warnings
    unless the partial text cites a file), with an error event naming the limit."""
    ctx = runtime.context
    if ctx.cancel.is_set():
        return {}
    log.warning("loop.max_steps", max_steps=ctx.max_steps)
    message = f"max_steps ({ctx.max_steps}) reached before a final answer"
    await _error_once(ctx, {"category": "budget", "message": message, "retryable": False})
    partial = last_answer(state["messages"]).strip() or MAX_STEPS_TEXT
    await _complete(ctx, state, partial, None)
    return {}


async def stop_budget(state: LoopState, runtime: Runtime[RunContext]) -> dict[str, Any]:
    ctx = runtime.context
    if ctx.cancel.is_set():
        return {}
    error = terminal_error(state, "budget")
    exceeded = BudgetExceeded(error["limit"], error["message"])
    log.warning("loop.budget", limit=exceeded.limit)
    await _error_once(ctx, {"category": "budget", "message": str(exceeded), "retryable": False})
    partial = last_answer(state["messages"]).strip() or BUDGET_TEXT
    await ctx.store.complete_run(
        ctx.run_id,
        text=partial,
        citations=citations(state["sources"], partial),
        outcome="failed",
        step_id=None,
    )
    return {}


async def stop_step_limit(state: LoopState, runtime: Runtime[RunContext]) -> dict[str, Any]:
    """LangGraph's remaining steps reached the reserve: fail with an error event, never a
    recursion error (each parallel tool call is a graph step; max_steps bounds model turns)."""
    if not runtime.context.cancel.is_set():
        await _fail(runtime.context, "internal", STEP_LIMIT_MESSAGE, retryable=False)
    return {}


async def fail(state: LoopState, runtime: Runtime[RunContext]) -> dict[str, Any]:
    if not runtime.context.cancel.is_set():
        error = terminal_error(state, "provider", "internal")
        await _fail(runtime.context, error["category"], error["message"], error["retryable"])
    return {}


def terminal_error(state: LoopState, *categories: str) -> dict[str, Any]:
    """The error a model node set for a terminal node; a missing or foreign one is a bug."""
    error = state["error"]
    if error is None or error.get("category") not in categories:
        raise AssertionError(f"terminal node reached with error {error!r}")
    return error


async def _complete(
    ctx: RunContext, state: LoopState, answer: str, step_id: uuid.UUID | None
) -> None:
    cited = citations(state["sources"], answer)
    await ctx.store.complete_run(
        ctx.run_id,
        text=answer,
        citations=cited,
        outcome="completed" if cited else "completed_with_warnings",
        step_id=step_id,
    )


async def _fail(ctx: RunContext, category: Category, message: str, retryable: bool) -> None:
    await _error_once(ctx, {"category": category, "message": message, "retryable": retryable})
    await ctx.store.transition(ctx.run_id, RunState.FAILED, reason=f"{category}_error")
    log.warning("loop.failed", category=category)


async def _error_once(ctx: RunContext, fields: dict[str, Any]) -> None:
    """Append the terminal error event unless a resume already wrote it: a terminal node
    re-runs from its top when a crash lands between its event and its final write."""
    events = await ctx.store.events_after(ctx.run_id, 0)
    wanted = (fields["category"], fields["message"])
    if any(isinstance(e, ErrorEvent) and (e.category, e.message) == wanted for e in events):
        return
    await ctx.store.append(ctx.run_id, "error", fields)
