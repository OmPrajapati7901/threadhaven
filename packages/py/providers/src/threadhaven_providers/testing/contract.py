"""Shared contract suite: proves a model adapter follows the stream rules.

The rules live in ``threadhaven_core.interfaces.model``. Every assertion message starts with the
rule it checks ("rule 1: ...") so a failing adapter points straight at the broken promise. Rule 5
(adapters never retry) shows up here only as "a failure yields exactly one ProviderError".
"""

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from typing import Literal, NoReturn

from threadhaven_contracts.model_io import (
    ChatMessage,
    Finished,
    ModelEvent,
    ModelRequest,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallReady,
    ToolSchema,
    Usage,
)
from threadhaven_core.interfaces import ModelAdapter

Scenario = Literal["text", "tool", "rate_limit", "slow"]
AdapterFactory = Callable[[Scenario], ModelAdapter]

SCENARIO_TIMEOUT_S = 10.0  # longer than the 5 s "slow" scenario
CANCEL_DEADLINE_S = 1.0
EXPECTED_TEXT = "Hello world"
EXPECTED_TOOL = "kb.search"
EXPECTED_ARGUMENTS = {"query": "renewal"}


def fail(message: str) -> NoReturn:
    """Report a broken rule; a plain raise, so the suite also works under ``python -O``."""
    raise AssertionError(message)


def contract_request() -> ModelRequest:
    """The request every scenario receives; adapters under test may ignore it."""
    return ModelRequest(
        model="contract-test",
        messages=[ChatMessage(role="user", content="When is the renewal?")],
        tools=[
            ToolSchema(
                name=EXPECTED_TOOL,
                description="Search the knowledge base.",
                parameters={"type": "object", "properties": {"query": {"type": "string"}}},
            )
        ],
    )


async def assert_adapter_contract(factory: AdapterFactory) -> None:
    """Run every scenario and assert the stream rules. Scenario meanings:
    text: replies "Hello world" in at least two deltas;
    tool: one call to "kb.search" with arguments {"query": "renewal"};
    rate_limit: fails with kind="rate_limit", retryable=True;
    slow: streams one delta per 200 ms for 5 s (used for the cancel rule)."""
    await check_text(factory("text"))
    await check_tool(factory("tool"))
    await check_rate_limit(factory("rate_limit"))
    await check_cancel(factory("slow"))


async def collect(adapter: ModelAdapter, scenario: Scenario) -> list[ModelEvent]:
    """Drain one stream, failing instead of hanging when it never ends."""
    events: list[ModelEvent] = []
    stream = adapter.stream(contract_request())
    try:
        async with asyncio.timeout(SCENARIO_TIMEOUT_S):
            events.extend([event async for event in stream])
    except TimeoutError:
        fail(f"scenario {scenario}: stream did not end within {SCENARIO_TIMEOUT_S} s")
    finally:
        await close(stream)
    return events


async def close(stream: AsyncIterator[ModelEvent]) -> None:
    if isinstance(stream, AsyncGenerator):
        await stream.aclose()


def assert_success_shape(events: list[ModelEvent], scenario: Scenario) -> Finished:
    """Rules 1 and 2 for a stream that should succeed; returns its Finished event.

    Once there is no ProviderError, exactly one Finished at the end and exactly one Usage right
    before it, everything earlier is necessarily a TextDelta or a ToolCallReady.
    """
    errors = [event for event in events if isinstance(event, ProviderError)]
    if errors:
        fail(f"rule 2: scenario {scenario} failed unexpectedly: {errors[0]!r}")
    finished = [event for event in events if isinstance(event, Finished)]
    if len(finished) != 1:
        fail(f"rule 1: scenario {scenario} yielded {len(finished)} Finished events, expected 1")
    trailing = events[events.index(finished[0]) + 1 :]
    if trailing:
        fail(f"rule 1: scenario {scenario} yielded {type(trailing[0]).__name__} after Finished")
    usages = [event for event in events if isinstance(event, Usage)]
    if len(usages) != 1 or events[-2:] != [usages[0], finished[0]]:
        fail(
            f"rule 1: scenario {scenario} must yield exactly one Usage right before Finished, "
            f"got {len(usages)} Usage events"
        )
    return finished[0]


async def check_text(adapter: ModelAdapter) -> None:
    events = await collect(adapter, "text")
    finished = assert_success_shape(events, "text")
    deltas = [event.text for event in events if isinstance(event, TextDelta)]
    if len(deltas) < 2:
        fail(f"scenario text: expected at least two deltas, got {len(deltas)}")
    if "".join(deltas) != EXPECTED_TEXT:
        fail(f"scenario text: expected {EXPECTED_TEXT!r}, got {''.join(deltas)!r}")
    if finished.reason != "stop":
        fail(f"scenario text: expected reason 'stop', got {finished!r}")


def parse_arguments(call: ToolCall) -> object:
    """Rule 3: arguments_json must be complete JSON text."""
    try:
        return json.loads(call.arguments_json)
    except json.JSONDecodeError:
        fail(f"rule 3: tool call {call.id} has partial arguments_json {call.arguments_json!r}")


async def check_tool(adapter: ModelAdapter) -> None:
    events = await collect(adapter, "tool")
    assert_success_shape(events, "tool")
    calls = [event.call for event in events if isinstance(event, ToolCallReady)]
    arguments = [parse_arguments(call) for call in calls]
    if len(calls) != 1:
        fail(f"rule 3: scenario tool expected one complete call, got {len(calls)}")
    if calls[0].name != EXPECTED_TOOL:
        fail(f"scenario tool: expected {EXPECTED_TOOL}, got {calls[0].name}")
    if arguments[0] != EXPECTED_ARGUMENTS:
        fail(f"scenario tool: expected arguments {EXPECTED_ARGUMENTS}, got {arguments[0]}")


async def check_rate_limit(adapter: ModelAdapter) -> None:
    events = await collect(adapter, "rate_limit")
    if not events or not isinstance(events[0], ProviderError):
        fail(f"rule 2: scenario rate_limit must start with a ProviderError, got {events[:1]!r}")
    if len(events) != 1:
        fail(f"rule 2: scenario rate_limit yielded {type(events[1]).__name__} after ProviderError")
    error = events[0]
    if error.kind != "rate_limit" or not error.retryable:
        fail(f"scenario rate_limit: expected kind='rate_limit', retryable=True, got {error!r}")


async def check_cancel(adapter: ModelAdapter) -> None:
    """Rule 4: after the first delta, set cancel; Finished(cancelled) must end the stream in 1 s."""
    cancel = asyncio.Event()
    stream = adapter.stream(contract_request(), cancel=cancel)
    events: list[ModelEvent] = []
    try:
        async with asyncio.timeout(SCENARIO_TIMEOUT_S):
            events.append(await anext(stream))
        cancel.set()
        async with asyncio.timeout(CANCEL_DEADLINE_S):
            events.extend([event async for event in stream])
    except TimeoutError:
        fail(f"rule 4: stream did not stop within {CANCEL_DEADLINE_S} s of cancel being set")
    except StopAsyncIteration:
        fail("rule 4: scenario slow ended before its first event, so cancel could not be tested")
    finally:
        await close(stream)
    finished = assert_success_shape(events, "slow")
    if finished.reason != "cancelled":
        fail(
            f"rule 4: after cancel the stream must finish with reason 'cancelled', got {finished!r}"
        )
