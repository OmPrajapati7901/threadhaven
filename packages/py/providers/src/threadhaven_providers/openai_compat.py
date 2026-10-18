"""OpenAI-compatible adapter: one SDK client for OmniRoute and Ollama, never retries."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Literal, cast

import httpx
import openai
from openai import AsyncStream
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import ChoiceDeltaToolCall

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

FinishReason = Literal["stop", "tool_calls", "length", "cancelled"]
ErrorKind = Literal["rate_limit", "server", "timeout", "connection", "auth", "invalid_request"]
SERVER_ERROR_STATUS = 500
REQUEST_TIMEOUT = httpx.Timeout(60, connect=5)


class OpenAICompatAdapter:
    """Streams one chat completion per ``stream()`` call; the runtime owns retries and fallback."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._model = model
        self._client = openai.AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            max_retries=0,
            timeout=REQUEST_TIMEOUT,
            http_client=http_client,
        )

    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        turn = _Turn()
        try:
            sdk_stream = cast(
                AsyncStream[ChatCompletionChunk],
                await self._client.chat.completions.create(**_params(request)),
            )
            async with aclosing(_consume(sdk_stream, turn, cancel)) as events:
                async for event in events:
                    yield event
        except (openai.OpenAIError, httpx.HTTPError) as exc:
            yield _provider_error(exc)
            return
        if turn.finish is None and not turn.cancelled:
            yield ProviderError(
                kind="connection", retryable=True, message="stream ended before a finish reason"
            )
            return
        yield turn.usage()
        yield Finished(reason="cancelled" if turn.cancelled else turn.finish_reason())


@dataclass
class _PartialCall:
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class _Turn:
    """What one stream has produced so far: tool-call fragments, finish reason, usage, model."""

    calls: dict[int, _PartialCall] = field(default_factory=dict[int, _PartialCall])
    finish: str | None = None
    emitted_calls: bool = False
    cancelled: bool = False
    served_model: str | None = None
    token_usage: Any = None

    def absorb(self, chunk: ChatCompletionChunk) -> list[ModelEvent]:
        self.served_model = chunk.model or self.served_model
        self.token_usage = chunk.usage or self.token_usage
        if not chunk.choices:
            return []
        choice = chunk.choices[0]
        events: list[ModelEvent] = []
        if choice.delta.content:
            events.append(TextDelta(text=choice.delta.content))
        for fragment in choice.delta.tool_calls or []:
            self._merge(fragment)
        if choice.finish_reason:
            self.finish = choice.finish_reason
            events.extend(self._ready_calls())
        return events

    def _merge(self, fragment: ChoiceDeltaToolCall) -> None:
        call = self.calls.setdefault(fragment.index, _PartialCall())
        call.id = fragment.id or call.id
        if fragment.function is not None:
            call.name = fragment.function.name or call.name
            call.arguments += fragment.function.arguments or ""

    def _ready_calls(self) -> list[ModelEvent]:
        ready: list[ModelEvent] = [
            ToolCallReady(
                call=ToolCall(
                    id=partial.id or f"call_{index}",
                    name=partial.name,
                    arguments_json=partial.arguments or "{}",
                )
            )
            for index, partial in sorted(self.calls.items())
        ]
        self.calls = {}
        self.emitted_calls = self.emitted_calls or bool(ready)
        return ready

    def finish_reason(self) -> FinishReason:
        if self.emitted_calls or self.finish == "tool_calls":
            return "tool_calls"
        return "length" if self.finish == "length" else "stop"

    def usage(self) -> Usage:
        reported = self.token_usage
        if reported is None:
            return Usage(input_tokens=0, output_tokens=0, served_model=self.served_model)
        details = reported.prompt_tokens_details
        return Usage(
            input_tokens=reported.prompt_tokens,
            output_tokens=reported.completion_tokens,
            cached_input_tokens=(details.cached_tokens or 0) if details else 0,
            served_model=self.served_model,
        )


async def _consume(
    sdk_stream: AsyncStream[ChatCompletionChunk], turn: _Turn, cancel: asyncio.Event | None
) -> AsyncGenerator[ModelEvent]:
    """Yield text and tool-call events until the stream ends or ``cancel`` is set."""
    iterator = sdk_stream.__aiter__()
    waiter = asyncio.ensure_future(cancel.wait()) if cancel is not None else None
    try:
        while (chunk := await _next_chunk(iterator, cancel, waiter)) is not None:
            for event in turn.absorb(chunk):
                yield event
        turn.cancelled = turn.finish is None and cancel is not None and cancel.is_set()
    finally:
        if waiter is not None:
            waiter.cancel()
        await sdk_stream.close()


async def _next_chunk(
    iterator: AsyncIterator[ChatCompletionChunk],
    cancel: asyncio.Event | None,
    waiter: asyncio.Future[Literal[True]] | None,
) -> ChatCompletionChunk | None:
    """The next chunk, or None when the stream is exhausted or cancel is set (cancel wins)."""
    if cancel is None or waiter is None:
        return await anext(iterator, None)
    if cancel.is_set():
        return None
    pending = asyncio.ensure_future(anext(iterator, None))
    await asyncio.wait({pending, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if pending.done() and not cancel.is_set():
        return pending.result()
    pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)
    return None


def _params(request: ModelRequest) -> dict[str, Any]:
    params: dict[str, Any] = {
        "model": request.model,
        "messages": [_message(message) for message in request.messages],
        "max_tokens": request.max_output_tokens,
        "temperature": request.temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if request.tools:
        params["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in request.tools
        ]
    return params


def _message(message: ChatMessage) -> dict[str, Any]:
    if message.role == "tool":
        return {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
    mapped: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        mapped["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments_json},
            }
            for call in message.tool_calls
        ]
    return mapped


def _provider_error(exc: Exception) -> ProviderError:
    kind, retryable = _classify(exc)
    return ProviderError(kind=kind, retryable=retryable, message=_describe(exc))


def _classify(exc: Exception) -> tuple[ErrorKind, bool]:
    match exc:
        case openai.RateLimitError():
            return "rate_limit", True
        case openai.APITimeoutError() | httpx.TimeoutException():
            return "timeout", True
        case openai.APIConnectionError() | httpx.HTTPError():
            return "connection", True
        case openai.AuthenticationError() | openai.PermissionDeniedError():
            return "auth", False
        case openai.APIStatusError() if exc.status_code >= SERVER_ERROR_STATUS:
            return "server", True
        case openai.APIStatusError():  # 4xx the table does not name: not worth retrying
            return "invalid_request", False
        case _:  # other SDK failures, such as an error event inside the stream
            return "server", True


def _describe(exc: Exception) -> str:
    return str(exc) or type(exc).__name__
