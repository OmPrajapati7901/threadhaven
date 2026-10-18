"""Locked tests for P0-09: every ModelEvent variant round-trips through JSON."""

import pytest
from pydantic import TypeAdapter, ValidationError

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

EVENT_ADAPTER: TypeAdapter[ModelEvent] = TypeAdapter(ModelEvent)

EVERY_VARIANT: list[ModelEvent] = [
    TextDelta(text="Hello"),
    ToolCallReady(
        call=ToolCall(id="call_1", name="kb.search", arguments_json='{"query": "renewal"}')
    ),
    Usage(input_tokens=12, output_tokens=3),
    Usage(input_tokens=12, output_tokens=3, cached_input_tokens=8, served_model="qwen3-coder"),
    Finished(reason="stop"),
    Finished(reason="tool_calls"),
    Finished(reason="length"),
    Finished(reason="cancelled"),
    ProviderError(kind="rate_limit", retryable=True, message="slow down"),
    ProviderError(kind="auth", retryable=False, message="bad key"),
]


@pytest.mark.parametrize("event", EVERY_VARIANT, ids=lambda event: repr(event))
def test_model_event_round_trips_through_json(event: ModelEvent) -> None:
    restored = EVENT_ADAPTER.validate_json(EVENT_ADAPTER.dump_json(event))

    assert type(restored) is type(event)
    assert restored == event


def test_every_model_event_type_tag_is_covered() -> None:
    covered = {event.type for event in EVERY_VARIANT}

    assert covered == {"text_delta", "tool_call", "usage", "finished", "provider_error"}


def test_model_event_dispatches_on_the_type_field() -> None:
    event = EVENT_ADAPTER.validate_python({"type": "finished", "reason": "stop"})

    assert event == Finished(reason="stop")


def test_model_event_rejects_an_unknown_type() -> None:
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({"type": "thinking", "text": "hmm"})


def test_model_request_round_trips_through_json() -> None:
    request = ModelRequest(
        model="qwen3-coder",
        messages=[
            ChatMessage(role="system", content="Be brief."),
            ChatMessage(role="user", content="Find the renewal date."),
            ChatMessage(
                role="assistant",
                tool_calls=[ToolCall(id="call_1", name="kb.search", arguments_json="{}")],
            ),
            ChatMessage(role="tool", content="2026-11-01", tool_call_id="call_1"),
        ],
        tools=[
            ToolSchema(
                name="kb.search",
                description="Search the knowledge base.",
                parameters={"type": "object", "properties": {"query": {"type": "string"}}},
            )
        ],
    )

    restored = ModelRequest.model_validate_json(request.model_dump_json())

    assert restored == request
    assert restored.max_output_tokens == 2048
    assert restored.temperature == 0.0
