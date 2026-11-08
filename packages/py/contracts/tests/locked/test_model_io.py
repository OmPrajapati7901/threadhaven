"""Locked tests for P0-09: every ModelEvent variant round-trips through JSON. P1-03: ChatMessage
and ModelRequest left contracts (core uses LangChain messages); ToolSchema still round-trips."""

import pytest
from pydantic import TypeAdapter, ValidationError

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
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


def test_tool_schema_round_trips_through_json() -> None:
    schema = ToolSchema(
        name="kb.search",
        description="Search the knowledge base.",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
    )

    restored = ToolSchema.model_validate_json(schema.model_dump_json())

    assert restored == schema
