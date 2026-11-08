"""One model call as a step: the stream (model_stream), usage and the model.call log line.

A retryable ProviderError discards the step and re-runs the call as a new step from the same
transcript after a jittered backoff. message.delta events carry the streaming step's id as a
provisional message_id; message.completed carries the stored message's id (P0-20 groups deltas
by step and drops the text of discarded steps). A failure classify_error does not know (or
that classify_error itself raises on) is internal: only its type name reaches run_events.
"""

import asyncio
import random
import uuid
from dataclasses import dataclass
from typing import Any, Final, Literal

import structlog

from threadhaven_contracts.model_io import ModelRequest, ProviderError
from threadhaven_contracts.runs import StepState
from threadhaven_core.budget.guard import BudgetExceeded, estimate_tokens
from threadhaven_core.loop.coalesce import DeltaCoalescer
from threadhaven_core.loop.context import RunContext, Transcript
from threadhaven_core.loop.graph import LoopState, transcript_of
from threadhaven_core.loop.history import InvalidHistory, validate_history
from threadhaven_core.loop.messages import to_langchain
from threadhaven_core.loop.model_stream import Turn, read_turn
from threadhaven_core.loop.redact import redact_keys

BACKOFF_BASE_S: Final = 1.0  # 1 s, 2 s, 4 s, ...
BACKOFF_JITTER: Final = 0.5  # up to 50 % added, so concurrent runs do not retry in step
MAX_LOGGED_CHARS: Final = 500

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ModelOutcome:
    status: Literal["ok", "cancelled", "failed", "budget"]
    step_id: uuid.UUID | None = None  # the step that produced the assistant message
    error: ProviderError | None = None  # a provider failure; its message already redacted
    internal: str | None = None  # a failure classify_error does not know: its type name only
    exceeded: BudgetExceeded | None = None


def backoff_s(attempt: int) -> float:
    jitter = 1 + random.random() * BACKOFF_JITTER  # noqa: S311 (timing jitter, not security)
    return BACKOFF_BASE_S * 2**attempt * jitter


async def model_node(ctx: RunContext, state: LoopState) -> dict[str, Any]:
    """The graph's model node: one model step, its outcome as a state update."""
    transcript = transcript_of(state)
    try:
        validate_history(transcript.messages)
    except InvalidHistory as error:
        return _failed("internal", str(error))
    outcome = await model_step(ctx, transcript)
    match outcome:
        case ModelOutcome(status="ok", step_id=step_id):
            return {"messages": to_langchain(transcript.messages[-1:]), "answer_step": str(step_id)}
        case ModelOutcome(status="budget", exceeded=BudgetExceeded() as exceeded):
            fields = {"category": "budget", "message": str(exceeded), "limit": exceeded.limit}
            return {"outcome": "budget", "error": {**fields, "retryable": False}}
        case ModelOutcome(status="failed", error=ProviderError() as error):
            return _failed("provider", error.message, retryable=error.retryable)
        case ModelOutcome(status="failed", internal=str() as name):
            return _failed("internal", f"model call failed: {name}")
        case ModelOutcome(status="cancelled"):
            return {"outcome": "cancelled"}
        case _:
            raise AssertionError(f"inconsistent model outcome: {outcome!r}")


def _failed(category: str, message: str, *, retryable: bool = False) -> dict[str, Any]:
    error = {"category": category, "message": message, "retryable": retryable}
    return {"outcome": "failed", "error": error}


