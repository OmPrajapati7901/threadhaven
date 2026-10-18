"""Branch tests for the OpenAI-compatible adapter: tool-call assembly, request mapping, finish
reasons, usage defaults and stream failures."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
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
    ToolSchema,
    Usage,
)
from threadhaven_providers.openai_compat import OpenAICompatAdapter

Handler = Callable[[httpx.Request], httpx.Response]


def chunk(
    delta: dict[str, Any] | None = None,
    finish: str | None = None,
    *,
    usage: dict[str, Any] | None = None,
    model: str = "served-1",
) -> dict[str, Any]:
    choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]
    body: dict[str, Any] = {"id": "c", "object": "chat.completion.chunk", "model": model}
    body["choices"] = choices
    if usage is not None:
        body["usage"] = usage
    return body


def sse(chunks: list[dict[str, Any]], *, done: bool = True) -> httpx.Response:
    text = "".join(f"data: {json.dumps(item)}\n\n" for item in chunks)
    text += "data: [DONE]\n\n" if done else ""
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=text.encode())


def fragment(index: int, *, id: str = "", name: str = "", arguments: str = "") -> dict[str, Any]:
    function: dict[str, str] = {}
    if name:
        function["name"] = name
    if arguments:
        function["arguments"] = arguments
    entry: dict[str, Any] = {"index": index, "function": function}
    if id:
        entry["id"] = id
    return {"tool_calls": [entry]}


async def run(
    handler: Handler, request: ModelRequest | None = None, *, cancel: asyncio.Event | None = None
) -> list[ModelEvent]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenAICompatAdapter(
        base_url="http://fake.test/v1", model="m", api_key="local", http_client=client
    )
    asked = request or ModelRequest(model="m", messages=[ChatMessage(role="user", content="hi")])
    return [event async for event in adapter.stream(asked, cancel=cancel)]


async def test_two_tool_calls_in_one_turn_are_both_emitted_in_index_order() -> None:
    chunks = [
        chunk(fragment(1, id="b", name="kb.read", arguments='{"id":')),
        chunk(fragment(0, id="a", name="kb.search", arguments='{"query":')),
        chunk(fragment(1, arguments=' "x"}')),
        chunk(fragment(0, arguments=' "renewal"}')),
        chunk({}, "tool_calls"),
        chunk(usage={"prompt_tokens": 4, "completion_tokens": 9}),
    ]

    events = await run(lambda _: sse(chunks))

    calls = [event.call for event in events if isinstance(event, ToolCallReady)]
    assert calls == [
        ToolCall(id="a", name="kb.search", arguments_json='{"query": "renewal"}'),
        ToolCall(id="b", name="kb.read", arguments_json='{"id": "x"}'),
    ]
    assert events[-1] == Finished(reason="tool_calls")


async def test_missing_call_id_and_arguments_get_defaults() -> None:
    chunks = [chunk(fragment(0, name="kb.list")), chunk({}, "tool_calls")]

    events = await run(lambda _: sse(chunks))

    assert ToolCallReady(call=ToolCall(id="call_0", name="kb.list", arguments_json="{}")) in events


async def test_usage_defaults_to_zero_when_the_server_sends_none() -> None:
    chunks = [chunk({"content": "hi"}), chunk({}, "stop")]

    events = await run(lambda _: sse(chunks))

    assert events == [
        TextDelta(text="hi"),
        Usage(input_tokens=0, output_tokens=0, served_model="served-1"),
        Finished(reason="stop"),
    ]


async def test_usage_reports_cached_tokens_and_served_model() -> None:
    usage = {
        "prompt_tokens": 10,
        "completion_tokens": 3,
        "prompt_tokens_details": {"cached_tokens": 6},
    }
    chunks = [chunk({"content": "x"}, "stop"), chunk(usage=usage, model="routed-7")]

    events = await run(lambda _: sse(chunks))

    assert events[-2] == Usage(
        input_tokens=10, output_tokens=3, cached_input_tokens=6, served_model="routed-7"
    )


async def test_length_finish_reason_is_mapped() -> None:
    events = await run(lambda _: sse([chunk({"content": "x"}, "length")]))

    assert events[-1] == Finished(reason="length")


async def test_stream_ending_without_a_finish_reason_is_a_retryable_connection_error() -> None:
    events = await run(lambda _: sse([chunk({"content": "x"})], done=False))

    assert events[-1] == ProviderError(
        kind="connection", retryable=True, message="stream ended before a finish reason"
    )
    assert not any(isinstance(event, Finished) for event in events)


async def test_error_event_inside_the_stream_becomes_a_provider_error() -> None:
    body = {"error": {"message": "overloaded", "type": "server_error", "code": "x"}}

    events = await run(lambda _: sse([chunk({"content": "x"}), body]))

    assert isinstance(events[-1], ProviderError)
    assert events[-1].retryable
    assert len(events) == 2


async def test_unlisted_client_status_is_a_non_retryable_invalid_request() -> None:
    events = await run(lambda _: httpx.Response(409, json={"error": {"message": "conflict"}}))

    assert len(events) == 1
    assert isinstance(events[0], ProviderError)
    assert (events[0].kind, events[0].retryable) == ("invalid_request", False)
    assert "conflict" in events[0].message


async def test_cancel_already_set_yields_zero_usage_then_cancelled() -> None:
    cancel = asyncio.Event()
    cancel.set()

    events = await run(lambda _: sse([chunk({"content": "x"}, "stop")]), cancel=cancel)

    assert events == [Usage(input_tokens=0, output_tokens=0), Finished(reason="cancelled")]


async def test_request_maps_messages_tools_and_limits() -> None:
    seen: list[dict[str, Any]] = []

    def handler(received: httpx.Request) -> httpx.Response:
        seen.append(json.loads(received.content))
        return sse([chunk({"content": "x"}, "stop")])

    call = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "a"}')
    request = ModelRequest(
        model="pinned",
        messages=[
            ChatMessage(role="system", content="be brief"),
            ChatMessage(role="assistant", tool_calls=[call]),
            ChatMessage(role="tool", content="found", tool_call_id="c1"),
        ],
        tools=[ToolSchema(name="kb.search", description="d", parameters={"type": "object"})],
        max_output_tokens=77,
        temperature=0.3,
    )

    await run(handler, request)

    body = seen[0]
    assert body["model"] == "pinned"
    assert body["max_tokens"] == 77
    assert body["temperature"] == 0.3
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["tools"] == [
        {
            "type": "function",
            "function": {"name": "kb.search", "description": "d", "parameters": {"type": "object"}},
        }
    ]
    assert body["messages"][1]["tool_calls"] == [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "kb.search", "arguments": call.arguments_json},
        }
    ]
    assert body["messages"][2] == {"role": "tool", "tool_call_id": "c1", "content": "found"}


async def test_tools_are_omitted_when_the_request_has_none() -> None:
    seen: list[dict[str, Any]] = []

    def handler(received: httpx.Request) -> httpx.Response:
        seen.append(json.loads(received.content))
        return sse([chunk({"content": "x"}, "stop")])

    await run(handler)

    assert "tools" not in seen[0]


@pytest.mark.parametrize("status", [429, 500])
async def test_retryable_statuses_are_never_retried(status: int) -> None:
    calls: list[httpx.Request] = []

    def handler(received: httpx.Request) -> httpx.Response:
        calls.append(received)
        return httpx.Response(status, json={"error": {"message": "x"}})

    await run(handler)

    assert len(calls) == 1
