"""Locked tests for P0-13: the run supervisor. Fake clock and sleep; no real waiting."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import structlog
from alembic import command
from alembic.config import Config
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import LogCapture

from threadhaven_contracts.events import RunCompleted
from threadhaven_contracts.runs import RunState, StepState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import Checkpoint, RunStore
from threadhaven_core.runs.supervisor import LeaseUnavailable, RunSupervisor
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Run, User, Workspace
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[3] / "db"
START = datetime(2026, 1, 1, tzinfo=UTC)
LEASE = timedelta(seconds=30)
HEARTBEAT = 5
WAIT = 2  # seconds: the upper bound of a handshake, never a sleep

type Behaviour = Callable[[RunStore, uuid.UUID, asyncio.Event], Awaitable[None]]
type Resume = Checkpoint | None
type Lease = tuple[str | None, datetime | None, int]


class FakeTime:
    """A clock the test moves by hand and a sleep that returns only when the test wakes it."""

    def __init__(self, now: datetime = START) -> None:
        self.now = now
        self._sleeper: asyncio.Future[None] | None = None
        self._parked = asyncio.Event()

    def clock(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self._sleeper = asyncio.get_running_loop().create_future()
        self._parked.set()
        await self._sleeper

    async def next_sleep(self) -> None:
        async with asyncio.timeout(WAIT):
            await self._parked.wait()
        self._parked.clear()

    def wake(self, seconds: float = HEARTBEAT) -> None:
        self.now += timedelta(seconds=seconds)
        sleeper, self._sleeper = self._sleeper, None
        if sleeper is not None:
            sleeper.set_result(None)


class FakeExecutor:
    def __init__(self, store_for: Callable[[uuid.UUID], RunStore], behaviour: Behaviour) -> None:
        self.calls: dict[uuid.UUID, tuple[uuid.UUID, Resume]] = {}
        self.interrupted = asyncio.Event()  # set when the supervisor cancels the task
        self._store_for, self._behaviour, self._called = store_for, behaviour, asyncio.Event()

    async def execute(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, *, resume: Resume, cancel: asyncio.Event
    ) -> None:
        self.calls[run_id] = (workspace_id, resume)
        self._called.set()
        try:
            await self._behaviour(self._store_for(workspace_id), run_id, cancel)
        except asyncio.CancelledError:
            self.interrupted.set()
            raise

    async def wait_calls(self, count: int) -> None:
        async with asyncio.timeout(WAIT):
            while len(self.calls) < count:
                await self._called.wait()
                self._called.clear()


async def until_cancelled(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
    await cancel.wait()


async def complete(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
    await store.transition(run_id, RunState.COMPLETED)


class World:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory, self.bus, self.logs = factory, EventBus(), LogCapture()
        self.workspaces = [uuid.uuid7(), uuid.uuid7()]
        self.conversations = [uuid.uuid7(), uuid.uuid7()]
        self.supervisors: list[RunSupervisor] = []

    def store(self, index: int = 0) -> RunStore:
        return RunStore(self.factory, self.workspaces[index], self.bus)

    async def new_run(self, index: int = 0) -> uuid.UUID:
        return await self.store(index).create_run(self.conversations[index], {"max_steps": 10})

    def supervisor(
        self, owner: str, time: FakeTime, behaviour: Behaviour = until_cancelled
    ) -> tuple[RunSupervisor, FakeExecutor]:
        executor = FakeExecutor(lambda ws: RunStore(self.factory, ws, self.bus), behaviour)
        supervisor = RunSupervisor(
            lambda ws: RunStore(self.factory, ws, self.bus),
            executor,
            factory=self.factory,
            owner_id=owner,
            lease_seconds=int(LEASE.total_seconds()),
            heartbeat_seconds=HEARTBEAT,
            clock=time.clock,
            sleep=time.sleep,
        )
        self.supervisors.append(supervisor)
        return supervisor, executor

    async def submitted(
        self, owner: str, time: FakeTime, behaviour: Behaviour = until_cancelled
    ) -> tuple[uuid.UUID, RunSupervisor, FakeExecutor]:
        run_id = await self.new_run()
        supervisor, executor = self.supervisor(owner, time, behaviour)
        await supervisor.submit(self.workspaces[0], run_id)
        await executor.wait_calls(1)
        return run_id, supervisor, executor

    async def lease(self, run_id: uuid.UUID, index: int = 0) -> Lease:
        async with scoped_session(self.factory, self.workspaces[index]) as session:
            run = await session.get_one(Run, run_id)
            return run.lease_owner, run.lease_expires_at, run.attempt

    async def crashed_run(self, index: int = 0, expired_by: datetime = START) -> uuid.UUID:
        run_id = await self.new_run(index)
        await self.store(index).transition(run_id, RunState.RUNNING)
        lease = {"lease_owner": "dead", "lease_expires_at": expired_by - timedelta(seconds=1)}
        async with scoped_session(self.factory, self.workspaces[index], write=True) as session:
            await session.execute(update(Run).where(Run.id == run_id).values(attempt=1, **lease))
        return run_id

    def run_ids_logged(self, event: str) -> list[object]:
        return [entry.get("run_id") for entry in self.logs.entries if entry["event"] == event]


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_engine(database_url(tmp_path))
    world = World(async_sessionmaker(engine, expire_on_commit=False))
    structlog.configure(processors=[structlog.contextvars.merge_contextvars, world.logs])
    user = User(id=uuid.uuid7(), display_name="Owner", password_hash="x")  # noqa: S106
    async with world.factory() as session:
        session.add(user)
        await session.flush()
        session.add_all(Workspace(id=w, owner_user_id=user.id, name="w") for w in world.workspaces)
        await session.flush()
        pairs = zip(world.conversations, world.workspaces, strict=True)
        session.add_all(Conversation(id=c, workspace_id=w, title="c") for c, w in pairs)
        await session.commit()
    yield world
    for supervisor in world.supervisors:
        await supervisor.shutdown()
    await engine.dispose()
    structlog.reset_defaults()


async def test_a_second_supervisor_takes_the_lease_only_after_expiry(world: World) -> None:
    run_id, _, _ = await world.submitted("a", FakeTime())
    later = FakeTime()
    second, second_executor = world.supervisor("b", later)

    assert await world.store().get_state(run_id) is RunState.RUNNING
    assert await world.lease(run_id) == ("a", START + LEASE, 1)
    with pytest.raises(LeaseUnavailable):
        await second.submit(world.workspaces[0], run_id)
    assert await world.lease(run_id) == ("a", START + LEASE, 1)

    later.now = START + LEASE + timedelta(seconds=1)
    await second.submit(world.workspaces[0], run_id)
    await second_executor.wait_calls(1)

    assert await world.lease(run_id) == ("b", later.now + LEASE, 2)


async def test_the_heartbeat_keeps_a_long_run_lease_alive(world: World) -> None:
    time = FakeTime()
    run_id, _, _ = await world.submitted("a", time)

    for _ in range(12):  # 60 s: twice the lease
        await time.next_sleep()
        time.wake()
    await time.next_sleep()

    assert await world.lease(run_id) == ("a", time.now + LEASE, 1)
    other, _ = world.supervisor("b", FakeTime(time.now))
    with pytest.raises(LeaseUnavailable):
        await other.submit(world.workspaces[0], run_id)


async def test_a_log_line_inside_the_executor_carries_run_id_and_attempt(world: World) -> None:
    logged = asyncio.Event()

    async def log_line(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        structlog.get_logger().info("locked.executor_line")
        logged.set()
        await cancel.wait()

    run_id, _, _ = await world.submitted("a", FakeTime(), log_line)
    async with asyncio.timeout(WAIT):
        await logged.wait()

    [line] = [entry for entry in world.logs.entries if entry["event"] == "locked.executor_line"]
    assert line["run_id"] == str(run_id)
    assert line["attempt"] == 1
    assert world.run_ids_logged("run.lease_acquired") == [str(run_id)]


async def test_recover_resumes_expired_runs_from_their_last_checkpoint(world: World) -> None:
    with_checkpoint = await world.crashed_run(0)
    step_id, _ = await world.store(0).start_step(with_checkpoint, "model")
    await world.store(0).finish_step(step_id, StepState.SUCCEEDED, {"messages": 2})
    without_checkpoint = await world.crashed_run(1)
    live = await world.crashed_run(0, expired_by=START + timedelta(seconds=10))
    queued = await world.new_run(0)
    supervisor, executor = world.supervisor("a", FakeTime())

    resumed = await supervisor.recover()
    await executor.wait_calls(2)

    assert sorted(resumed) == sorted([with_checkpoint, without_checkpoint])
    assert executor.calls == {
        with_checkpoint: (world.workspaces[0], Checkpoint(step_idx=1, data={"messages": 2})),
        without_checkpoint: (world.workspaces[1], None),
    }
    assert await world.lease(with_checkpoint) == ("a", START + LEASE, 2)
    assert await world.lease(without_checkpoint, 1) == ("a", START + LEASE, 2)
    assert (await world.lease(live))[0] == "dead"
    assert (await world.lease(queued))[0] is None


async def test_cancel_reaches_cancelled_within_two_seconds(world: World) -> None:
    run_id, supervisor, _ = await world.submitted("a", FakeTime())
    events = world.bus.subscribe(run_id)

    assert await supervisor.cancel(world.workspaces[0], run_id) is True
    async with asyncio.timeout(2):
        while not isinstance(event := await events.get(), RunCompleted):
            pass

    assert event.outcome == "cancelled"
    history = await world.store().events_after(run_id, 0)
    states = [event.to_state for event in history if event.type == "run.state_changed"]
    assert states[-2:] == [RunState.CANCELLING, RunState.CANCELLED]


async def test_a_terminal_run_releases_its_lease(world: World) -> None:
    run_id, _, _ = await world.submitted("a", FakeTime(), complete)

    async with asyncio.timeout(WAIT):
        while await world.lease(run_id) != (None, None, 1):  # each read yields to the run task
            pass

    assert await world.store().get_state(run_id) is RunState.COMPLETED


async def test_a_heartbeat_that_finds_its_lease_taken_cancels_the_task(world: World) -> None:
    asleep = FakeTime()
    run_id, _, executor = await world.submitted("a", asleep)
    await asleep.next_sleep()

    awake = FakeTime(START + LEASE + timedelta(seconds=1))  # the laptop slept past the lease
    other, _ = world.supervisor("b", awake)
    assert await other.recover() == [run_id]
    asleep.wake(LEASE.total_seconds() + 1)
    async with asyncio.timeout(WAIT):
        await executor.interrupted.wait()

    assert world.run_ids_logged("run.lease_lost") == [str(run_id)]
    assert await world.lease(run_id) == ("b", awake.now + LEASE, 2)
    assert await world.store().get_state(run_id) is RunState.RUNNING


async def test_recover_skips_a_run_whose_task_is_still_live_here(world: World) -> None:
    time = FakeTime()
    run_id, supervisor, executor = await world.submitted("a", time)

    time.now += LEASE + timedelta(seconds=1)  # expired, but the heartbeat has not woken yet

    assert await supervisor.recover() == []
    assert list(executor.calls) == [run_id]
