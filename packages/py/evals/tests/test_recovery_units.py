"""Branch tests for the recovery chat model, the fake effect tool and the report helpers."""

import uuid
from pathlib import Path

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_core.interfaces.tools import ToolContext
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_evals.recovery.adapter import RecoveryChatModel, turn_index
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
    kill_offsets,
)
from threadhaven_providers.errors import classify_error
from threadhaven_providers.scripted_chat import ScriptedProviderError
from threadhaven_providers.testing.chat_contract import Scenario, assert_chat_model_contract

USAGE = Usage(input_tokens=1, output_tokens=1)


def turn(text: str) -> list[ModelEvent]:
    return [TextDelta(text=text), USAGE, Finished(reason="stop")]


def messages(assistant_messages: int) -> list[BaseMessage]:
    history: list[BaseMessage] = [HumanMessage(content="q")]
    return history + [AIMessage(content="a") for _ in range(assistant_messages)]


async def collect(model: RecoveryChatModel, n: int) -> list[AIMessageChunk]:
    chunks: list[AIMessageChunk] = []
    async for chunk in model.astream(messages(n)):
        assert isinstance(chunk, AIMessageChunk)
        chunks.append(chunk)
    return chunks


def total(chunks: list[AIMessageChunk]) -> AIMessageChunk:
    result = chunks[0]
    for chunk in chunks[1:]:
        result += chunk
    return result


def scripted(scenario: Scenario) -> BaseChatModel:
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
            return RecoveryChatModel(turns=[[*ticks, USAGE, Finished(reason="stop")]], delay_s=0.2)
    return RecoveryChatModel(turns=[events])


async def test_the_recovery_model_passes_the_chat_model_contract_suite() -> None:
    await assert_chat_model_contract(scripted)


async def test_the_turn_is_the_number_of_assistant_messages_in_the_call() -> None:
    model = RecoveryChatModel(turns=[turn("zero"), turn("one"), turn("two")])

    texts = [total(await collect(model, n)).text for n in (2, 0, 1, 0)]

    assert texts == ["two", "zero", "one", "zero"]
    assert turn_index(messages(3)) == 3


async def test_a_call_past_the_script_raises_one_non_retryable_error() -> None:
    model = RecoveryChatModel(turns=[turn("only")])

    with pytest.raises(ScriptedProviderError) as raised:
        await collect(model, 1)

    error = classify_error(raised.value)
    assert error is not None
    assert (error.kind, error.retryable) == ("invalid_request", False)


async def test_the_delay_goes_through_the_injected_sleep_once_per_event() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = RecoveryChatModel(turns=[turn("a")], delay_s=0.5, sleep=fake_sleep)
    await collect(model, 0)

    assert sleeps == [0.5, 0.5, 0.5]


async def test_the_fixture_calls_the_effect_twice_then_streams_the_answer() -> None:
    model = RecoveryChatModel.from_json(SCRIPT)

    first, second, answer = [await collect(model, n) for n in range(3)]

    for n, chunks in enumerate((first, second), start=1):
        (call,) = total(chunks).tool_calls
        assert (call["name"], call["id"]) == (NAME, f"effect_{n}")
    assert sum(bool(chunk.text) for chunk in answer) > 10
    assert total(answer).response_metadata["finish_reason"] == "stop"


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


def test_kill_offsets_are_reproducible_and_inside_the_window() -> None:
    offsets = kill_offsets(seed=4, kills=5)

    assert offsets == kill_offsets(seed=4, kills=5)
    assert offsets != kill_offsets(seed=5, kills=5)
    assert all(KILL_WINDOW_S[0] <= offset <= KILL_WINDOW_S[1] for offset in offsets)
