"""Branch tests for the recovery adapter, the fake effect tool and the report helpers."""

import asyncio
import uuid
from pathlib import Path

import pytest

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
from threadhaven_core.interfaces.tools import ToolContext
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_evals.recovery.adapter import RecoveryAdapter, turn_index
from threadhaven_evals.recovery.effect_tool import (
    NAME,
    Effect,
    make_effect_tool,
    read_effects,
    read_repeats,
    record_effect,
)
from threadhaven_evals.recovery.harness import (
    KILL_WINDOW_S,
    SCRIPT,
    RecoveryReport,
    duplicate_effects,
    kill_offsets,
    passed,
)
from threadhaven_providers.testing import Scenario, assert_adapter_contract

USAGE = Usage(input_tokens=1, output_tokens=1)


def turn(text: str) -> list[ModelEvent]:
    return [TextDelta(text=text), USAGE, Finished(reason="stop")]


def request(assistant_messages: int) -> ModelRequest:
    messages = [ChatMessage(role="user", content="q")]
    messages += [ChatMessage(role="assistant", content="a")] * assistant_messages
    return ModelRequest(model="m", messages=messages)


async def collect(adapter: RecoveryAdapter, req: ModelRequest) -> list[ModelEvent]:
    return [event async for event in adapter.stream(req)]


def scripted(scenario: Scenario) -> ModelAdapter:
    match scenario:
        case "text":
            events: list[ModelEvent] = [TextDelta(text="Hello"), *turn(" world")]
        case "tool":
            call = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "renewal"}')
            events = [ToolCallReady(call=call), USAGE, Finished(reason="tool_calls")]
        case "rate_limit":
            events = [ProviderError(kind="rate_limit", retryable=True, message="429")]
        case "slow":
            ticks: list[ModelEvent] = [TextDelta(text=f"tick {i} ") for i in range(25)]
            return RecoveryAdapter([[*ticks, USAGE, Finished(reason="stop")]], delay_s=0.2)
    return RecoveryAdapter([events])


async def test_recovery_adapter_passes_the_contract_suite() -> None:
    await assert_adapter_contract(scripted)


async def test_the_turn_is_the_number_of_assistant_messages_in_the_request() -> None:
    adapter = RecoveryAdapter([turn("zero"), turn("one"), turn("two")])

    texts = [(await collect(adapter, request(n)))[0] for n in (2, 0, 1, 0)]

    assert texts == [TextDelta(text=t) for t in ("two", "zero", "one", "zero")]
    assert turn_index(request(3)) == 3


async def test_a_request_past_the_script_gets_one_non_retryable_error() -> None:
    adapter = RecoveryAdapter([turn("only")])

    events = await collect(adapter, request(1))

    assert len(events) == 1
    assert isinstance(events[0], ProviderError)
    assert not events[0].retryable
    assert events[0].kind == "invalid_request"


async def test_the_delay_goes_through_the_injected_sleep_once_per_event() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    adapter = RecoveryAdapter([turn("a")], delay_s=0.5, sleep=fake_sleep)
    await collect(adapter, request(0))

    assert sleeps == [0.5, 0.5, 0.5]


async def test_cancel_before_the_stream_starts_yields_usage_then_cancelled() -> None:
    cancel = asyncio.Event()
    cancel.set()

    events = [e async for e in RecoveryAdapter([turn("a")]).stream(request(0), cancel=cancel)]

    assert events == [Usage(input_tokens=0, output_tokens=0), Finished(reason="cancelled")]


async def test_cancel_after_the_scripted_usage_adds_no_second_usage() -> None:
    cancel = asyncio.Event()
    stream = RecoveryAdapter([[USAGE, Finished(reason="stop")]]).stream(request(0), cancel=cancel)

    events: list[ModelEvent] = [await anext(stream)]
    cancel.set()
    events.extend([event async for event in stream])

    assert events == [USAGE, Finished(reason="cancelled")]


async def test_the_fixture_calls_the_effect_twice_then_streams_the_answer() -> None:
    adapter = RecoveryAdapter.from_json(SCRIPT)

    first, second, answer = [await collect(adapter, request(n)) for n in range(3)]

    for n, events in enumerate((first, second), start=1):
        assert isinstance(events[0], ToolCallReady)
        assert events[0].call.name == NAME
        assert events[0].call.id == f"effect_{n}"
    deltas = [event for event in answer if isinstance(event, TextDelta)]
    assert len(deltas) > 10
    assert answer[-1] == Finished(reason="stop")


