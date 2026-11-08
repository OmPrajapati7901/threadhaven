"""Explicit model settings and credential-safe representations."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import FrozenInstanceError
from typing import cast

import httpx
import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.runnables import Runnable, RunnableGenerator
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_providers.chat_models import ChatModelSpec, ProviderName, build_chat_model
from threadhaven_providers.scripted_chat import ScriptedChatModel
from threadhaven_providers.testing import chat_contract
from threadhaven_providers.testing.chat_contract import Scenario, assert_chat_model_contract

KEY = "synthetic-provider-key"


def test_spec_is_frozen_and_does_not_display_the_key() -> None:
    spec = ChatModelSpec(provider="anthropic", model="pinned", api_key=KEY)

    assert KEY not in repr(spec)
    assert spec.timeout_s == 60.0
    with pytest.raises(FrozenInstanceError):
        spec.__setattr__("model", "changed")


async def test_openai_settings_and_injected_client() -> None:
    spec = ChatModelSpec(
        provider="openai_compat",
        model="pinned",
        api_key=KEY,
        base_url="https://fake.test/v1",
        timeout_s=12.5,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200))
    ) as client:
        model = build_chat_model(spec, http_async_client=client)

        assert isinstance(model, ChatOpenAI)
        assert model.http_async_client is client
        assert model.openai_api_base == spec.base_url
        assert model.request_timeout == 12.5
        assert isinstance(model.openai_api_key, SecretStr)
        assert model.openai_api_key.get_secret_value() == KEY
        assert KEY not in repr(model)


def test_anthropic_settings_are_explicit() -> None:
    spec = ChatModelSpec(
        provider="anthropic",
        model="pinned",
        api_key=KEY,
        base_url="https://fake.test",
        timeout_s=17.0,
    )

    model = build_chat_model(spec)

    assert isinstance(model, ChatAnthropic)
    assert model.model == "pinned"
    assert model.anthropic_api_url == spec.base_url
    assert model.default_request_timeout == 17.0
    assert model.stream_usage is True
    assert model.max_retries == 0
    assert model.anthropic_api_key.get_secret_value() == KEY
    assert KEY not in repr(model)


def test_an_unrecognized_provider_fails_closed() -> None:
    spec = ChatModelSpec(provider=cast("ProviderName", "unknown"), model="pinned", api_key=KEY)

    with pytest.raises(AssertionError, match="unknown"):
        build_chat_model(spec)


def tool_turn(name: str = "kb.search", arguments: str = '{"query": "renewal"}') -> list[ModelEvent]:
    return [
        ToolCallReady(call=ToolCall(id="call_1", name=name, arguments_json=arguments)),
        Usage(input_tokens=1, output_tokens=1),
        Finished(reason="tool_calls"),
    ]


def contract_model(scenario: Scenario) -> BaseChatModel:
    match scenario:
        case "text":
            turn: list[ModelEvent] = [
                TextDelta(text="Hello"),
                TextDelta(text=" world"),
                Usage(input_tokens=1, output_tokens=1),
                Finished(reason="stop"),
            ]
        case "tool":
            turn = tool_turn()
        case "rate_limit":
            turn = [ProviderError(kind="rate_limit", retryable=True, message="429")]
        case "slow":
            turn = [TextDelta(text="first"), TextDelta(text="never")]
    slept = False

    async def sleep(_: float) -> None:
        nonlocal slept
        if scenario == "slow" and slept:
            await asyncio.Event().wait()
        slept = True

    return ScriptedChatModel(turns=[turn], sleep=sleep)


@pytest.mark.parametrize(
    ("scenario", "turn", "rule"),
    [
        ("text", [], 1),
        ("text", [TextDelta(text="Hello world"), Usage(input_tokens=1, output_tokens=1)], 1),
        ("text", [TextDelta(text="Hello"), TextDelta(text=" world")], 1),
        (
            "text",
            [TextDelta(text="Hi"), TextDelta(text="!"), Usage(input_tokens=1, output_tokens=1)],
            1,
        ),
        ("tool", [Usage(input_tokens=1, output_tokens=1), Finished(reason="stop")], 2),
        ("tool", tool_turn(name="wrong"), 2),
        ("tool", tool_turn(arguments='{"query": "wrong"}'), 2),
        ("tool", tool_turn(arguments='{"query": "renewal"'), 2),
        ("tool", tool_turn(arguments='{"que'), 2),
        ("tool", [event for event in tool_turn() if not isinstance(event, Usage)], 1),
        ("tool", [*tool_turn(), Usage(input_tokens=1, output_tokens=1)], 1),
        ("rate_limit", [Finished(reason="stop")], 3),
        ("rate_limit", [ProviderError(kind="rate_limit", retryable=False, message="429")], 3),
        ("rate_limit", [ProviderError(kind="auth", retryable=False, message="401")], 3),
        ("rate_limit", [], 3),
    ],
)
async def test_contract_rejects_bad_scenarios(
    scenario: Scenario, turn: list[ModelEvent], rule: int
) -> None:
    def factory(requested: Scenario) -> BaseChatModel:
        return (
            ScriptedChatModel(turns=[turn]) if requested == scenario else contract_model(requested)
        )

    with pytest.raises(AssertionError, match=rf"^rule {rule}:"):
        await assert_chat_model_contract(factory)


class BrokenContractModel(ScriptedChatModel):
    """Deliberately broken bound streams for the suite's defensive error paths."""

    failure: str
    cleanup_release: asyncio.Event | None = None
    cleanup_done: asyncio.Event | None = None

    def bind_tools(
        self, tools: object, *, tool_choice: str | None = None, **kwargs: object
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return RunnableGenerator(self.broken_stream)

    async def broken_stream(self, _: AsyncIterator[LanguageModelInput]) -> AsyncIterator[AIMessage]:
        if self.failure == "empty":
            return
        if self.failure == "timeout":
            await asyncio.Event().wait()
        if self.failure == "exception":
            raise ValueError("broken provider")
        if self.failure == "non_chunk":
            yield AIMessage(content="wrong message type")
            return
        if self.failure == "metadata":
            yield AIMessageChunk(content="Hello", response_metadata={"finish_reason": 1})
            yield AIMessageChunk(
                content=" world",
                response_metadata={"finish_reason": "stop"},
                usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            )
            return
        yield AIMessageChunk(content="first")
        if self.failure == "resist":
            assert self.cleanup_release is not None
            assert self.cleanup_done is not None
            while not self.cleanup_release.is_set():
                try:
                    await self.cleanup_release.wait()
                except asyncio.CancelledError:
                    continue  # Deliberately broken provider cleanup.
            self.cleanup_done.set()
            return
        if self.failure == "early":
            return
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if self.failure == "cancel_failure":
                raise ValueError("cleanup failed") from None
            if self.failure != "suppress":
                raise


@pytest.mark.parametrize(
    ("scenario", "failure", "rule"),
    [
        ("text", "empty", 1),
        ("text", "non_chunk", 1),
        ("text", "exception", 1),
        ("text", "timeout", 1),
        ("text", "metadata", 1),
        ("tool", "metadata", 2),
        ("tool", "empty", 2),
        ("rate_limit", "empty", 3),
        ("slow", "empty", 4),
        ("slow", "timeout", 4),
        ("slow", "exception", 4),
        ("slow", "suppress", 4),
        ("slow", "cancel_failure", 4),
    ],
)
async def test_contract_rejects_broken_streams(
    monkeypatch: pytest.MonkeyPatch, scenario: Scenario, failure: str, rule: int
) -> None:
    monkeypatch.setattr(chat_contract, "SCENARIO_TIMEOUT_S", 0.01)

    def factory(requested: Scenario) -> BaseChatModel:
        if requested == scenario:
            return BrokenContractModel(turns=[], failure=failure)
        return contract_model(requested)

    with pytest.raises(AssertionError, match=rf"^rule {rule}:"):
        await assert_chat_model_contract(factory)


async def test_contract_accepts_complete_scenarios() -> None:
    await assert_chat_model_contract(contract_model)


async def test_contract_accepts_prompt_cancel_at_the_natural_stream_end() -> None:
    def factory(scenario: Scenario) -> BaseChatModel:
        if scenario == "slow":
            return BrokenContractModel(turns=[], failure="early")
        return contract_model(scenario)

    await assert_chat_model_contract(factory)


@pytest.mark.parametrize("early_failure", [False, True])
async def test_contract_cannot_hang_on_cancellation_resistant_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    early_failure: bool,
) -> None:
    monkeypatch.setattr(chat_contract, "CANCEL_DEADLINE_S", 0.01)
    released, finished = asyncio.Event(), asyncio.Event()
    broken = BrokenContractModel(
        turns=[], failure="resist", cleanup_release=released, cleanup_done=finished
    )
    slow_started = False

    def factory(scenario: Scenario) -> BaseChatModel:
        nonlocal slow_started
        if early_failure and scenario == "text":
            return ScriptedChatModel(turns=[[]])
        slow_started = slow_started or scenario == "slow"
        return broken if scenario == "slow" else contract_model(scenario)

    async with asyncio.timeout(0.2):
        try:
            with pytest.raises(AssertionError, match=rf"^rule {1 if early_failure else 4}:"):
                await assert_chat_model_contract(factory)
        finally:
            released.set()
            if slow_started:
                await finished.wait()
