"""Locked tests for P0-12: run store steps, checkpoints, discarded steps and step-id validation."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from threadhaven_contracts.events import (
    RunEvent,
    StepDiscarded,
)
from threadhaven_contracts.runs import StepState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import (
    CHECKPOINT_VERSION,
    RunStore,
    UnsupportedCheckpoint,
)
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Step, User, Workspace
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[3] / "db"
PASSWORD_HASH = "argon2-placeholder"  # noqa: S105 (a column value, not a credential)
QUEUE_SIZE = 1000
BUDGET = {"max_steps": 10}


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


class Seeded:
    def __init__(self, a: uuid.UUID, b: uuid.UUID, a_conv: uuid.UUID, b_conv: uuid.UUID) -> None:
        self.workspace_a = a
        self.workspace_b = b
        self.conversation_a = a_conv
        self.conversation_b = b_conv


@pytest.fixture
async def seeded(factory: async_sessionmaker[AsyncSession]) -> Seeded:
    async with factory() as session:
        user = User(display_name="Owner", password_hash=PASSWORD_HASH)
        session.add(user)
        await session.flush()
        workspaces = [Workspace(owner_user_id=user.id, name=name) for name in ("A", "B")]
        session.add_all(workspaces)
        await session.flush()
        conversations = [Conversation(workspace_id=w.id, title=f"c {w.name}") for w in workspaces]
        session.add_all(conversations)
        await session.commit()
        return Seeded(workspaces[0].id, workspaces[1].id, conversations[0].id, conversations[1].id)


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def store(factory: async_sessionmaker[AsyncSession], seeded: Seeded, bus: EventBus) -> RunStore:
    return RunStore(factory, seeded.workspace_a, bus)


@pytest.fixture
async def run_id(store: RunStore, seeded: Seeded) -> uuid.UUID:
    return await store.create_run(seeded.conversation_a, BUDGET)


def usage(n: int = 1) -> dict[str, int]:
    return {"tokens_in": n, "tokens_out": n}


def seqs(events: list[RunEvent]) -> list[int]:
    return [event.seq for event in events]


async def test_last_checkpoint_returns_the_highest_succeeded_step_and_ignores_the_rest(
    store: RunStore, run_id: uuid.UUID
) -> None:
    assert await store.last_checkpoint(run_id) is None
    first, first_idx = await store.start_step(run_id, "model")
    await store.finish_step(first, StepState.SUCCEEDED, {"n": 1})
    second, _ = await store.start_step(run_id, "tool")
    await store.finish_step(second, StepState.SUCCEEDED, {"n": 2})
    failed, _ = await store.start_step(run_id, "model")
    await store.finish_step(failed, StepState.FAILED, {"n": 3})
    interrupted, _ = await store.start_step(run_id, "model")
    await store.finish_step(interrupted, StepState.INTERRUPTED, {"n": 4})
    await store.start_step(run_id, "model")  # still running

    checkpoint = await store.last_checkpoint(run_id)

    assert first_idx == 1
    assert checkpoint is not None
    assert checkpoint.step_idx == 2
    assert checkpoint.data == {"n": 2}


async def test_discard_step_marks_the_step_and_appends_step_discarded_with_its_id(
    factory: async_sessionmaker[AsyncSession], store: RunStore, seeded: Seeded, run_id: uuid.UUID
) -> None:
    step_id, _ = await store.start_step(run_id, "model")

    discarded = await store.discard_step(step_id, "provider_error")

    assert isinstance(discarded, StepDiscarded)
    assert discarded.step_id == step_id
    assert discarded.reason == "provider_error"
    stored = (await store.events_after(run_id, 1))[0]
    assert stored == discarded
    async with scoped_session(factory, seeded.workspace_a) as session:
        step = (await session.execute(select(Step).where(Step.id == step_id))).scalar_one()
    assert step.state is StepState.FAILED


async def test_discard_step_with_interrupted_marks_the_step_interrupted(
    factory: async_sessionmaker[AsyncSession], store: RunStore, seeded: Seeded, run_id: uuid.UUID
) -> None:
    step_id, _ = await store.start_step(run_id, "model")

    await store.discard_step(step_id, "interrupted")

    async with scoped_session(factory, seeded.workspace_a) as session:
        step = (await session.execute(select(Step).where(Step.id == step_id))).scalar_one()
    assert step.state is StepState.INTERRUPTED


async def test_discard_unfinished_steps_returns_only_unfinished_steps_oldest_first(
    store: RunStore, run_id: uuid.UUID
) -> None:
    done, _ = await store.start_step(run_id, "model")
    await store.finish_step(done, StepState.SUCCEEDED, {})
    running_a, _ = await store.start_step(run_id, "tool")
    running_b, _ = await store.start_step(run_id, "model")

    discarded = await store.discard_unfinished_steps(run_id)

    assert discarded == [running_a, running_b]
    events = await store.events_after(run_id, 1)
    assert [e.step_id for e in events] == [running_a, running_b]
    assert all(isinstance(e, StepDiscarded) and e.reason == "interrupted" for e in events)
    assert await store.discard_unfinished_steps(run_id) == []


async def test_a_checkpoint_stored_with_v_2_raises_unsupported_checkpoint(
    factory: async_sessionmaker[AsyncSession], store: RunStore, seeded: Seeded, run_id: uuid.UUID
) -> None:
    step_id, _ = await store.start_step(run_id, "model")
    await store.finish_step(step_id, StepState.SUCCEEDED, {"n": 1})
    async with scoped_session(factory, seeded.workspace_a, write=True) as session:
        step = (await session.execute(select(Step).where(Step.id == step_id))).scalar_one()
        step.checkpoint = {"v": 2, "n": 1}

    with pytest.raises(UnsupportedCheckpoint):
        await store.last_checkpoint(run_id)


async def test_finish_step_stores_the_checkpoint_version(
    factory: async_sessionmaker[AsyncSession], store: RunStore, seeded: Seeded, run_id: uuid.UUID
) -> None:
    step_id, _ = await store.start_step(run_id, "model")

    await store.finish_step(step_id, StepState.SUCCEEDED, {"n": 1})

    async with scoped_session(factory, seeded.workspace_a) as session:
        step = (await session.execute(select(Step).where(Step.id == step_id))).scalar_one()
    assert step.checkpoint == {"v": CHECKPOINT_VERSION, "n": 1}


@pytest.mark.parametrize("event_type", ["message.delta", "tool.started", "tool.completed"])
async def test_events_that_need_a_step_id_are_rejected_without_one_and_write_nothing(
    store: RunStore, run_id: uuid.UUID, event_type: str
) -> None:
    by_type: dict[str, dict[str, Any]] = {
        "message.delta": {"message_id": uuid.uuid4(), "text": "x"},
        "tool.started": {"tool_call_id": "c", "tool": "t", "args_preview": {}},
        "tool.completed": {"tool_call_id": "c", "ok": True, "summary": "s"},
    }
    fields = by_type[event_type]

    with pytest.raises(ValueError, match="step_id"):
        await store.append(run_id, event_type, fields)

    assert seqs(await store.events_after(run_id, 0)) == [1]
