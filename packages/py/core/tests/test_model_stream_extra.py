"""Branch tests for loop/model_stream.py: items that are not chunks, a reader that stops
without its end marker, usage queued behind a cancel, and a stream that resists cancellation."""

import asyncio
from collections.abc import AsyncIterator

import pytest
import structlog
from langchain_core.messages import AIMessage, AIMessageChunk, UsageMetadata
from structlog.testing import LogCapture

from threadhaven_core.loop.coalesce import DeltaCoalescer
from threadhaven_core.loop.model_stream import StreamStopped, Turn, consume, read_turn, stop

type Queue = asyncio.Queue[AIMessage | Exception | None]


async def ignore(text: str) -> None:
    del text


async def park() -> None:
    await asyncio.Event().wait()


def coalescer() -> DeltaCoalescer:
    return DeltaCoalescer(ignore, clock=lambda: 0.0)


async def chunks(*items: AIMessage) -> AsyncIterator[AIMessage]:
    for item in items:
        yield item


async def test_a_stream_item_that_is_not_a_chunk_is_a_failure() -> None:
    turn = await read_turn(chunks(AIMessage(content="whole")), asyncio.Event(), coalescer())

    assert isinstance(turn.failure, TypeError)
    assert turn.total is None


async def test_a_reader_that_stops_without_its_end_marker_is_a_failure() -> None:
    queue: Queue = asyncio.Queue(maxsize=1)
    reader = asyncio.create_task(asyncio.sleep(0))
    await reader
    waiter = asyncio.create_task(asyncio.Event().wait())
    turn = Turn()
    try:
        await consume(queue, reader, waiter, turn, coalescer())
    finally:
        waiter.cancel()

    assert isinstance(turn.failure, StreamStopped)


async def test_items_queued_by_a_finished_reader_are_still_read() -> None:
    queue: Queue = asyncio.Queue(maxsize=1)
    await queue.put(AIMessageChunk(content="last"))
    reader = asyncio.create_task(asyncio.sleep(0))
    await reader
    waiter = asyncio.create_task(asyncio.Event().wait())
    turn = Turn()
    try:
        await consume(queue, reader, waiter, turn, coalescer())
    finally:
        waiter.cancel()

    assert turn.text == ["last"]
    assert isinstance(turn.failure, StreamStopped)  # no end marker followed it


async def test_usage_queued_behind_a_cancel_is_kept_and_its_text_dropped() -> None:
    queue: Queue = asyncio.Queue(maxsize=1)
    usage: UsageMetadata = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
    await queue.put(AIMessageChunk(content="late", usage_metadata=usage))
    reader = asyncio.create_task(park())
    cancel = asyncio.Event()
    cancel.set()
    waiter = asyncio.create_task(cancel.wait())
    await waiter
    turn = Turn()
    try:
        await consume(queue, reader, waiter, turn, coalescer())
    finally:
        reader.cancel()

    assert turn.cancelled
    assert turn.text == []
    used = turn.usage()
    assert used is not None
    assert (used.input_tokens, used.output_tokens) == (3, 2)


async def test_a_stream_that_resists_cancel_is_left_behind_and_logged() -> None:
    release = asyncio.Event()

    async def resists() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise RuntimeError("cleanup broke") from None

    task = asyncio.create_task(resists())
    await asyncio.sleep(0)
    capture = LogCapture()
    structlog.configure(processors=[capture])
    try:
        await stop(task, grace_s=0.01)
        release.set()
        with pytest.raises(RuntimeError):
            await task
        await asyncio.sleep(0)
    finally:
        structlog.reset_defaults()

    events = [line["event"] for line in capture.entries]
    assert events == ["model.stream_unwind_slow", "model.stream_cleanup_failed"]
