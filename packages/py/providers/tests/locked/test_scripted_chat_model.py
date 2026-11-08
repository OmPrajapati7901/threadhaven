"""Locked tests for P1-01: ScriptedChatModel plays the P0 JSON script format as a LangChain chat
model. One event becomes one chunk, a provider_error raises a typed error, each call plays the
next turn and records its messages, and the delay goes through the injected sleep."""

from collections.abc import Sequence
from pathlib import Path

import pytest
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
from threadhaven_providers.scripted_chat import (
    ScriptedChatModel,
    ScriptedProviderError,
    ScriptExhausted,
)

REPO = Path(__file__).resolve().parents[5]
E2E_SCRIPT = REPO / "apps" / "web" / "e2e" / "fixtures" / "chat_script.json"
USAGE = Usage(input_tokens=5, output_tokens=2)
STOP = Finished(reason="stop")
SEARCH_TOOL = {
    "name": "kb.search",
    "description": "Search the knowledge base.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
}


def hello() -> list[ModelEvent]:
    return [TextDelta(text="Hello"), TextDelta(text=" world"), USAGE, STOP]


async def stream(
    model: ScriptedChatModel, messages: Sequence[BaseMessage] = (HumanMessage("hi"),)
) -> list[AIMessageChunk]:
    return [chunk async for chunk in model.astream(list(messages))]


def aggregate(chunks: list[AIMessageChunk]) -> AIMessageChunk:
    total = chunks[0]
    for chunk in chunks[1:]:
        total = total + chunk
    return total


async def test_from_json_streams_the_e2e_script() -> None:
    model = ScriptedChatModel.from_json(E2E_SCRIPT)

    first = aggregate(await stream(model))
    second = aggregate(await stream(model))

    assert [(call["name"], call["args"], call["id"]) for call in first.tool_calls] == [
        ("kb.search", {"query": "lease renewal date"}, "call_1")
    ]
    assert first.invalid_tool_calls == []
    assert first.usage_metadata is not None
    assert first.usage_metadata["input_tokens"] == 40
    assert first.usage_metadata["output_tokens"] == 9
    assert first.usage_metadata["total_tokens"] == 49
    assert first.response_metadata["finish_reason"] == "tool_calls"
    assert isinstance(second.content, str)
    assert "leases.md" in second.content


async def test_text_deltas_arrive_as_separate_chunks() -> None:
    chunks = await stream(ScriptedChatModel(turns=[hello()]))

    texts = [chunk.content for chunk in chunks if chunk.content]
    assert texts == ["Hello", " world"]
    assert aggregate(chunks).content == "Hello world"
    assert sum(chunk.usage_metadata is not None for chunk in chunks) == 1


async def test_two_tool_calls_in_one_turn_stay_separate() -> None:
    first = ToolCall(id="call_1", name="kb.search", arguments_json='{"query": "a"}')
    second = ToolCall(id="call_2", name="kb.search", arguments_json='{"query": "b"}')
    turn: list[ModelEvent] = [
        ToolCallReady(call=first),
        ToolCallReady(call=second),
        USAGE,
        Finished(reason="tool_calls"),
    ]

    total = aggregate(await stream(ScriptedChatModel(turns=[turn])))

    assert [(call["id"], call["args"]) for call in total.tool_calls] == [
        ("call_1", {"query": "a"}),
        ("call_2", {"query": "b"}),
    ]


async def test_a_provider_error_raises_with_the_event_and_ends_the_turn() -> None:
    error = ProviderError(kind="rate_limit", retryable=True, message="slow down")
    model = ScriptedChatModel(turns=[[TextDelta(text="partial"), error, TextDelta(text="never")]])
    seen: list[AIMessageChunk] = []

    async def consume() -> None:
        async for chunk in model.astream([HumanMessage("hi")]):
            seen.append(chunk)

    with pytest.raises(ScriptedProviderError) as raised:
        await consume()

    assert raised.value.error == error
    assert str(raised.value) == "slow down"
    assert [chunk.content for chunk in seen if chunk.content] == ["partial"]


async def test_each_call_plays_the_next_turn_and_records_its_messages() -> None:
    second: list[ModelEvent] = [TextDelta(text="two"), USAGE, STOP]
    model = ScriptedChatModel(turns=[hello(), second])

    one = await model.ainvoke([HumanMessage("a")])
    two = await model.ainvoke([HumanMessage("b")])

    assert (one.content, two.content) == ("Hello world", "two")
    assert model.calls == [[HumanMessage("a")], [HumanMessage("b")]]
    with pytest.raises(ScriptExhausted):
        await model.ainvoke([HumanMessage("c")])


async def test_bind_tools_records_openai_tool_dicts_and_still_streams() -> None:
    model = ScriptedChatModel(turns=[hello()])

    bound = model.bind_tools([SEARCH_TOOL])
    answer = await bound.ainvoke([HumanMessage("hi")])

    assert model.bound_tools == [{"type": "function", "function": SEARCH_TOOL}]
    assert answer.content == "Hello world"


async def test_the_delay_goes_through_the_injected_sleep() -> None:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    model = ScriptedChatModel(turns=[hello()], delay_s=0.25, sleep=fake_sleep)

    await stream(model)

    assert slept == [0.25] * len(hello())


async def test_ainvoke_equals_the_streamed_aggregate() -> None:
    call = ToolCall(id="call_1", name="kb.search", arguments_json='{"query": "renewal"}')
    turn: list[ModelEvent] = [
        TextDelta(text="Let me "),
        TextDelta(text="check."),
        ToolCallReady(call=call),
        Usage(input_tokens=14, output_tokens=9),
        Finished(reason="tool_calls"),
    ]

    streamed = aggregate(await stream(ScriptedChatModel(turns=[turn])))
    invoked = await ScriptedChatModel(turns=[turn]).ainvoke([HumanMessage("hi")])

    assert isinstance(invoked, AIMessage)
    assert invoked.content == streamed.content == "Let me check."
    assert invoked.tool_calls == streamed.tool_calls
    assert invoked.usage_metadata == streamed.usage_metadata
    assert invoked.response_metadata["finish_reason"] == "tool_calls"
