"""Model I/O contracts: the request every adapter accepts and the events every adapter streams."""

from typing import Annotated, Any, Literal

from pydantic import Field

from threadhaven_contracts.common import Contract


class ToolCall(Contract):
    id: str
    name: str
    arguments_json: str  # raw JSON text exactly as the model produced it


class ChatMessage(Contract):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_call_id: str | None = None  # set on role="tool"
    tool_calls: list[ToolCall] = Field(default_factory=list[ToolCall])  # set on role="assistant"


class ToolSchema(Contract):
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema object


class ModelRequest(Contract):
    model: str
    messages: list[ChatMessage]
    tools: list[ToolSchema] = Field(default_factory=list[ToolSchema])
    max_output_tokens: int = 2048
    temperature: float = 0.0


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
