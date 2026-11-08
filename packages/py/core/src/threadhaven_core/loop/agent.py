"""The agent loop: a LangGraph StateGraph of model and tool steps until an answer, a failure or a
cancel (ADR-0005).

It opens no session itself; every write goes through RunStore. A start, fresh or resumed, first
discards unfinished steps, so text from an interrupted step is dropped by clients, and continues
from the transcript in the last checkpoint. The answer, message.completed and the terminal state
commit together (RunStore.complete_run), so a crash never saves an answer twice.
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph's compiled graph ships no type information; ADR-0005)

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

import structlog
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError

from threadhaven_contracts.budget import ConnectionLabel
from threadhaven_contracts.model_io import ChatMessage
from threadhaven_contracts.runs import RunState
from threadhaven_core.budget.guard import BudgetExceeded, BudgetGuard
from threadhaven_core.interfaces.model import ClassifyError
from threadhaven_core.loop.context import RunContext, Transcript
from threadhaven_core.loop.graph import LoopState, Nodes, build_graph, initial_state, transcript_of
from threadhaven_core.loop.model_step import model_node
from threadhaven_core.loop.prompts import SYSTEM_PROMPT
from threadhaven_core.loop.tool_step import tool_node
from threadhaven_core.runs.store import Checkpoint, RunStore
from threadhaven_core.tools.registry import ToolRegistry

log = structlog.get_logger(__name__)

MAX_STEPS_TEXT: Final = (
    "I stopped before finishing: this question needed more steps than I may take."
)

BUDGET_TEXT: Final = "I stopped before finishing: this run reached its budget."

type Category = Literal["provider", "internal"]

# Graph steps per model turn that the recursion limit allows: the turn, one tool node per
# parallel call and the routes between. max_steps bounds model turns, not calls per turn, so
# the limit is a backstop; reaching it fails the run with an error event (never silently).
GRAPH_STEPS_PER_TURN: Final = 32


@dataclass(frozen=True)
class LoopConfig:
    model: str  # the configured model name, for the usage ledger and log lines
    tool_names: tuple[str, ...] = ("kb.search", "workspace.read_file")
    max_steps: int = 8  # model calls per run
    max_output_tokens: int = 1024
    connection_label: ConnectionLabel = "local"
    provider_retries: int = 3  # jittered backoff 1 s, 2 s, 4 s on retryable ProviderError


class AgentLoop:  # implements RunExecutor; coordinates the phase modules, opens no session itself
    def __init__(
        self,
        *,
        chat_model: BaseChatModel,
        classify_error: ClassifyError,
        registry: ToolRegistry,
        store_for: Callable[[uuid.UUID], RunStore],
        config: LoopConfig,
        workspace_dir: Path,
        callbacks: Sequence[BaseCallbackHandler] = (),
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._chat_model = chat_model
        self._classify_error = classify_error
        self._registry = registry
        self._store_for = store_for
        self._config = config
        self._workspace_dir = workspace_dir
        self._callbacks = list(callbacks)
        self._clock = clock
        self._sleep = sleep

    async def execute(
        self,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        *,
        resume: Checkpoint | None,
        cancel: asyncio.Event,
    ) -> None:
        store = self._store_for(workspace_id)
        with structlog.contextvars.bound_contextvars(run_id=str(run_id)):
            await store.discard_unfinished_steps(run_id)
            if not await self._start(store, run_id):
                return
            budget = await store.load_budget(run_id)
            used = await store.tokens_used(run_id)
            guard = BudgetGuard(
                budget, clock=self._clock, started_at=self._clock(), tokens_used=used
            )
            if resume is not None:
                transcript = Transcript.from_checkpoint(resume.data)
            else:
                history = await store.load_history(run_id)
                transcript = Transcript(
                    [ChatMessage(role="system", content=SYSTEM_PROMPT), *history]
                )
            ctx = self._context(store, run_id, cancel, guard)
            max_steps = self._config.max_steps
            graph = build_graph(self._nodes(ctx), max_steps=max_steps).compile()
            limit = GRAPH_STEPS_PER_TURN * max_steps + 8
            config: RunnableConfig = {
                "callbacks": self._callbacks,
                "metadata": {"run_id": str(run_id), "workspace_id": str(workspace_id)},
                "recursion_limit": limit,
            }
            try:
                await graph.ainvoke(initial_state(transcript), config)
            except GraphRecursionError:
                message = f"the run passed its graph step limit ({limit})"
                await self._fail(ctx, "internal", message, retryable=False)

    async def _start(self, store: RunStore, run_id: uuid.UUID) -> bool:
        """Move a queued run to running; a running run (resumed after a crash) continues."""
        state = await store.get_state(run_id)
        if state is RunState.QUEUED:
            await store.transition(run_id, RunState.RUNNING)
            return True
        if state is RunState.RUNNING:
            return True
        log.info("loop.not_started", state=state.value)
        return False

    def _context(
        self, store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event, guard: BudgetGuard
    ) -> RunContext:
        return RunContext(
            run_id=run_id,
            guard=guard,
            connection_label=self._config.connection_label,
            store=store,
            cancel=cancel,
            chat_model=self._chat_model,
            classify_error=self._classify_error,
            registry=self._registry,
            model=self._config.model,
            tools=self._registry.schemas(self._config.tool_names),
            max_output_tokens=self._config.max_output_tokens,
            provider_retries=self._config.provider_retries,
            workspace_dir=self._workspace_dir,
            clock=self._clock,
            sleep=self._sleep,
        )

    def _nodes(self, ctx: RunContext) -> Nodes:
        """One unit of work per node; terminal nodes are P0's terminal writes, unchanged. Nodes
        are coroutine functions: LangGraph runs a plain callable as a sync node."""

        async def model(state: LoopState) -> dict[str, Any]:
            return await model_node(ctx, state)

        async def tool(state: LoopState) -> dict[str, Any]:
            return await tool_node(ctx, state)

        async def finish(state: LoopState) -> dict[str, Any]:
            if not ctx.cancel.is_set():
                step = state["answer_step"]
                answer_step = uuid.UUID(step) if step else None
                await self._finish(ctx, transcript_of(state), answer_step)
            return {}

        async def stop_max_steps(state: LoopState) -> dict[str, Any]:
            if not ctx.cancel.is_set():
                await self._stop_at_max_steps(ctx, transcript_of(state))
            return {}

        async def stop_budget(state: LoopState) -> dict[str, Any]:
            if not ctx.cancel.is_set():
                error = terminal_error(state, "budget")
                exceeded = BudgetExceeded(error["limit"], error["message"])
                await self._stop_at_budget(ctx, transcript_of(state), exceeded)
            return {}

        async def fail(state: LoopState) -> dict[str, Any]:
            if not ctx.cancel.is_set():
                error = terminal_error(state, "provider", "internal")
                await self._fail(ctx, error["category"], error["message"], error["retryable"])
            return {}

        return Nodes(
            model=model,
            tool=tool,
            finish=finish,
            stop_max_steps=stop_max_steps,
            stop_budget=stop_budget,
            fail=fail,
        )

    async def _finish(
        self,
        ctx: RunContext,
        transcript: Transcript,
        step_id: uuid.UUID | None,
        answer: str | None = None,
    ) -> None:
        if answer is None:
            answer = next(m.content for m in reversed(transcript.messages) if m.role == "assistant")
        citations = transcript.citations(answer)
        await ctx.store.complete_run(
            ctx.run_id,
            text=answer,
            citations=citations,
            outcome="completed" if citations else "completed_with_warnings",
            step_id=step_id,
        )

    async def _stop_at_max_steps(self, ctx: RunContext, transcript: Transcript) -> None:
        """Card rule 7: max_steps finishes the run like an answer (completed_with_warnings
        unless the partial text cites a file), with an error event naming the limit. The saved
        text is the last assistant text, or a fixed note when the model only called tools."""
        limit = self._config.max_steps
        log.warning("loop.max_steps", max_steps=limit)
        message = f"max_steps ({limit}) reached before a final answer"
        await ctx.store.append(
            ctx.run_id, "error", {"category": "budget", "message": message, "retryable": False}
        )
        partial = next(m.content for m in reversed(transcript.messages) if m.role == "assistant")
        await self._finish(ctx, transcript, None, partial.strip() or MAX_STEPS_TEXT)

    async def _stop_at_budget(
        self, ctx: RunContext, transcript: Transcript, exceeded: BudgetExceeded
    ) -> None:
        log.warning("loop.budget", limit=exceeded.limit)
        fields = {"category": "budget", "message": str(exceeded), "retryable": False}
        await ctx.store.append(ctx.run_id, "error", fields)
        partial = next(
            (m.content for m in reversed(transcript.messages) if m.role == "assistant"), ""
        )
        partial = partial.strip() or BUDGET_TEXT
        await ctx.store.complete_run(
            ctx.run_id,
            text=partial,
            citations=transcript.citations(partial),
            outcome="failed",
            step_id=None,
        )

    async def _fail(
        self, ctx: RunContext, category: Category, message: str, retryable: bool
    ) -> None:
        fields = {"category": category, "message": message, "retryable": retryable}
        await ctx.store.append(ctx.run_id, "error", fields)
        await ctx.store.transition(ctx.run_id, RunState.FAILED, reason=f"{category}_error")
        log.warning("loop.failed", category=category)


def terminal_error(state: LoopState, *categories: str) -> dict[str, Any]:
    """The error a model node set for a terminal node; a missing or foreign one is a bug."""
    error = state["error"]
    if error is None or error.get("category") not in categories:
        raise AssertionError(f"terminal node reached with error {error!r}")
    return error
