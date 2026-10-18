"""baseline: workspaces, users, auth sessions, conversations, messages, runs, steps, run events.

Revision ID: 0001
Revises:
Create Date: 2026-10-18

Self-contained: datetimes are plain naive-UTC DateTime columns (the models wrap them in
UTCDateTime) and every enum is a VARCHAR with one named CHECK constraint.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.schema import SchemaItem

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_STATES = (
    "queued",
    "running",
    "waiting_approval",
    "paused",
    "needs_attention",
    "cancelling",
    "completed",
    "completed_with_warnings",
    "failed",
    "cancelled",
)
STEP_STATES = ("pending", "running", "succeeded", "failed", "interrupted", "skipped")
STEP_KINDS = ("plan", "model", "tool", "verify", "user_input")
MESSAGE_ROLES = ("user", "assistant", "system", "tool")
TAINTS = ("trusted", "untrusted")
OWNED_TABLES = ("conversations", "runs", "messages", "steps", "run_events")


def uuid_pk() -> sa.Column[uuid.UUID]:
    return sa.Column("id", sa.Uuid(), nullable=False)


def ts(name: str, *, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(), nullable=nullable)


def enum(table: str, column: str, name: str, values: tuple[str, ...]) -> list[SchemaItem]:
    """A VARCHAR column plus its CHECK constraint, named as the model's naming convention does."""
    quoted = ", ".join(f"'{value}'" for value in values)
    return [
        sa.Column(column, sa.String(max(map(len, values))), nullable=False),
        sa.CheckConstraint(f"{column} IN ({quoted})", name=op.f(f"ck_{table}_{name}")),
    ]


def owned(table: str) -> list[SchemaItem]:
    return [
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f(f"fk_{table}_workspace_id_workspaces"),
            ondelete="RESTRICT",
        ),
    ]


def fk(table: str, column: str, target: str, ondelete: str | None) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=op.f(f"fk_{table}_{column}_{target}"), ondelete=ondelete
    )


def create_identity_tables() -> None:
    op.create_table(
        "users",
        uuid_pk(),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        ts("locked_until", nullable=True),
        ts("created_at"),
        ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_table(
        "auth_sessions",
        uuid_pk(),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        ts("created_at"),
        ts("expires_at"),
        ts("last_seen_at"),
        fk("auth_sessions", "user_id", "users", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_auth_sessions_token_hash")),
    )
    op.create_table(
        "workspaces",
        uuid_pk(),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        ts("created_at"),
        ts("updated_at"),
        fk("workspaces", "owner_user_id", "users", "RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
    )


def create_conversation_tables() -> None:
    op.create_table(
        "conversations",
        uuid_pk(),
        sa.Column("title", sa.String(), nullable=False),
        ts("archived_at", nullable=True),
        *owned("conversations"),
        ts("created_at"),
        ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversations")),
    )
    op.create_table(
        "runs",
        uuid_pk(),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("parent_run_id", sa.Uuid(), nullable=True),
        *enum("runs", "state", "run_state", RUN_STATES),
        sa.Column("budget", sa.JSON(), nullable=False),
        sa.Column("usage_totals", sa.JSON(), nullable=False),
        sa.Column("lease_owner", sa.String(), nullable=True),
        ts("lease_expires_at", nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("error", sa.JSON(), nullable=True),
        ts("created_at"),
        ts("started_at", nullable=True),
        ts("ended_at", nullable=True),
        *owned("runs"),
        fk("runs", "conversation_id", "conversations", "CASCADE"),
        fk("runs", "parent_run_id", "runs", None),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_runs")),
    )
    op.create_table(
        "messages",
        uuid_pk(),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        *enum("messages", "role", "message_role", MESSAGE_ROLES),
        sa.Column("content", sa.JSON(), nullable=False),
        *enum("messages", "taint", "message_taint", TAINTS),
        ts("created_at"),
        *owned("messages"),
        fk("messages", "conversation_id", "conversations", "CASCADE"),
        fk("messages", "run_id", "runs", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_messages")),
        sa.UniqueConstraint("conversation_id", "seq", name=op.f("uq_messages_conversation_id_seq")),
    )


def create_step_tables() -> None:
    op.create_table(
        "steps",
        uuid_pk(),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        *enum("steps", "kind", "step_kind", STEP_KINDS),
        *enum("steps", "state", "step_state", STEP_STATES),
        sa.Column("checkpoint", sa.JSON(), nullable=False),
        ts("started_at"),
        ts("ended_at", nullable=True),
        *owned("steps"),
        fk("steps", "run_id", "runs", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_steps")),
        sa.UniqueConstraint("run_id", "idx", name=op.f("uq_steps_run_id_idx")),
    )
    op.create_table(
        "run_events",
        uuid_pk(),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("v", sa.Integer(), nullable=False),
        sa.Column("step_id", sa.Uuid(), nullable=True),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        ts("created_at"),
        *owned("run_events"),
        fk("run_events", "run_id", "runs", "CASCADE"),
        fk("run_events", "step_id", "steps", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_events")),
        sa.UniqueConstraint("run_id", "seq", name=op.f("uq_run_events_run_id_seq")),
    )


def upgrade() -> None:
    create_identity_tables()
    create_conversation_tables()
    create_step_tables()
    for table in OWNED_TABLES:
        op.create_index(op.f(f"ix_{table}_workspace_id"), table, ["workspace_id"])


def downgrade() -> None:
    for table in OWNED_TABLES:
        op.drop_index(op.f(f"ix_{table}_workspace_id"), table_name=table)
    for table in (*reversed(OWNED_TABLES), "workspaces", "auth_sessions", "users"):
        op.drop_table(table)
