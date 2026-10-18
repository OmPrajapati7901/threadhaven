"""Locked tests for P0-11: the OpenAI-compatible adapter passes the shared contract suite on
recorded fixtures, maps every SDK error to a typed ProviderError, reports the served model and
never retries (one transport call per stream)."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

from threadhaven_contracts.model_io import (
    ChatMessage,
    Finished,
    ModelEvent,
    ModelRequest,
    ProviderError,
    Usage,
)
from threadhaven_core.interfaces import ModelAdapter
from threadhaven_providers.openai_compat import OpenAICompatAdapter
from threadhaven_providers.testing import Scenario, assert_adapter_contract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "openai_compat"
SLOW_INTERVAL_S = 0.2
SLOW_CHUNKS = 25
Handler = Callable[[httpx.Request], httpx.Response]


def request() -> ModelRequest:
    return ModelRequest(model="m", messages=[ChatMessage(role="user", content="hi")])


def adapter_for(handler: Handler) -> OpenAICompatAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatAdapter(
        base_url="http://fake.test/v1", model="m", api_key="local", http_client=client
    )


def sse_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


class SlowStream(httpx.AsyncByteStream):
    """One content chunk per 200 ms, never finishing within a second of a cancel."""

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


def contract_adapter(scenario: Scenario) -> ModelAdapter:
    def handler(_: httpx.Request) -> httpx.Response:
        match scenario:
            case "text" | "tool":
                return sse_response((FIXTURES / f"{scenario}.sse").read_bytes())
            case "rate_limit":
                body = (FIXTURES / "rate_limit.sse").read_bytes()
                return httpx.Response(
                    429, headers={"content-type": "application/json"}, content=body
                )
            case "slow":
                return httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, stream=SlowStream()
                )

    return adapter_for(handler)


async def test_adapter_passes_the_contract_suite_on_recorded_fixtures() -> None:
    await assert_adapter_contract(contract_adapter)


async def test_served_model_is_filled_from_the_stream() -> None:
    adapter = contract_adapter("text")

    events = [event async for event in adapter.stream(request())]

    usage = next(event for event in events if isinstance(event, Usage))
    assert usage.served_model
    assert (
        usage.served_model
        == json.loads(
            next(
                line.removeprefix("data: ")
                for line in (FIXTURES / "text.sse").read_text().splitlines()
                if line.startswith("data: {")
            )
        )["model"]
    )


ERROR_ROWS = [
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


@pytest.mark.parametrize(("status", "kind", "retryable"), ERROR_ROWS)
async def test_status_errors_map_to_a_typed_provider_error(
    status: int, kind: str, retryable: bool
) -> None:
    calls: list[httpx.Request] = []

    def handler(received: httpx.Request) -> httpx.Response:
        calls.append(received)
        return httpx.Response(status, json={"error": {"message": "nope", "type": "x"}})

    events = [event async for event in adapter_for(handler).stream(request())]

    assert len(events) == 1
    error = events[0]
    assert isinstance(error, ProviderError)
    assert (error.kind, error.retryable) == (kind, retryable)
    assert len(calls) == 1


TRANSPORT_ROWS: list[tuple[Exception, str]] = [
    (httpx.ReadTimeout("slow"), "timeout"),
    (httpx.ConnectTimeout("slow"), "timeout"),
    (httpx.ConnectError("refused"), "connection"),
]


@pytest.mark.parametrize(("failure", "kind"), TRANSPORT_ROWS)
async def test_transport_errors_map_to_retryable_provider_errors(
    failure: Exception, kind: str
) -> None:
    calls: list[httpx.Request] = []

    def handler(received: httpx.Request) -> httpx.Response:
        calls.append(received)
        raise failure

    events: list[ModelEvent] = [event async for event in adapter_for(handler).stream(request())]

    assert len(events) == 1
    error = events[0]
    assert isinstance(error, ProviderError)
    assert (error.kind, error.retryable) == (kind, True)
    assert len(calls) == 1


async def test_a_successful_stream_makes_exactly_one_transport_call() -> None:
    calls: list[httpx.Request] = []

    def handler(received: httpx.Request) -> httpx.Response:
        calls.append(received)
        return sse_response((FIXTURES / "text.sse").read_bytes())

    events = [event async for event in adapter_for(handler).stream(request())]

    assert isinstance(events[-1], Finished)
    assert len(calls) == 1
