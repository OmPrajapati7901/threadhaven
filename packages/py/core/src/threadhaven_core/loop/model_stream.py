"""Reading one chat-model stream so that a cancel stops it at once.

BaseChatModel.astream does not close its inner stream promptly on aclose() (P1-01, measured), so
one reader task reads the whole stream into a one-slot queue (one context for LangChain's
callbacks) and every read races the cancel event and the reader itself. Nothing here writes to
the store except through the coalescer's flush; failures come back on the Turn.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, Final

import structlog
from langchain_core.messages import AIMessage, AIMessageChunk, message_chunk_to_message

from threadhaven_contracts.model_io import ProviderError, Usage
from threadhaven_core.loop.coalesce import DeltaCoalescer

UNWIND_GRACE_S: Final = 1.0  # how long a cancelled stream may take to unwind before we move on

log = structlog.get_logger(__name__)

type Item = AIMessage | Exception | None  # a chunk, the stream's failure, or the end


class StreamStopped(RuntimeError):
    """The reader ended without delivering the end of the stream or its failure."""


@dataclass
class Turn:
    text: list[str] = field(default_factory=list[str])
    total: AIMessageChunk | None = None
    failure: Exception | None = None
    error: ProviderError | None = None  # the classified failure, message redacted (model_step)
    cancelled: bool = False

    def add(self, chunk: AIMessageChunk) -> None:
        self.total = chunk if self.total is None else self.total + chunk

    def message(self) -> AIMessage:
        """The reply as one AIMessage (content blocks, tool calls and metadata kept)."""
        if self.total is None:
            return AIMessage(content="")
        message = message_chunk_to_message(self.total)
        if not isinstance(message, AIMessage):  # pragma: no cover - an AIMessageChunk always is
            raise TypeError(f"aggregated {type(message).__name__}, not an AIMessage")
        return message

    def call_count(self) -> int:
        if self.total is None:
            return 0
        return len(self.total.tool_calls) + len(self.total.invalid_tool_calls)

    def usage(self) -> Usage | None:
        if self.total is None or self.total.usage_metadata is None:
            return None
        counts = self.total.usage_metadata
        cached = counts.get("input_token_details", {}).get("cache_read", 0)
        served: object = self.total.response_metadata.get("model_name")
        return Usage(
            input_tokens=counts["input_tokens"],
            output_tokens=counts["output_tokens"],
            cached_input_tokens=cached,
            served_model=served if isinstance(served, str) and served else None,
        )

    def finish_reason(self) -> str | None:
        if self.total is None:
            return None
        metadata = self.total.response_metadata
        reason: object = metadata.get("finish_reason") or metadata.get("stop_reason")
        return reason if isinstance(reason, str) else None


async def read_turn(
    stream: AsyncIterator[AIMessage],
    cancel: asyncio.Event,
    coalescer: DeltaCoalescer,
    *,
    unwind_grace_s: float = UNWIND_GRACE_S,
) -> Turn:
    """Read `stream` to its end, its failure or the cancel; the reader never outlives the call
    by more than `unwind_grace_s`."""
    turn = Turn()
    queue: asyncio.Queue[Item] = asyncio.Queue(maxsize=1)
    reader = asyncio.create_task(_pump(stream, queue))
    cancelled = asyncio.create_task(cancel.wait())
    try:
        await consume(queue, reader, cancelled, turn, coalescer)
    finally:
        await stop(reader, cancelled, grace_s=unwind_grace_s)
    await coalescer.close()
    return turn


async def _pump(stream: AsyncIterator[AIMessage], queue: asyncio.Queue[Item]) -> None:
    try:
        async for chunk in stream:
            await queue.put(chunk)
    except Exception as exc:  # handed to the step, which classifies it
        await queue.put(exc)
        return
    await queue.put(None)


async def consume(
    queue: asyncio.Queue[Item],
    reader: asyncio.Task[None],
    cancelled: asyncio.Task[object],
    turn: Turn,
    coalescer: DeltaCoalescer,
) -> None:
    """Apply chunks until the end, a failure or the cancel. A chunk that lands with the cancel
    keeps only its usage, as in P0; nothing after the cancel is read."""
    while True:
        item, got = await _next(queue, reader, cancelled)
        if cancelled.done():
            _keep_usage(turn, item if got else None)
            _keep_usage(turn, queue.get_nowait() if not queue.empty() else None)
            turn.cancelled = True
            return
        if not got:
            if reader.done() and queue.empty():
                turn.failure = StreamStopped("the model stream stopped without finishing")
                return
            continue
        if item is None:
            return
        if isinstance(item, Exception):
            turn.failure = item
            return
        if not isinstance(item, AIMessageChunk):
            turn.failure = TypeError(f"a chat model stream yielded {type(item).__name__}")
            return
        turn.add(item)
        if text := item.text:
            turn.text.append(text)
            await coalescer.add(text)


async def _next(
    queue: asyncio.Queue[Item], reader: asyncio.Task[None], cancelled: asyncio.Task[object]
) -> tuple[Item, bool]:
    """The next item, or (None, False) when the cancel or the reader finished first. A getter
    that lost the race is cancelled and awaited, but an item it took meanwhile is kept. A
    finished reader leaves the race (it would win every time); its queued items are still read.
    """
    if reader.done() and queue.empty():
        return None, False
    getter = asyncio.ensure_future(queue.get())
    racers: set[asyncio.Future[Any]] = {getter, cancelled}
    if not reader.done():
        racers.add(reader)
    try:
        await asyncio.wait(racers, return_when=asyncio.FIRST_COMPLETED)
    finally:
        if not getter.done():
            getter.cancel()
            with suppress(asyncio.CancelledError):
                await getter
    if getter.cancelled():
        return None, False
    return getter.result(), True


def _keep_usage(turn: Turn, item: Item) -> None:
    if isinstance(item, AIMessageChunk) and item.usage_metadata is not None:
        turn.add(
            AIMessageChunk(
                content="",
                usage_metadata=item.usage_metadata,
                response_metadata=item.response_metadata,
            )
        )


async def stop(*tasks: asyncio.Task[None] | asyncio.Task[object], grace_s: float) -> None:
    """Cancel the reader and the cancel waiter; never wait long on a stream that resists."""
    for task in tasks:
        task.cancel()
    done, pending = await asyncio.wait(tasks, timeout=grace_s)
    for task in done:
        _retrieve(task)
    for task in pending:
        log.warning("model.stream_unwind_slow", grace_s=grace_s)
        task.add_done_callback(_retrieve)


def _retrieve(task: asyncio.Task[None] | asyncio.Task[object]) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.warning("model.stream_cleanup_failed", exc_type=type(exc).__name__)