async def model_step(ctx: RunContext, transcript: Transcript) -> ModelOutcome:
    """Call the model once (plus retries); on success the reply joins the transcript."""
    for attempt in range(ctx.provider_retries + 1):
        if ctx.cancel.is_set():
            return ModelOutcome("cancelled")
        try:
            ctx.guard.check_before_call(
                prompt_tokens=_prompt_tokens(ctx, transcript),
                max_output_tokens=ctx.max_output_tokens,
                steps_used=transcript.model_turns(),
            )
        except BudgetExceeded as exc:
            return ModelOutcome("budget", exceeded=exc)
        step_id, _ = await ctx.store.start_step(ctx.run_id, "model")
        with structlog.contextvars.bound_contextvars(step_id=str(step_id)):
            turn = await _attempt(ctx, transcript, step_id)
        if turn.cancelled:
            await ctx.store.discard_step(step_id, "interrupted")
            return ModelOutcome("cancelled")
        if turn.failure is None:
            transcript.messages.append(turn.message())
            await ctx.store.finish_step(step_id, StepState.SUCCEEDED, transcript.checkpoint())
            return ModelOutcome("ok", step_id)
        if turn.error is None:
            await ctx.store.discard_step(step_id, "interrupted")
            return ModelOutcome("failed", internal=type(turn.failure).__name__)
        await ctx.store.discard_step(step_id, "provider_error")
        if not turn.error.retryable or attempt == ctx.provider_retries:
            return ModelOutcome("failed", error=turn.error)
        await _backoff(ctx, backoff_s(attempt))  # a cancel cuts it short; the next attempt sees it
    raise AssertionError("unreachable: the last attempt returns")  # pragma: no cover


def _prompt_tokens(ctx: RunContext, transcript: Transcript) -> int:
    """The P0 estimate: the request's messages and tools as JSON."""
    request = ModelRequest(model=ctx.model, messages=list(transcript.messages), tools=ctx.tools)
    return estimate_tokens(request.model_dump_json(include={"messages", "tools"}))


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


async def _attempt(ctx: RunContext, transcript: Transcript, step_id: uuid.UUID) -> Turn:
    """One streamed call, then its classification, log line and usage. Any other error (a store
    write failing) discards the step before it propagates; a crash leaves the step to the next
    start's discard_unfinished_steps."""
    try:
        return await _call(ctx, transcript, step_id)
    except Exception:
        await ctx.store.discard_step(step_id, "interrupted")
        raise


async def _call(ctx: RunContext, transcript: Transcript, step_id: uuid.UUID) -> Turn:
    async def flush(text: str) -> None:
        fields = {"message_id": step_id, "text": text}
        await ctx.store.append(ctx.run_id, "message.delta", fields, step_id)

    started = ctx.clock()
    tools = [{"type": "function", "function": tool.model_dump(mode="json")} for tool in ctx.tools]
    bound = ctx.chat_model.bind_tools(tools, max_tokens=ctx.max_output_tokens)
    stream = bound.astream(to_langchain(transcript.messages))
    turn = await read_turn(stream, ctx.cancel, DeltaCoalescer(flush, clock=ctx.clock))
    if turn.failure is not None:
        turn.error = _classify(ctx, turn.failure)
    latency_ms = round((ctx.clock() - started) * 1000)
    _log_call(ctx, turn, latency_ms=latency_ms)
    usage = turn.usage()
    if usage is not None:
        ctx.guard.record(usage)
        await ctx.store.record_usage(
            ctx.run_id,
            step_id,
            usage,
            connection_label=ctx.connection_label,
            model_name=ctx.model,
            latency_ms=latency_ms,
            tokens_remaining=ctx.guard.tokens_remaining,
        )
    return turn


def _classify(ctx: RunContext, failure: Exception) -> ProviderError | None:
    """The provider error with key-like text masked; None (logged, redacted) when internal."""
    try:
        error = ctx.classify_error(failure)
    except Exception as exc:  # a classifier bug must not hide the failure it was given
        log.warning("model.classify_failed", exc_type=type(exc).__name__)
        error = None
    if error is not None:
        return error.model_copy(update={"message": redact_keys(error.message)})
    detail = redact_keys(str(failure))[:MAX_LOGGED_CHARS]
    log.warning("model.internal_failure", exc_type=type(failure).__name__, detail=detail)
    return None


def _log_call(ctx: RunContext, turn: Turn, *, latency_ms: int) -> None:
    usage = turn.usage()
    if turn.error is not None:
        error_kind: str | None = turn.error.kind
    else:
        error_kind = "internal" if turn.failure is not None else None
    log.info(
        "model.call",
        model=ctx.model,
        served_model=usage.served_model if usage else None,
        input_tokens=usage.input_tokens if usage else None,
        output_tokens=usage.output_tokens if usage else None,
        latency_ms=latency_ms,
        finish_reason=turn.finish_reason(),
        error_kind=error_kind,
        tool_calls=len(turn.message().tool_calls) if turn.total else 0,
    )
