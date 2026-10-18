"""Extra P0-12 tests: validation failures, the bus as an observer, and unknown ids."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from threadhaven_contracts.events import RunCompleted, UsageUpdated
from threadhaven_contracts.runs import RunState, StepState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore, StepNotFound
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, User, Workspace

DB_PACKAGE = Path(__file__).resolve().parents[2] / "db"
PASSWORD_HASH = "argon2-placeholder"  # noqa: S105 (a column value, not a credential)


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
async def setup(engine: AsyncEngine) -> tuple[RunStore, EventBus, uuid.UUID]:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        user = User(display_name="Owner", password_hash=PASSWORD_HASH)
        session.add(user)
        await session.flush()
        workspace = Workspace(owner_user_id=user.id, name="A")
        session.add(workspace)
        await session.flush()
        conversation = Conversation(workspace_id=workspace.id, title="c")
        session.add(conversation)
        await session.commit()
    bus = EventBus()
    store = RunStore(factory, workspace.id, bus)
    return store, bus, conversation.id


async def test_append_with_fields_that_do_not_fit_the_type_raises_and_writes_nothing(
    setup: tuple[RunStore, EventBus, uuid.UUID],
) -> None:
    store, _, conversation_id = setup
    run_id = await store.create_run(conversation_id, {})

    with pytest.raises(ValidationError):
        await store.append(run_id, "usage.updated", {"tokens_in": "many"})
    with pytest.raises(ValidationError):
        await store.append(run_id, "no.such_type", {})

    assert [e.seq for e in await store.events_after(run_id, 0)] == [1]


async def test_append_rejects_fields_that_set_envelope_columns(
    setup: tuple[RunStore, EventBus, uuid.UUID],
) -> None:
    store, _, conversation_id = setup
    run_id = await store.create_run(conversation_id, {})

    with pytest.raises(ValueError, match="envelope"):
        await store.append(run_id, "usage.updated", {"tokens_in": 1, "tokens_out": 1, "seq": 99})

    assert [e.seq for e in await store.events_after(run_id, 0)] == [1]


async def test_create_run_for_an_unknown_conversation_writes_nothing(
    setup: tuple[RunStore, EventBus, uuid.UUID],
) -> None:
    store, _, _ = setup

    with pytest.raises(LookupError):
        await store.create_run(uuid.uuid4(), {})


async def test_step_methods_raise_step_not_found_for_an_unknown_step(
    setup: tuple[RunStore, EventBus, uuid.UUID],
) -> None:
    store, _, _ = setup

    with pytest.raises(StepNotFound):
        await store.finish_step(uuid.uuid4(), StepState.SUCCEEDED, {})
    with pytest.raises(StepNotFound):
        await store.discard_step(uuid.uuid4(), "interrupted")


async def test_a_terminal_transition_publishes_both_events_after_commit(
    setup: tuple[RunStore, EventBus, uuid.UUID],
) -> None:
    store, bus, conversation_id = setup
    run_id = await store.create_run(conversation_id, {})
    queue = bus.subscribe(run_id)

    await store.transition(run_id, RunState.RUNNING)
    await store.transition(run_id, RunState.FAILED, reason="boom")

    delivered = [queue.get_nowait() for _ in range(3)]
    assert [e.type for e in delivered if e is not None] == [
        "run.state_changed",
        "run.state_changed",
        "run.completed",
    ]
    completed = delivered[-1]
    assert isinstance(completed, RunCompleted)
    assert completed.outcome == "failed"
    assert queue.empty()


async def test_unsubscribe_stops_delivery_and_is_idempotent(
    setup: tuple[RunStore, EventBus, uuid.UUID],
) -> None:
    store, bus, conversation_id = setup
    run_id = await store.create_run(conversation_id, {})
    queue = bus.subscribe(run_id)

    bus.unsubscribe(run_id, queue)
    bus.unsubscribe(run_id, queue)
    bus.unsubscribe(uuid.uuid4(), queue)
    await store.append(run_id, "usage.updated", {"tokens_in": 1, "tokens_out": 1})

    assert queue.empty()


async def test_publish_never_raises_even_when_delivery_fails(
    setup: tuple[RunStore, EventBus, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, bus, conversation_id = setup
    run_id = await store.create_run(conversation_id, {})
    bus.subscribe(run_id)

    def explode(*_args: object) -> None:
        raise RuntimeError("subscriber bug")

    monkeypatch.setattr(bus, "_deliver", explode)
    appended = await store.append(run_id, "usage.updated", {"tokens_in": 1, "tokens_out": 1})

    assert isinstance(appended, UsageUpdated)
    assert [e.seq for e in await store.events_after(run_id, 0)] == [1, 2]


@pytest.mark.parametrize(
    ("event_type", "fields"),
    [
        ("run.state_changed", {"from_state": None, "to_state": "running"}),
        ("run.completed", {"outcome": "completed"}),
    ],
)
async def test_append_rejects_events_that_only_transition_writes(
    setup: tuple[RunStore, EventBus, uuid.UUID], event_type: str, fields: dict[str, Any]
) -> None:
    store, bus, conversation_id = setup
    run_id = await store.create_run(conversation_id, {})
    queue = bus.subscribe(run_id)

    with pytest.raises(ValueError, match="transition"):
        await store.append(run_id, event_type, fields)

    assert await store.get_state(run_id) is RunState.QUEUED
    assert [e.seq for e in await store.events_after(run_id, 0)] == [1]
    assert queue.empty()
