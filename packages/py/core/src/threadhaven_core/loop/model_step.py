"""One model call as a step: streaming, delta coalescing, usage and the model.call log line.

A retryable ProviderError discards the step and re-runs the call as a new step from the same
transcript after a jittered backoff. message.delta events carry the streaming step's id as a
provisional message_id; message.completed carries the stored message's id (P0-20 groups deltas
by step and drops the text of discarded steps).
"""

import asyncio
import random
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Final, Literal

import structlog

from threadhaven_contracts.model_io import (
    ChatMessage,
    Finished,
    ModelEvent,
    ModelRequest,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import StepState
from threadhaven_core.budget.guard import BudgetExceeded, estimate_tokens
from threadhaven_core.loop.coalesce import DeltaCoalescer
from threadhaven_core.loop.context import RunContext, Transcript

BACKOFF_BASE_S: Final = 1.0  # 1 s, 2 s, 4 s, ...
BACKOFF_JITTER: Final = 0.5  # up to 50 % added, so concurrent runs do not retry in step

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ModelOutcome:
    status: Literal["ok", "cancelled", "failed", "budget"]
    step_id: uuid.UUID | None = None  # the step that produced the assistant message
    error: ProviderError | None = None  # set when status is "failed"
    exceeded: BudgetExceeded | None = None


@dataclass
class _Turn:
    text: list[str] = field(default_factory=list[str])
    calls: list[ToolCall] = field(default_factory=list[ToolCall])
    usage: Usage | None = None
    finish: str | None = None
    error: ProviderError | None = None
    cancelled: bool = False

    def message(self) -> ChatMessage:
        return ChatMessage(role="assistant", content="".join(self.text), tool_calls=self.calls)


def backoff_s(attempt: int) -> float:
    jitter = 1 + random.random() * BACKOFF_JITTER  # noqa: S311 (timing jitter, not security)
    return BACKOFF_BASE_S * 2**attempt * jitter


async def model_step(ctx: RunContext, transcript: Transcript) -> ModelOutcome:
    """Call the model once (plus retries); on success the reply joins the transcript."""
    for attempt in range(ctx.provider_retries + 1):
        if ctx.cancel.is_set():
            return ModelOutcome("cancelled")
        request = ModelRequest(
            model=ctx.model,
            messages=list(transcript.messages),
            tools=ctx.tools,
            max_output_tokens=ctx.max_output_tokens,
        )
        try:
            ctx.guard.check_before_call(
                prompt_tokens=estimate_tokens(
                    request.model_dump_json(include={"messages", "tools"})
                ),
                max_output_tokens=ctx.max_output_tokens,
                steps_used=transcript.model_turns(),
            )
        except BudgetExceeded as exc:
            return ModelOutcome("budget", exceeded=exc)
        step_id, _ = await ctx.store.start_step(ctx.run_id, "model")
        with structlog.contextvars.bound_contextvars(step_id=str(step_id)):
            turn = await _stream(ctx, request, step_id)
        if turn.cancelled:
            await ctx.store.discard_step(step_id, "interrupted")
            return ModelOutcome("cancelled")
        if turn.error is None:
            transcript.messages.append(turn.message())
            await ctx.store.finish_step(step_id, StepState.SUCCEEDED, transcript.checkpoint())
            return ModelOutcome("ok", step_id)
        await ctx.store.discard_step(step_id, "provider_error")
        if not turn.error.retryable or attempt == ctx.provider_retries:
            return ModelOutcome("failed", error=turn.error)
        await _backoff(ctx, backoff_s(attempt))  # a cancel cuts it short; the loop top sees it
    raise AssertionError("unreachable: the last attempt returns")  # pragma: no cover


async def _backoff(ctx: RunContext, delay_s: float) -> None:
    """Wait for the backoff delay (the injected sleep) or the cancel, whichever comes first."""
    sleeper = asyncio.ensure_future(ctx.sleep(delay_s))
    canceller = asyncio.ensure_future(ctx.cancel.wait())
    try:
        await asyncio.wait({sleeper, canceller}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (sleeper, canceller):
            task.cancel()
        await asyncio.gather(sleeper, canceller, return_exceptions=True)


async def _stream(ctx: RunContext, request: ModelRequest, step_id: uuid.UUID) -> _Turn:
    async def flush(text: str) -> None:
        fields = {"message_id": step_id, "text": text}
        await ctx.store.append(ctx.run_id, "message.delta", fields, step_id)

    coalescer = DeltaCoalescer(flush, clock=ctx.clock)
    turn = _Turn()
    started = ctx.clock()
    stream = ctx.adapter.stream(request, cancel=ctx.cancel)
    try:
        async for event in stream:
            if ctx.cancel.is_set():
                turn.cancelled = True
                if isinstance(event, (TextDelta, ToolCallReady)):
                    continue
            await _apply(turn, event, coalescer)
    finally:
        if isinstance(stream, AsyncGenerator):
            await stream.aclose()
    await coalescer.close()
    latency_ms = round((ctx.clock() - started) * 1000)
    _log_call(ctx, turn, latency_ms=latency_ms)
    if turn.usage is not None:
        ctx.guard.record(turn.usage)
        await ctx.store.record_usage(
            ctx.run_id,
            step_id,
            turn.usage,
            connection_label=ctx.connection_label,
            model_name=ctx.model,
            latency_ms=latency_ms,
            tokens_remaining=ctx.guard.tokens_remaining,
        )
    return turn


async def _apply(turn: _Turn, event: ModelEvent, coalescer: DeltaCoalescer) -> None:
    match event:
        case TextDelta(text=text):
            turn.text.append(text)
            await coalescer.add(text)
        case ToolCallReady(call=call):
            turn.calls.append(call)
        case Usage():
            turn.usage = event
        case Finished(reason=reason):
            turn.finish = reason
            turn.cancelled = turn.cancelled or reason == "cancelled"
        case ProviderError():
            turn.error = event


def _log_call(ctx: RunContext, turn: _Turn, *, latency_ms: int) -> None:
    usage = turn.usage
    log.info(
        "model.call",
        model=ctx.model,
        served_model=usage.served_model if usage else None,
        input_tokens=usage.input_tokens if usage else None,
        output_tokens=usage.output_tokens if usage else None,
        latency_ms=latency_ms,
        finish_reason=turn.finish,
        error_kind=turn.error.kind if turn.error else None,
        tool_calls=len(turn.calls),
    )
