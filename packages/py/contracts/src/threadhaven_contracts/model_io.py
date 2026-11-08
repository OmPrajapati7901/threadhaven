"""Model I/O contracts: tool calls and schemas, and the scripted model events (ModelEvent). Core
works on LangChain messages (P1-03); a request has no contract of its own any more."""

from typing import Annotated, Any, Literal

from pydantic import Field

from threadhaven_contracts.common import Contract


class ToolCall(Contract):
    id: str
    name: str
    arguments_json: str  # raw JSON text exactly as the model produced it


class ToolSchema(Contract):
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema object


class TextDelta(Contract):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolCallReady(Contract):
    type: Literal["tool_call"] = "tool_call"
    call: ToolCall


class Usage(Contract):
    type: Literal["usage"] = "usage"
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    served_model: str | None = None  # the model id the endpoint reports, e.g. from OmniRoute


class Finished(Contract):
    type: Literal["finished"] = "finished"
    reason: Literal["stop", "tool_calls", "length", "cancelled"]


class ProviderError(Contract):
    type: Literal["provider_error"] = "provider_error"
    kind: Literal["rate_limit", "server", "timeout", "connection", "auth", "invalid_request"]
    retryable: bool
    message: str


ModelEvent = Annotated[
    TextDelta | ToolCallReady | Usage | Finished | ProviderError,
    Field(discriminator="type"),
]
