"""Run events (P0 subset of docs/plan.md section 8). Within v1, fields are only added, with
defaults; the stored-row fixture in the core locked tests enforces it."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field

from threadhaven_contracts.common import Contract
from threadhaven_contracts.runs import RunState


class EventBase(Contract):
    v: Literal[1] = 1
    run_id: uuid.UUID
    seq: int
    ts: datetime
    step_id: uuid.UUID | None = None


class FileCitation(Contract):
    file: str
    snippet: str


class RunStateChanged(EventBase):
    type: Literal["run.state_changed"] = "run.state_changed"
    from_state: RunState | None
    to_state: RunState
    reason: str | None = None


class MessageDelta(EventBase):
    type: Literal["message.delta"] = "message.delta"
    message_id: uuid.UUID
    text: str


class MessageCompleted(EventBase):
    type: Literal["message.completed"] = "message.completed"
    message_id: uuid.UUID
    text: str
    citations: list[FileCitation] = Field(default_factory=list[FileCitation])


class ToolStarted(EventBase):
    type: Literal["tool.started"] = "tool.started"
    tool_call_id: str
    tool: str
    args_preview: dict[str, Any]


class ToolCompleted(EventBase):
    type: Literal["tool.completed"] = "tool.completed"
    tool_call_id: str
    ok: bool
    summary: str


class UsageUpdated(EventBase):
    type: Literal["usage.updated"] = "usage.updated"
    tokens_in: int
    tokens_out: int
    tokens_remaining: int | None = None


class ErrorEvent(EventBase):
    type: Literal["error"] = "error"
    category: Literal["provider", "tool", "policy", "budget", "validation", "internal"]
    message: str
    retryable: bool


class RunCompleted(EventBase):
    type: Literal["run.completed"] = "run.completed"
    outcome: Literal["completed", "completed_with_warnings", "failed", "cancelled"]


class StepDiscarded(EventBase):
    type: Literal["step.discarded"] = "step.discarded"
    reason: Literal["provider_error", "interrupted"]
    # The envelope's step_id names the discarded step. Clients drop the text that step streamed;
    # the step is re-run as a new step.


RunEvent = Annotated[
    RunStateChanged
    | MessageDelta
    | MessageCompleted
    | ToolStarted
    | ToolCompleted
    | UsageUpdated
    | ErrorEvent
    | RunCompleted
    | StepDiscarded,
    Field(discriminator="type"),
]
