"""Conversation, message and run-start contracts for the conversations and runs API."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import Field

from threadhaven_contracts.common import Contract
from threadhaven_contracts.runs import RunState


class ConversationCreate(Contract):
    title: str = Field(default="New conversation", min_length=1, max_length=200)


class RunSummary(Contract):
    id: uuid.UUID
    conversation_id: uuid.UUID
    state: RunState
    created_at: datetime


class ConversationSummary(Contract):
    id: uuid.UUID
    title: str
    created_at: datetime


class ConversationDetail(ConversationSummary):
    latest_run: RunSummary | None


class MessageOut(Contract):
    id: uuid.UUID
    seq: int
    role: Literal["user", "assistant", "system", "tool"]
    text: str
    run_id: uuid.UUID | None
    created_at: datetime


class StartRunRequest(Contract):
    message: str = Field(min_length=1, max_length=20_000)


class RunStarted(Contract):
    run_id: uuid.UUID
    events_url: str  # "/api/v1/runs/{run_id}/events"