def test_record_effect_logs_a_key_once_and_counts_each_repeat(tmp_path: Path) -> None:
    log_path = tmp_path / "effects.log"
    effect = Effect("run-1:call-1", "effect 1")

    results = [record_effect(log_path, effect) for _ in range(3)]
    other = record_effect(log_path, Effect("run-1:call-2", "effect 2"))

    assert results == [True, False, False]
    assert other is True
    assert read_effects(log_path) == [effect, Effect("run-1:call-2", "effect 2")]
    assert read_repeats(log_path) == [effect, effect]
    assert effect.run_id == "run-1"


def test_reading_logs_that_do_not_exist_gives_nothing(tmp_path: Path) -> None:
    assert read_effects(tmp_path / "effects.log") == []
    assert read_repeats(tmp_path / "effects.log") == []


async def test_the_tool_keys_effects_by_run_and_call_and_reports_a_repeat(tmp_path: Path) -> None:
    log_path = tmp_path / "effects.log"
    registry = ToolRegistry()
    registry.register(make_effect_tool(log_path))
    run_id = uuid.uuid4()
    ctx = ToolContext(run_id=run_id, tool_call_id="effect_1", workspace_dir=tmp_path)

    first = await registry.call(NAME, '{"label": "effect 1"}', ctx)
    again = await registry.call(NAME, '{"label": "effect 1"}', ctx)

    assert (first.ok, first.content) == (True, "recorded effect 1")
    assert (again.ok, again.content) == (True, "effect 1 was already recorded")
    assert read_effects(log_path) == [Effect(f"{run_id}:effect_1", "effect 1")]
    assert len(read_repeats(log_path)) == 1


async def test_the_tool_rejects_a_label_that_could_break_the_log(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(make_effect_tool(tmp_path / "effects.log"))
    ctx = ToolContext(run_id=uuid.uuid4(), tool_call_id="c", workspace_dir=tmp_path)

    result = await registry.call(NAME, '{"label": "a\\tb\\nc"}', ctx)

    assert not result.ok
    assert result.content.startswith("invalid arguments")
    assert not (tmp_path / "effects.log").exists()


def test_duplicate_effects_counts_extra_performances_of_this_harness_runs() -> None:
    mine, other = uuid.uuid4(), uuid.uuid4()
    effects = [
        Effect(f"{mine}:effect_1", "effect 1"),
        Effect(f"{mine}:effect_1", "effect 1"),  # the same key twice: the dedup failed
        Effect(f"{mine}:effect_9", "effect 1"),  # a new key for the same effect
        Effect(f"{mine}:effect_2", "effect 2"),
        Effect(f"{other}:effect_1", "effect 1"),
        Effect(f"{other}:effect_1", "effect 1"),  # not one of the runs asked about
    ]

    assert duplicate_effects(effects, [mine]) == 2
    assert duplicate_effects(effects[3:5], [mine, other]) == 0


def test_kill_offsets_are_reproducible_and_inside_the_window() -> None:
    offsets = kill_offsets(seed=4, kills=5)

    assert offsets == kill_offsets(seed=4, kills=5)
    assert offsets != kill_offsets(seed=5, kills=5)
    assert all(KILL_WINDOW_S[0] <= offset <= KILL_WINDOW_S[1] for offset in offsets)


@pytest.mark.parametrize(
    ("change", "ok"),
    [
        ({}, True),
        ({"completed": 9}, False),
        ({"kills": 4}, False),
        ({"duplicate_effects": 1}, False),
        ({"duplicate_messages": 1}, False),
    ],
)
def test_passed_needs_every_run_done_every_kill_and_no_duplicate(
    change: dict[str, int], ok: bool
) -> None:
    fields = {
        "runs": 10,
        "completed": 10,
        "kills": 5,
        "duplicate_effects": 0,
        "duplicate_messages": 0,
        "resumed_attempts": 7,
    }
    assert passed(RecoveryReport(**(fields | change)), kills=5) is ok
