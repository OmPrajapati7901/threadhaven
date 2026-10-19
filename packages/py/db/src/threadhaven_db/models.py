"""Persistence models for P0 (docs/plan.md section 7). They never cross the API boundary."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import Enum as PyEnum
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Enum, ForeignKey, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from threadhaven_contracts.runs import RunState, StepState
from threadhaven_db.base import Base, TimestampMixin, UTCDateTime, WorkspaceOwned, utc_now
from threadhaven_db.ids import new_id

MESSAGE_ROLES = ("user", "assistant", "system", "tool")
TAINTS = ("trusted", "untrusted")
STEP_KINDS = ("plan", "model", "tool", "verify", "user_input")


def string_enum(name: str, *values: str) -> Enum:
    return Enum(*values, name=name, native_enum=False, create_constraint=True)


def enum_values(members: type[PyEnum]) -> list[str]:
    return [str(member.value) for member in members]


def state_enum(name: str, enum: type[StrEnum]) -> Enum:
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        values_callable=enum_values,
    )


def pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=new_id)


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = pk()
    display_name: Mapped[str] = mapped_column(String)
    email: Mapped[str | None] = mapped_column(String)
    password_hash: Mapped[str] = mapped_column(String)
    failed_logins: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime())


class Workspace(TimestampMixin, Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = pk()
    owner_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Conversation(WorkspaceOwned, TimestampMixin, Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = pk()
    title: Mapped[str] = mapped_column(String)
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class Message(WorkspaceOwned, Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("conversation_id", "seq"),)

    id: Mapped[uuid.UUID] = pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    seq: Mapped[int]
    role: Mapped[str] = mapped_column(string_enum("message_role", *MESSAGE_ROLES))
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    taint: Mapped[str] = mapped_column(string_enum("message_taint", *TAINTS))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Run(WorkspaceOwned, Base):
    __tablename__ = "runs"

    id: Mapped[uuid.UUID] = pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    parent_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id"))
    state: Mapped[RunState] = mapped_column(state_enum("run_state", RunState))
    budget: Mapped[dict[str, Any]] = mapped_column(JSON)
    usage_totals: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    lease_owner: Mapped[str | None] = mapped_column(String)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    attempt: Mapped[int] = mapped_column(default=0)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class Step(WorkspaceOwned, Base):
    __tablename__ = "steps"
    __table_args__ = (UniqueConstraint("run_id", "idx"),)

    id: Mapped[uuid.UUID] = pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    idx: Mapped[int]
    kind: Mapped[str] = mapped_column(string_enum("step_kind", *STEP_KINDS))
    state: Mapped[StepState] = mapped_column(state_enum("step_state", StepState))
    checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class RunEvent(WorkspaceOwned, Base):
    __tablename__ = "run_events"
    __table_args__ = (UniqueConstraint("run_id", "seq"),)

    id: Mapped[uuid.UUID] = pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    seq: Mapped[int]
    v: Mapped[int]
    step_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("steps.id", ondelete="SET NULL"))
    type: Mapped[str] = mapped_column(String)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class UsageRecord(WorkspaceOwned, Base):
    __tablename__ = "usage_records"

    id: Mapped[uuid.UUID] = pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    step_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("steps.id", ondelete="SET NULL"))
    connection_label: Mapped[str] = mapped_column(
        string_enum("connection_label", "local", "plan", "free-tier", "paid-api")
    )
    model_name: Mapped[str] = mapped_column(String)
    served_model: Mapped[str | None] = mapped_column(String)
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cached_tokens: Mapped[int]
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
    latency_ms: Mapped[int]
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
