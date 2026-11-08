"""Locked tests for P1-01: build_chat_model gives each provider a LangChain chat model that never
retries and never shows its key, and classify_error maps every vendor failure to the P0
ProviderError kinds and retryable flags (recorded OmniRoute streams on httpx.MockTransport)."""

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, HumanMessage
from langchain_openai import ChatOpenAI

from threadhaven_contracts.model_io import ProviderError
from threadhaven_providers.chat_models import ChatModelSpec, build_chat_model
from threadhaven_providers.errors import classify_error

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "openai_compat"
KEY = "sk-threadhaven-test-key"
MESSAGE_LIMIT = 500
Handler = Callable[[httpx.Request], httpx.Response]


def openai_spec(base_url: str | None = "http://fake.test/v1") -> ChatModelSpec:
    return ChatModelSpec(provider="openai_compat", model="m", api_key=KEY, base_url=base_url)


def model_for(handler: Handler) -> BaseChatModel:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return build_chat_model(openai_spec(), http_async_client=client)


def sse(name: str) -> Handler:
    def handler(_: httpx.Request) -> httpx.Response:
        body = (FIXTURES / name).read_bytes()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    return handler


async def streamed(model: BaseChatModel) -> AIMessageChunk:
    total: AIMessageChunk | None = None
    async for chunk in model.astream([HumanMessage("hi")]):
        total = chunk if total is None else total + chunk
    assert total is not None
    return total


async def failure_of(model: BaseChatModel) -> ProviderError:
    with pytest.raises(Exception) as raised:  # noqa: PT011 - the vendor type is what we classify
        await streamed(model)
    error = classify_error(raised.value)
    assert error is not None, f"unclassified {type(raised.value).__name__}"
    return error


def test_openai_compat_builds_a_chat_openai_that_never_retries() -> None:
    model = build_chat_model(openai_spec())

    assert isinstance(model, ChatOpenAI)
    assert model.max_retries == 0
    assert model.stream_usage is True
    assert model.model_name == "m"
    assert KEY not in repr(model)
    assert KEY not in repr(openai_spec())


def test_openai_compat_without_base_url_is_refused() -> None:
    with pytest.raises(ValueError, match="openai_compat needs base_url"):
        build_chat_model(openai_spec(base_url=None))


def test_anthropic_builds_a_chat_anthropic_that_never_retries() -> None:
    spec = ChatModelSpec(provider="anthropic", model="claude-test", api_key=KEY)

    model = build_chat_model(spec)

    assert isinstance(model, ChatAnthropic)
    assert model.max_retries == 0
    assert KEY not in repr(model)


async def test_text_and_usage_add_up_from_a_recorded_stream() -> None:
    total = await streamed(model_for(sse("text.sse")))

    assert total.content == "Hello world"
    assert total.usage_metadata is not None
    assert total.usage_metadata["input_tokens"] == 19
    assert total.usage_metadata["output_tokens"] == 139


async def test_tool_call_fragments_become_parsed_tool_calls() -> None:
    total = await streamed(model_for(sse("tool.sse")))

    assert [(call["name"], call["args"]) for call in total.tool_calls] == [
        ("kb.search", {"query": "renewal"})
    ]
    assert total.invalid_tool_calls == []


STATUS_ROWS = [
    (429, "rate_limit", True),
    (401, "auth", False),
    (403, "auth", False),
    (400, "invalid_request", False),
    (404, "invalid_request", False),
    (422, "invalid_request", False),
    (500, "server", True),
    (502, "server", True),
    (503, "server", True),
]


@pytest.mark.parametrize(("status", "kind", "retryable"), STATUS_ROWS)
async def test_status_errors_classify_like_p0_with_one_request(
    status: int, kind: str, retryable: bool
) -> None:
    requests: list[httpx.Request] = []

    def handler(received: httpx.Request) -> httpx.Response:
        requests.append(received)
        return httpx.Response(status, json={"error": {"message": "nope", "type": "x"}})

    error = await failure_of(model_for(handler))

    assert (error.kind, error.retryable) == (kind, retryable)
    assert KEY not in error.message
    assert len(requests) == 1


TRANSPORT_ROWS: list[tuple[Exception, str]] = [
    (httpx.ReadTimeout("slow"), "timeout"),
    (httpx.ConnectTimeout("slow"), "timeout"),
    (httpx.ConnectError("refused"), "connection"),
]


@pytest.mark.parametrize(("failure", "kind"), TRANSPORT_ROWS)
async def test_transport_errors_classify_as_retryable(failure: Exception, kind: str) -> None:
    requests: list[httpx.Request] = []

    def handler(received: httpx.Request) -> httpx.Response:
        requests.append(received)
        raise failure

    error = await failure_of(model_for(handler))

    assert (error.kind, error.retryable) == (kind, True)
    assert KEY not in error.message
    assert len(requests) == 1


async def test_a_long_error_message_is_cut_to_500_characters() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "x" * 5000, "type": "x"}})

    error = await failure_of(model_for(handler))

    assert 0 < len(error.message) <= MESSAGE_LIMIT


def test_an_unknown_exception_is_not_a_provider_error() -> None:
    assert classify_error(ValueError("bug in our code")) is None
