"""Shared behavioral contract for every LangChain chat-model provider."""

# pyright: reportUnknownMemberType=false
# ADR-0005: LangChain's bind_tools signature includes partially unknown members.

import asyncio
import json
from collections.abc import Callable
from contextlib import suppress
from typing import Literal, NoReturn

from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    message_chunk_to_message,
)
from langchain_core.runnables import Runnable

from threadhaven_providers.errors import classify_error

type Scenario = Literal["text", "tool", "rate_limit", "slow"]
type ChatModelFactory = Callable[[Scenario], BaseChatModel]
type BoundModel = Runnable[LanguageModelInput, AIMessage]

SCENARIO_TIMEOUT_S = 10.0
CANCEL_DEADLINE_S = 1.0
EXPECTED_TEXT = "Hello world"
EXPECTED_TOOL = "kb.search"
EXPECTED_ARGUMENTS = {"query": "renewal"}


def _fail(rule: int, message: str) -> NoReturn:
    raise AssertionError(f"rule {rule}: {message}")


def _bind(model: BaseChatModel) -> BoundModel:
    return model.bind_tools(
        [
            {
                "type": "function",
                "function": {
                    "name": EXPECTED_TOOL,
                    "description": "Search the knowledge base.",
                    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
                },
            }
        ]
    )


async def assert_chat_model_contract(factory: ChatModelFactory) -> None:
    """Check streamed text, complete tools, classified rate limits and prompt cancellation."""
    await _check_text(_bind(factory("text")))
    await _check_tool(_bind(factory("tool")))
    await _check_rate_limit(_bind(factory("rate_limit")))
    await _check_cancel(_bind(factory("slow")))


async def _collect(model: BoundModel, rule: int) -> list[AIMessageChunk]:
    chunks: list[AIMessageChunk] = []
    try:
        async with asyncio.timeout(SCENARIO_TIMEOUT_S):
            async for chunk in model.astream([HumanMessage("When is the renewal?")]):
                if not isinstance(chunk, AIMessageChunk):
                    _fail(rule, "stream must yield AIMessageChunk values")
                chunks.append(chunk)
    except AssertionError:
        raise
    except Exception as exc:
        _fail(rule, f"stream failed: {exc}")
    return chunks


def _aggregate(chunks: list[AIMessageChunk], rule: int) -> AIMessageChunk:
    if not chunks:
        _fail(rule, "stream returned no chunks")
    total = chunks[0]
    try:
        for chunk in chunks[1:]:
            total += chunk
    except (TypeError, ValueError) as exc:
        _fail(rule, f"chunks could not aggregate: {exc}")
    return total


async def _check_text(model: BoundModel) -> None:
    chunks = await _collect(model, 1)
    if sum(chunk.usage_metadata is not None for chunk in chunks) != 1:
        _fail(1, "text stream must carry usage metadata in exactly one chunk")
    if sum(bool(chunk.content) for chunk in chunks) < 2:
        _fail(1, "text must arrive in at least two chunks")
    message = message_chunk_to_message(_aggregate(chunks, 1))
    if not isinstance(message, AIMessage) or message.content != EXPECTED_TEXT:
        _fail(1, f"text must add up to {EXPECTED_TEXT!r}")


async def _check_tool(model: BoundModel) -> None:
    chunks = await _collect(model, 2)
    message = _aggregate(chunks, 2)
    if sum(chunk.usage_metadata is not None for chunk in chunks) != 1:
        _fail(1, "tool stream must carry usage metadata in exactly one chunk")
    # LangChain repairs partial JSON while streaming; the contract requires complete JSON.
    for raw_call in message.tool_call_chunks:
        try:
            json.loads(raw_call["args"] or "")
        except json.JSONDecodeError:
            _fail(2, "tool arguments must be complete JSON")
    if message.invalid_tool_calls or len(message.tool_calls) != 1:
        _fail(2, "expected one complete tool call and no invalid tool calls")
    call = message.tool_calls[0]
    if call["name"] != EXPECTED_TOOL or call["args"] != EXPECTED_ARGUMENTS:
        _fail(2, "tool name or complete arguments differ from the expected call")


async def _check_rate_limit(model: BoundModel) -> None:
    try:
        async with asyncio.timeout(SCENARIO_TIMEOUT_S):
            async for _ in model.astream([HumanMessage("When is the renewal?")]):
                _fail(3, "rate_limit must raise before yielding a chunk")
    except AssertionError:
        raise
    except Exception as exc:
        error = classify_error(exc)
        if error is None or error.kind != "rate_limit" or not error.retryable:
            _fail(3, "rate_limit must raise a retryable rate_limit provider error")
    else:
        _fail(3, "rate_limit did not raise")


async def _check_cancel(model: BoundModel) -> None:
    first = asyncio.Event()

    async def consume() -> None:
        async for _ in model.astream([HumanMessage("When is the renewal?")]):
            first.set()

    task = asyncio.create_task(consume())
    ready = asyncio.create_task(first.wait())
    try:
        done, _ = await asyncio.wait(
            {task, ready}, timeout=SCENARIO_TIMEOUT_S, return_when=asyncio.FIRST_COMPLETED
        )
        if ready not in done or task.done():
            _fail(4, "slow stream did not remain active after its first chunk")
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=CANCEL_DEADLINE_S)
        if task not in done:
            _fail(4, f"stream did not finish within {CANCEL_DEADLINE_S} s after cancel")
        if not task.cancelled():
            _fail(4, "stream suppressed cancel or failed during cancellation")
    finally:
        ready.cancel()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await ready
        # A broken provider can resist repeated cancellation: never let draining it hang the suite.
        done, _ = await asyncio.wait({task}, timeout=CANCEL_DEADLINE_S)
        if task in done:
            _retrieve_result(task)
        else:
            task.add_done_callback(_retrieve_result)


def _retrieve_result(task: asyncio.Task[None]) -> None:
    """Retrieve cleanup failures without masking the rule failure already reported."""
    if not task.cancelled():
        task.exception()
