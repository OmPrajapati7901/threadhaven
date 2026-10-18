"""The scripted fake adapter passes the shared adapter contract suite; extra branch tests."""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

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
from threadhaven_core.interfaces import ModelAdapter
from threadhaven_providers.fake import ScriptedAdapter
from threadhaven_providers.testing import Scenario, assert_adapter_contract

USAGE = Usage(input_tokens=1, output_tokens=1)
SLOW_DELTAS = 25
SLOW_INTERVAL_S = 0.2


def scripted(scenario: Scenario) -> ModelAdapter:
    match scenario:
        case "text":
            turn: list[ModelEvent] = [
                TextDelta(text="Hello"),
                TextDelta(text=" world"),
                USAGE,
                Finished(reason="stop"),
            ]
        case "tool":
            call = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "renewal"}')
            turn = [ToolCallReady(call=call), USAGE, Finished(reason="tool_calls")]
        case "rate_limit":
            turn = [ProviderError(kind="rate_limit", retryable=True, message="429")]
        case "slow":
            turn = [TextDelta(text=f"tick {i} ") for i in range(SLOW_DELTAS)]
            turn += [USAGE, Finished(reason="stop")]
            return ScriptedAdapter([turn], delay_s=SLOW_INTERVAL_S)
    return ScriptedAdapter([turn])


def request() -> ModelRequest:
    return ModelRequest(model="fake", messages=[ChatMessage(role="user", content="hi")])


async def test_scripted_adapter_passes_the_contract_suite() -> None:
    await assert_adapter_contract(scripted)


async def test_delay_is_applied_through_the_injected_sleep_once_per_event() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    adapter = ScriptedAdapter(
        [[TextDelta(text="a"), USAGE, Finished(reason="stop")]], delay_s=0.5, sleep=fake_sleep
    )
    events = [event async for event in adapter.stream(request())]

    assert len(events) == 3
    assert sleeps == [0.5, 0.5, 0.5]


async def test_cancel_set_before_the_stream_starts_yields_usage_then_cancelled() -> None:
    adapter = ScriptedAdapter([[TextDelta(text="a"), USAGE, Finished(reason="stop")]])
    cancel = asyncio.Event()
    cancel.set()

    events = [event async for event in adapter.stream(request(), cancel=cancel)]

    assert events == [Usage(input_tokens=0, output_tokens=0), Finished(reason="cancelled")]


async def test_cancel_after_scripted_usage_does_not_add_a_second_usage() -> None:
    turn: list[ModelEvent] = [USAGE, Finished(reason="stop")]
    adapter = ScriptedAdapter([turn])
    cancel = asyncio.Event()
    stream = adapter.stream(request(), cancel=cancel)

    events: list[ModelEvent] = [await anext(stream)]
    cancel.set()
    events.extend([event async for event in stream])

    assert events == [USAGE, Finished(reason="cancelled")]


def test_from_json_rejects_an_unknown_event_type(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"turns": [[{"type": "nope"}]]}), encoding="utf-8")

    with pytest.raises(ValidationError):
        ScriptedAdapter.from_json(path)


def test_from_json_rejects_a_file_without_turns(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text("{}", encoding="utf-8")

    with pytest.raises(KeyError):
        ScriptedAdapter.from_json(path)
