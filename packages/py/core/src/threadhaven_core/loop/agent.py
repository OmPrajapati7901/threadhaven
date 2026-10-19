"""The agent loop: coordinates model and tool steps until an answer, a failure or a cancel.

It opens no session itself; every write goes through RunStore. A start, fresh or resumed, first
discards unfinished steps, so text from an interrupted step is dropped by clients, and continues
from the transcript in the last checkpoint. The answer, message.completed and the terminal state
commit together (RunStore.complete_run), so a crash never saves an answer twice.
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import structlog

from threadhaven_contracts.budget import ConnectionLabel
from threadhaven_contracts.model_io import ChatMessage
from threadhaven_contracts.runs import RunState
from threadhaven_core.budget.guard import BudgetExceeded, BudgetGuard
from threadhaven_core.interfaces.model import ModelAdapter
from threadhaven_core.loop.context import RunContext, Transcript
from threadhaven_core.loop.history import InvalidHistory, unanswered_calls, validate_history
from threadhaven_core.loop.model_step import model_step
from threadhaven_core.loop.prompts import SYSTEM_PROMPT
from threadhaven_core.loop.tool_step import tool_step
from threadhaven_core.runs.store import Checkpoint, RunStore
from threadhaven_core.tools.registry import ToolRegistry

log = structlog.get_logger(__name__)

MAX_STEPS_TEXT: Final = (
    "I stopped before finishing: this question needed more steps than I may take."
)

BUDGET_TEXT: Final = "I stopped before finishing: this run reached its budget."

type Category = Literal["provider", "internal"]


@dataclass(frozen=True)
class LoopConfig:
    model: str
    tool_names: tuple[str, ...] = ("kb.search", "workspace.read_file")
    max_steps: int = 8  # model calls per run
    max_output_tokens: int = 1024
    connection_label: ConnectionLabel = "local"
    provider_retries: int = 3  # jittered backoff 1 s, 2 s, 4 s on retryable ProviderError


class AgentLoop:  # implements RunExecutor; coordinates the phase modules, opens no session itself
    def __init__(
        self,
        *,
        adapter: ModelAdapter,
        registry: ToolRegistry,
        store_for: Callable[[uuid.UUID], RunStore],
        config: LoopConfig,
        workspace_dir: Path,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._adapter = adapter
        self._registry = registry
        self._store_for = store_for
        self._config = config
        self._workspace_dir = workspace_dir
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
            await self._drive(self._context(store, run_id, cancel, guard), transcript)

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
            adapter=self._adapter,
            registry=self._registry,
            model=self._config.model,
            tools=self._registry.schemas(self._config.tool_names),
            max_output_tokens=self._config.max_output_tokens,
            provider_retries=self._config.provider_retries,
            workspace_dir=self._workspace_dir,
            clock=self._clock,
            sleep=self._sleep,
        )

    async def _drive(self, ctx: RunContext, transcript: Transcript) -> None:
        answer_step: uuid.UUID | None = None
        while not ctx.cancel.is_set():
            last = transcript.messages[-1]
            if last.role == "assistant" and not last.tool_calls:
                return await self._finish(ctx, transcript, answer_step)
            pending = unanswered_calls(transcript.messages)
            if pending and transcript.model_turns() >= self._config.max_steps:
                return await self._stop_at_max_steps(ctx, transcript)
            for call in pending:
                if ctx.cancel.is_set():
                    return None
                await tool_step(ctx, transcript, call)
            if pending:
                continue
            try:
                validate_history(transcript.messages)
            except InvalidHistory as error:
                return await self._fail(ctx, "internal", str(error), retryable=False)
            outcome = await model_step(ctx, transcript)
            if outcome.status == "cancelled":
                return None
            if outcome.exceeded is not None:
                return await self._stop_at_budget(ctx, transcript, outcome.exceeded)
            if outcome.error is not None:
                error = outcome.error
                return await self._fail(ctx, "provider", error.message, error.retryable)
            answer_step = outcome.step_id
        return None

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
