"""Locked tests for P0-12: the run store (state, steps, checkpoints and the event log)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from threadhaven_contracts.events import (
    MessageDelta,
    RunCompleted,
    RunEvent,
    RunStateChanged,
    StepDiscarded,
    UsageUpdated,
)
from threadhaven_contracts.runs import RunState, StepState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.states import InvalidTransition
from threadhaven_core.runs.store import (
    CHECKPOINT_VERSION,
    RunNotFound,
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


async def test_a_new_run_is_queued_with_one_event_at_seq_1(
    store: RunStore, run_id: uuid.UUID
) -> None:
    assert await store.get_state(run_id) is RunState.QUEUED

    events = await store.events_after(run_id, 0)

    assert len(events) == 1
    first = events[0]
    assert isinstance(first, RunStateChanged)
    assert first.seq == 1
    assert first.from_state is None
    assert first.to_state is RunState.QUEUED


async def test_an_invalid_transition_raises_and_writes_no_event(
    store: RunStore, run_id: uuid.UUID
) -> None:
    with pytest.raises(InvalidTransition):
        await store.transition(run_id, RunState.COMPLETED)

    assert await store.get_state(run_id) is RunState.QUEUED
    assert seqs(await store.events_after(run_id, 0)) == [1]


async def test_a_valid_transition_records_state_and_event(
    store: RunStore, run_id: uuid.UUID
) -> None:
    changed = await store.transition(run_id, RunState.RUNNING, reason="picked up")

    assert changed.from_state is RunState.QUEUED
    assert changed.to_state is RunState.RUNNING
    assert changed.reason == "picked up"
    assert changed.seq == 2
    assert await store.get_state(run_id) is RunState.RUNNING


async def test_100_appends_give_seq_1_to_100_without_gaps(
    store: RunStore, run_id: uuid.UUID
) -> None:
    for _ in range(99):
        await store.append(run_id, "usage.updated", usage())

    events = await store.events_after(run_id, 0, limit=1000)
    assert seqs(events) == list(range(1, 101))


async def test_20_concurrent_appends_give_unique_gapless_seqs(
    store: RunStore, run_id: uuid.UUID
) -> None:
    results = await asyncio.gather(
        *(store.append(run_id, "usage.updated", usage(i)) for i in range(20))
    )

    assert sorted(seqs(list(results))) == list(range(2, 22))
    assert seqs(await store.events_after(run_id, 0)) == list(range(1, 22))


async def test_events_after_returns_later_events_as_typed_events(
    store: RunStore, run_id: uuid.UUID
) -> None:
    for i in range(49):
        await store.append(run_id, "usage.updated", usage(i))

    events = await store.events_after(run_id, 40)

    assert seqs(events) == list(range(41, 51))
    assert all(isinstance(event, UsageUpdated) for event in events)
    assert len(await store.events_after(run_id, 0, limit=5)) == 5


async def test_a_subscriber_receives_each_event_once_and_only_after_commit(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded, bus: EventBus
) -> None:
    store = RunStore(factory, seeded.workspace_a, bus)
    run_id = await store.create_run(seeded.conversation_a, BUDGET)
    queue = bus.subscribe(run_id)
    assert queue.empty()

    appended = await store.append(run_id, "usage.updated", usage())
    delivered = queue.get_nowait()

    assert delivered == appended
    assert queue.empty()
    assert seqs(await store.events_after(run_id, 1)) == [2]


async def test_nothing_is_published_when_the_write_fails(
    store: RunStore, bus: EventBus, run_id: uuid.UUID
) -> None:
    queue = bus.subscribe(run_id)

    with pytest.raises(InvalidTransition):
        await store.transition(run_id, RunState.COMPLETED)

    assert queue.empty()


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


async def test_an_unknown_run_id_raises_run_not_found_from_every_method(store: RunStore) -> None:
    missing = uuid.uuid4()
    calls = [
        store.transition(missing, RunState.RUNNING),
        store.append(missing, "usage.updated", usage()),
        store.start_step(missing, "model"),
        store.last_checkpoint(missing),
        store.events_after(missing, 0),
        store.get_state(missing),
        store.discard_unfinished_steps(missing),
    ]
    for call in calls:
        with pytest.raises(RunNotFound):
            await call


async def test_a_transition_to_cancelled_also_appends_run_completed(
    store: RunStore, run_id: uuid.UUID
) -> None:
    await store.transition(run_id, RunState.CANCELLED, reason="user")

    events = await store.events_after(run_id, 0)

    assert [event.type for event in events] == [
        "run.state_changed",
        "run.state_changed",
        "run.completed",
    ]
    completed = events[-1]
    assert isinstance(completed, RunCompleted)
    assert completed.outcome == "cancelled"
    assert seqs(events) == [1, 2, 3]


async def test_a_run_from_another_workspace_is_invisible(
    factory: async_sessionmaker[AsyncSession], seeded: Seeded, bus: EventBus, run_id: uuid.UUID
) -> None:
    other = RunStore(factory, seeded.workspace_b, bus)

    with pytest.raises(RunNotFound):
        await other.get_state(run_id)
    with pytest.raises(RunNotFound):
        await other.append(run_id, "usage.updated", usage())
    with pytest.raises(RunNotFound):
        await other.events_after(run_id, 0)


async def test_concurrent_writes_to_three_runs_keep_every_runs_seqs_gapless(
    store: RunStore, seeded: Seeded, run_id: uuid.UUID
) -> None:
    second = await store.create_run(seeded.conversation_a, BUDGET)
    third = await store.create_run(seeded.conversation_a, BUDGET)

    await asyncio.gather(
        *(store.append(run_id, "usage.updated", usage()) for _ in range(15)),
        *(store.append(second, "usage.updated", usage()) for _ in range(15)),
        store.transition(third, RunState.RUNNING),
    )

    assert seqs(await store.events_after(run_id, 0, limit=100)) == list(range(1, 17))
    assert seqs(await store.events_after(second, 0, limit=100)) == list(range(1, 17))
    assert seqs(await store.events_after(third, 0, limit=100)) == [1, 2]


async def test_an_event_read_back_keeps_its_v_and_step_id(
    store: RunStore, run_id: uuid.UUID
) -> None:
    step_id, _ = await store.start_step(run_id, "model")
    message_id = uuid.uuid4()

    await store.append(run_id, "message.delta", {"message_id": message_id, "text": "hi"}, step_id)
    delta = (await store.events_after(run_id, 1))[0]

    assert isinstance(delta, MessageDelta)
    assert delta.v == 1
    assert delta.step_id == step_id
    assert delta.message_id == message_id
    assert delta.text == "hi"


@pytest.mark.parametrize("event_type", ["message.delta", "tool.started", "tool.completed"])
async def test_events_that_need_a_step_id_are_rejected_without_one_and_write_nothing(
    store: RunStore, run_id: uuid.UUID, event_type: str
) -> None:
    fields = {
        "message.delta": {"message_id": uuid.uuid4(), "text": "x"},
        "tool.started": {"tool_call_id": "c", "tool": "t", "args_preview": {}},
        "tool.completed": {"tool_call_id": "c", "ok": True, "summary": "s"},
    }[event_type]

    with pytest.raises(ValueError, match="step_id"):
        await store.append(run_id, event_type, fields)

    assert seqs(await store.events_after(run_id, 0)) == [1]


async def test_a_full_subscriber_receives_none_and_is_removed_while_others_carry_on(
    store: RunStore, bus: EventBus, run_id: uuid.UUID
) -> None:
    slow = bus.subscribe(run_id)
    healthy = bus.subscribe(run_id)
    for _ in range(QUEUE_SIZE):
        await store.append(run_id, "usage.updated", usage())
        healthy.get_nowait()
    assert slow.full()

    overflow = await store.append(run_id, "usage.updated", usage())

    assert slow.qsize() == 1
    assert slow.get_nowait() is None
    assert healthy.get_nowait() == overflow
    later = await store.append(run_id, "usage.updated", usage())
    assert slow.empty()
    assert healthy.get_nowait() == later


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
