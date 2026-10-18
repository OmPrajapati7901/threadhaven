"""Every failure branch of the adapter contract suite names what broke (beyond the locked tests)."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Self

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
from threadhaven_core.interfaces import ModelAdapter
from threadhaven_providers.testing import Scenario, assert_adapter_contract, contract

USAGE = Usage(input_tokens=1, output_tokens=1)
STOP = Finished(reason="stop")
CALL = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "renewal"}')

GOOD: dict[Scenario, list[ModelEvent]] = {
    "text": [TextDelta(text="Hello"), TextDelta(text=" world"), USAGE, STOP],
    "tool": [ToolCallReady(call=CALL), USAGE, Finished(reason="tool_calls")],
    "rate_limit": [ProviderError(kind="rate_limit", retryable=True, message="429")],
}


class ScriptedAdapter:
    """Replays fixed events; "slow" yields one delta, waits for cancel, then finishes cancelled."""

    def __init__(self, events: list[ModelEvent] | None, finish_on_cancel: bool = True) -> None:
        self.events = events
        self.finish_on_cancel = finish_on_cancel

    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        if self.events is not None:
            for event in self.events:
                yield event
            return
        yield TextDelta(text="tick")
        if cancel is not None:
            await cancel.wait()
        yield USAGE
        yield Finished(reason="cancelled" if self.finish_on_cancel else "stop")


def factory_with(
    scenario: Scenario | None = None, events: list[ModelEvent] | None = None
) -> Callable[[Scenario], ModelAdapter]:
    def build(name: Scenario) -> ModelAdapter:
        if name == scenario:
            return ScriptedAdapter(events)
        return ScriptedAdapter(GOOD.get(name))

    return build


async def test_the_scripted_adapter_passes() -> None:
    await assert_adapter_contract(factory_with())


@pytest.mark.parametrize(
    ("scenario", "events", "message"),
    [
        ("text", [ProviderError(kind="server", retryable=True, message="x")], r"rule 2.*text"),
        ("text", [TextDelta(text="Hello world"), USAGE], r"rule 1.*0 Finished"),
        ("text", [TextDelta(text="Hello world"), USAGE, STOP, STOP], r"rule 1.*2 Finished"),
        ("text", [USAGE, TextDelta(text="Hello world"), STOP], r"rule 1.*Usage right before"),
        ("text", [TextDelta(text="Hello"), TextDelta(text=" world"), USAGE, USAGE, STOP], "Usage"),
        ("text", [TextDelta(text="Hello world"), USAGE, STOP], r"at least two deltas"),
        ("text", [TextDelta(text="Hi"), TextDelta(text="!"), USAGE, STOP], r"expected 'Hello"),
        (
            "text",
            [TextDelta(text="Hello"), TextDelta(text=" world"), USAGE, Finished(reason="length")],
            r"reason 'stop'",
        ),
        ("tool", [USAGE, STOP], r"rule 3.*got 0"),
        (
            "tool",
            [ToolCallReady(call=CALL.model_copy(update={"name": "kb.read"})), USAGE, STOP],
            r"expected kb\.search",
        ),
        (
            "tool",
            [ToolCallReady(call=CALL.model_copy(update={"arguments_json": "{}"})), USAGE, STOP],
            r"expected arguments",
        ),
        ("rate_limit", [], r"rule 2.*start with a ProviderError"),
        ("rate_limit", [*GOOD["rate_limit"], STOP], r"rule 2.*Finished after ProviderError"),
        (
            "rate_limit",
            [ProviderError(kind="rate_limit", retryable=False, message="429")],
            r"retryable=True",
        ),
        (
            "rate_limit",
            [ProviderError(kind="server", retryable=True, message="500")],
            r"kind='rate_limit'",
        ),
        ("slow", [], r"rule 4.*ended before its first event"),
    ],
)
async def test_a_broken_scenario_fails_with_a_named_reason(
    scenario: Scenario, events: list[ModelEvent], message: str
) -> None:
    with pytest.raises(AssertionError, match=message):
        await assert_adapter_contract(factory_with(scenario, events))


async def test_a_stream_that_finishes_without_reason_cancelled_fails_rule_4() -> None:
    def build(name: Scenario) -> ModelAdapter:
        return ScriptedAdapter(GOOD.get(name), finish_on_cancel=False)

    with pytest.raises(AssertionError, match=r"rule 4.*reason 'cancelled'"):
        await assert_adapter_contract(build)


class NeverEnds:
    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        yield TextDelta(text="Hello")
        await asyncio.Event().wait()
        yield STOP  # pragma: no cover - never reached


async def test_a_stream_that_never_ends_fails_instead_of_hanging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(contract, "SCENARIO_TIMEOUT_S", 0.05)

    with pytest.raises(AssertionError, match=r"scenario text: stream did not end"):
        await assert_adapter_contract(lambda _: NeverEnds())


class IteratorStream:
    """A class-based async iterator (no aclose), as an adapter may return."""

    def __init__(self, events: list[ModelEvent]) -> None:
        self.pending = list(events)

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> ModelEvent:
        if not self.pending:
            raise StopAsyncIteration
        return self.pending.pop(0)


class IteratorAdapter:
    def __init__(self, events: list[ModelEvent]) -> None:
        self.events = events

    def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        return IteratorStream(self.events)


async def test_a_plain_async_iterator_stream_is_accepted() -> None:
    events = await contract.collect(IteratorAdapter(GOOD["text"]), "text")

    assert events == GOOD["text"]
