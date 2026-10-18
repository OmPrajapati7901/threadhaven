"""Locked tests for P0-09: the shared adapter contract suite accepts a correct adapter and
rejects adapters that break a stream rule, naming the rule in the failure message."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ModelRequest,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_providers.testing import Scenario, assert_adapter_contract

SLOW_INTERVAL_S = 0.2
SLOW_DELTAS = 25  # one delta per 200 ms for 5 s


class ToyAdapter:
    """A correct adapter driven by a scenario name."""

    def __init__(self, scenario: Scenario) -> None:
        self.scenario: Scenario = scenario

    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        match self.scenario:
            case "text":
                yield TextDelta(text="Hello")
                yield TextDelta(text=" world")
                yield Usage(input_tokens=5, output_tokens=2)
                yield Finished(reason="stop")
            case "tool":
                for event in self.tool_events():
                    yield event
                yield Usage(input_tokens=5, output_tokens=7)
                yield Finished(reason="tool_calls")
            case "rate_limit":
                yield ProviderError(kind="rate_limit", retryable=True, message="429")
            case "slow":
                async for event in self.slow(cancel):
                    yield event

    def tool_events(self) -> list[ModelEvent]:
        call = ToolCall(id="call_1", name="kb.search", arguments_json='{"query": "renewal"}')
        return [ToolCallReady(call=call)]

    async def slow(self, cancel: asyncio.Event | None) -> AsyncIterator[ModelEvent]:
        event = cancel or asyncio.Event()
        for index in range(SLOW_DELTAS):
            yield TextDelta(text=f"tick {index} ")
            try:
                async with asyncio.timeout(SLOW_INTERVAL_S):
                    await event.wait()
            except TimeoutError:
                continue
            yield Usage(input_tokens=5, output_tokens=index + 1)
            yield Finished(reason="cancelled")
            return
        yield Usage(input_tokens=5, output_tokens=SLOW_DELTAS)
        yield Finished(reason="stop")


class OmitsUsage(ToyAdapter):
    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        async for event in super().stream(request, cancel=cancel):
            if not isinstance(event, Usage):
                yield event


class TextAfterFinished(ToyAdapter):
    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        async for event in super().stream(request, cancel=cancel):
            yield event
        yield TextDelta(text="one more thing")


class PartialToolCall(ToyAdapter):
    def tool_events(self) -> list[ModelEvent]:
        return [
            ToolCallReady(call=ToolCall(id="call_1", name="kb.search", arguments_json='{"que')),
            ToolCallReady(
                call=ToolCall(id="call_1", name="kb.search", arguments_json='ry": "renewal"}')
            ),
        ]


class IgnoresCancel(ToyAdapter):
    async def slow(self, cancel: asyncio.Event | None) -> AsyncIterator[ModelEvent]:
        for index in range(SLOW_DELTAS):
            yield TextDelta(text=f"tick {index} ")
            await asyncio.sleep(SLOW_INTERVAL_S)
        yield Usage(input_tokens=5, output_tokens=SLOW_DELTAS)
        yield Finished(reason="stop")


async def test_a_correct_adapter_passes() -> None:
    await assert_adapter_contract(ToyAdapter)


async def test_an_adapter_that_omits_usage_fails_rule_1() -> None:
    with pytest.raises(AssertionError, match=r"rule 1\b.*Usage"):
        await assert_adapter_contract(OmitsUsage)


async def test_an_adapter_that_emits_text_after_finished_fails_rule_1() -> None:
    with pytest.raises(AssertionError, match=r"rule 1\b.*Finished"):
        await assert_adapter_contract(TextAfterFinished)


async def test_an_adapter_that_emits_a_partial_tool_call_fails_rule_3() -> None:
    with pytest.raises(AssertionError, match=r"rule 3\b"):
        await assert_adapter_contract(PartialToolCall)


async def test_an_adapter_that_ignores_cancel_fails_rule_4() -> None:
    with pytest.raises(AssertionError, match=r"rule 4\b.*cancel"):
        await assert_adapter_contract(IgnoresCancel)
