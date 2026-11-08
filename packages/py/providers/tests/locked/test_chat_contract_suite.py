"""Locked tests for P1-01: the shared chat-model contract suite accepts the scripted model and
ChatOpenAI on recorded streams, and rejects models that break a rule, naming the rule."""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_providers.chat_models import ChatModelSpec, build_chat_model
from threadhaven_providers.scripted_chat import ScriptedChatModel
from threadhaven_providers.testing.chat_contract import Scenario, assert_chat_model_contract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "openai_compat"
SLOW_INTERVAL_S = 0.2
SLOW_CHUNKS = 25  # one chunk per 200 ms for 5 s
CLEANUP_S = 3.0  # longer than the suite's 1 s cancel deadline


def tool_turn(arguments_json: str) -> list[ModelEvent]:
    call = ToolCall(id="call_1", name="kb.search", arguments_json=arguments_json)
    return [
        ToolCallReady(call=call),
        Usage(input_tokens=5, output_tokens=7),
        Finished(reason="tool_calls"),
    ]


def scripted_turn(scenario: Scenario) -> list[ModelEvent]:
    match scenario:
        case "text":
            return [
                TextDelta(text="Hello"),
                TextDelta(text=" world"),
                Usage(input_tokens=5, output_tokens=2),
                Finished(reason="stop"),
            ]
        case "tool":
            return tool_turn('{"query": "renewal"}')
        case "rate_limit":
            return [ProviderError(kind="rate_limit", retryable=True, message="429")]
        case "slow":
            ticks: list[ModelEvent] = [TextDelta(text=f"tick {i} ") for i in range(SLOW_CHUNKS)]
            return [
                *ticks,
                Usage(input_tokens=5, output_tokens=SLOW_CHUNKS),
                Finished(reason="stop"),
            ]


def scripted(scenario: Scenario) -> BaseChatModel:
    delay_s = SLOW_INTERVAL_S if scenario == "slow" else 0.0
    return ScriptedChatModel(turns=[scripted_turn(scenario)], delay_s=delay_s)


class SlowStream(httpx.AsyncByteStream):
    """One content chunk per 200 ms, as an OpenAI-compatible server would send it."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for index in range(SLOW_CHUNKS):
            chunk = {
                "id": "c1",
                "object": "chat.completion.chunk",
                "model": "slow-model",
                "choices": [{"index": 0, "delta": {"content": f"tick {index} "}}],
            }
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            await asyncio.sleep(SLOW_INTERVAL_S)
        yield b"data: [DONE]\n\n"


def openai_response(scenario: Scenario) -> httpx.Response:
    match scenario:
        case "text" | "tool":
            body = (FIXTURES / f"{scenario}.sse").read_bytes()
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
        case "rate_limit":
            body = (FIXTURES / "rate_limit.sse").read_bytes()
            return httpx.Response(429, headers={"content-type": "application/json"}, content=body)
        case "slow":
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=SlowStream()
            )


def chat_openai(scenario: Scenario) -> BaseChatModel:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: openai_response(scenario)))
    spec = ChatModelSpec(
        provider="openai_compat", model="m", api_key="local", base_url="http://fake.test/v1"
    )
    return build_chat_model(spec, http_async_client=client)


class SlowCleanup(BaseChatModel):
    """Streams like "slow", but its cleanup blocks for 3 s after the consumer is cancelled."""

    @property
    def _llm_type(self) -> str:
        return "slow-cleanup"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        raise NotImplementedError

    def bind_tools(
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: object
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return self.bind(tools=[convert_to_openai_tool(tool) for tool in tools])

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> AsyncIterator[ChatGenerationChunk]:
        try:
            for index in range(SLOW_CHUNKS):
                yield ChatGenerationChunk(message=AIMessageChunk(content=f"tick {index} "))
                await asyncio.sleep(SLOW_INTERVAL_S)
        finally:
            await asyncio.shield(asyncio.sleep(CLEANUP_S))


def two_usage_chunks(scenario: Scenario) -> BaseChatModel:
    turn = scripted_turn(scenario)
    if scenario == "text":
        turn = [*turn[:-1], Usage(input_tokens=1, output_tokens=1), turn[-1]]
    return ScriptedChatModel(turns=[turn])


def invalid_tool_json(scenario: Scenario) -> BaseChatModel:
    if scenario == "tool":
        return ScriptedChatModel(turns=[tool_turn('{"que')])
    return scripted(scenario)


def slow_cleanup(scenario: Scenario) -> BaseChatModel:
    return SlowCleanup() if scenario == "slow" else scripted(scenario)


async def test_the_scripted_model_passes() -> None:
    await assert_chat_model_contract(scripted)


async def test_chat_openai_passes_on_recorded_streams() -> None:
    await assert_chat_model_contract(chat_openai)


async def test_two_usage_chunks_fail_rule_1() -> None:
    with pytest.raises(AssertionError, match=r"^rule 1\b.*usage"):
        await assert_chat_model_contract(two_usage_chunks)


async def test_invalid_tool_json_fails_rule_2() -> None:
    with pytest.raises(AssertionError, match=r"^rule 2\b"):
        await assert_chat_model_contract(invalid_tool_json)


async def test_a_stream_that_blocks_after_cancel_fails_rule_4() -> None:
    with pytest.raises(AssertionError, match=r"^rule 4\b.*cancel"):
        await assert_chat_model_contract(slow_cleanup)
