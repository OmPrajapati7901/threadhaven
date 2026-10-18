"""Locked tests for P0-10: the scripted fake adapter replays turns in order, records requests,
reports exhaustion, ends a turn on ProviderError, honours cancel and loads a JSON script."""

import asyncio
from pathlib import Path

import pytest

from threadhaven_contracts.model_io import (
    ChatMessage,
    Finished,
    ModelEvent,
    ModelRequest,
    ProviderError,
    TextDelta,
    ToolCallReady,
    Usage,
)
from threadhaven_providers.fake import ScriptedAdapter, ScriptExhausted

FIXTURE = Path(__file__).parent.parent / "fixtures" / "fake_script.json"
USAGE = Usage(input_tokens=1, output_tokens=1)
STOP = Finished(reason="stop")


def request(text: str = "hi") -> ModelRequest:
    return ModelRequest(model="fake", messages=[ChatMessage(role="user", content=text)])


async def drain(adapter: ScriptedAdapter, req: ModelRequest | None = None) -> list[ModelEvent]:
    return [event async for event in adapter.stream(req or request())]


async def test_turns_are_consumed_in_order() -> None:
    first: list[ModelEvent] = [TextDelta(text="one"), USAGE, STOP]
    second: list[ModelEvent] = [TextDelta(text="two"), USAGE, STOP]
    adapter = ScriptedAdapter([first, second])

    assert await drain(adapter) == first
    assert await drain(adapter) == second


async def test_requests_records_every_request() -> None:
    adapter = ScriptedAdapter([[USAGE, STOP], [USAGE, STOP]])
    first, second = request("a"), request("b")

    await drain(adapter, first)
    await drain(adapter, second)

    assert adapter.requests == [first, second]


async def test_stream_after_the_last_turn_raises_script_exhausted() -> None:
    adapter = ScriptedAdapter([[USAGE, STOP]])
    await drain(adapter)

    with pytest.raises(ScriptExhausted):
        await drain(adapter)


async def test_a_provider_error_ends_the_turn() -> None:
    error = ProviderError(kind="server", retryable=True, message="boom")
    adapter = ScriptedAdapter([[TextDelta(text="partial"), error, TextDelta(text="never")]])

    assert await drain(adapter) == [TextDelta(text="partial"), error]


async def test_setting_cancel_mid_turn_yields_finished_cancelled() -> None:
    turn: list[ModelEvent] = [TextDelta(text=str(i)) for i in range(5)]
    turn.extend([USAGE, STOP])
    adapter = ScriptedAdapter([turn])
    cancel = asyncio.Event()
    stream = adapter.stream(request(), cancel=cancel)

    events: list[ModelEvent] = [await anext(stream)]
    cancel.set()
    events.extend([event async for event in stream])

    assert events[0] == TextDelta(text="0")
    assert events[-1] == Finished(reason="cancelled")
    assert sum(isinstance(event, Usage) for event in events) == 1
    assert len(events) < len(turn)


async def test_from_json_loads_the_fixture_script() -> None:
    adapter = ScriptedAdapter.from_json(FIXTURE)

    first = await drain(adapter)
    second = await drain(adapter)
    third = await drain(adapter)

    assert any(isinstance(event, TextDelta) for event in first)
    calls = [event.call for event in second if isinstance(event, ToolCallReady)]
    assert [call.name for call in calls] == ["kb.search"]
    assert "leases.md" in "".join(e.text for e in third if isinstance(e, TextDelta))
    with pytest.raises(ScriptExhausted):
        await drain(adapter)
