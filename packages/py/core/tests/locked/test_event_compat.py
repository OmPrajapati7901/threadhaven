"""Locked compatibility test for P0-12: every stored v1 event row still parses.

The fixture rows are never changed; the Architect adds one when an event type is added.
"""

import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from threadhaven_contracts.events import (
    ErrorEvent,
    MessageCompleted,
    MessageDelta,
    RunCompleted,
    RunStateChanged,
    StepDiscarded,
    ToolCompleted,
    ToolStarted,
    UsageUpdated,
)
from threadhaven_contracts.runs import RunState, StepState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Run, RunEvent, Step, User, Workspace

DB_PACKAGE = Path(__file__).resolve().parents[3] / "db"
FIXTURE = Path(__file__).parent / "fixtures" / "run_events_v1.json"
PASSWORD_HASH = "argon2-placeholder"  # noqa: S105 (a column value, not a credential)
EXPECTED_TYPES = {
    "run.state_changed": RunStateChanged,
    "message.delta": MessageDelta,
    "message.completed": MessageCompleted,
    "tool.started": ToolStarted,
    "tool.completed": ToolCompleted,
    "usage.updated": UsageUpdated,
    "error": ErrorEvent,
    "run.completed": RunCompleted,
    "step.discarded": StepDiscarded,
}


@pytest.fixture
def migrated_url(tmp_path: Path) -> str:
    url = database_url(tmp_path)
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    return url


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(migrated_url)
    yield engine
    await engine.dispose()


@pytest.fixture
def factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def load_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


async def store_rows(factory: async_sessionmaker[AsyncSession], data: dict[str, Any]) -> uuid.UUID:
    """Write the fixture rows exactly as an older version stored them; return the workspace id."""
    run_id = uuid.UUID(data["run_id"])
    step_id = uuid.UUID(data["step_id"])
    async with factory() as session:
        user = User(display_name="Owner", password_hash=PASSWORD_HASH)
        session.add(user)
        await session.flush()
        workspace = Workspace(owner_user_id=user.id, name="A")
        session.add(workspace)
        await session.flush()
        conversation = Conversation(workspace_id=workspace.id, title="c")
        session.add(conversation)
        await session.flush()
        session.add(
            Run(
                id=run_id,
                workspace_id=workspace.id,
                conversation_id=conversation.id,
                state=RunState.FAILED,
                budget={},
            )
        )
        await session.flush()
        session.add(
            Step(
                id=step_id,
                workspace_id=workspace.id,
                run_id=run_id,
                idx=1,
                kind="model",
                state=StepState.FAILED,
            )
        )
        await session.flush()
        for row in data["rows"]:
            session.add(
                RunEvent(
                    workspace_id=workspace.id,
                    run_id=run_id,
                    seq=row["seq"],
                    v=row["v"],
                    type=row["type"],
                    step_id=uuid.UUID(row["step_id"]) if row["step_id"] else None,
                    payload=row["payload"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                )
            )
        await session.commit()
        return workspace.id


def test_fixture_has_one_row_per_v1_event_type() -> None:
    types = [row["type"] for row in load_fixture()["rows"]]
    assert sorted(types) == sorted(EXPECTED_TYPES)


async def test_every_stored_v1_row_parses_through_events_after(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    data = load_fixture()
    workspace_id = await store_rows(factory, data)
    store = RunStore(factory, workspace_id, EventBus())

    events = await store.events_after(uuid.UUID(data["run_id"]), 0)

    assert [event.seq for event in events] == [row["seq"] for row in data["rows"]]
    for event, row in zip(events, data["rows"], strict=True):
        assert isinstance(event, EXPECTED_TYPES[row["type"]])
        assert event.v == 1
        assert event.run_id == uuid.UUID(data["run_id"])
        assert event.ts == datetime.fromisoformat(row["created_at"])
        expected_step = uuid.UUID(row["step_id"]) if row["step_id"] else None
        assert event.step_id == expected_step


async def test_stored_payload_values_survive_parsing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    data = load_fixture()
    workspace_id = await store_rows(factory, data)
    store = RunStore(factory, workspace_id, EventBus())

    events = {e.type: e for e in await store.events_after(uuid.UUID(data["run_id"]), 0)}

    completed = events["message.completed"]
    assert isinstance(completed, MessageCompleted)
    assert completed.citations[0].file == "notes.md"
    started = events["tool.started"]
    assert isinstance(started, ToolStarted)
    assert started.args_preview == {"path": "notes.md"}
    state = events["run.state_changed"]
    assert isinstance(state, RunStateChanged)
    assert state.from_state is None
    assert state.to_state is RunState.QUEUED
