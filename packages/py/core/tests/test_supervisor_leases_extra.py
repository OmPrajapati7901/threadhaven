"""Supervisor branches the P0-13 locked tests do not reach: heartbeat, fencing, recover, errors."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import structlog
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import LogCapture
from structlog.typing import EventDict

from threadhaven_contracts.runs import RunState
from threadhaven_core.interfaces.executor import UnsupportedCheckpoint
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.leases import Leases
from threadhaven_core.runs.store import RunNotFound, RunStore
from threadhaven_core.runs.supervisor import RunSupervisor
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Run, User, Workspace
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[2] / "db"
START = datetime(2026, 1, 1, tzinfo=UTC)
WAIT = 2
LOCKED = OperationalError("UPDATE runs", {}, Exception("database is locked"))

type Behaviour = Callable[[RunStore, uuid.UUID, asyncio.Event], Awaitable[None]]
type Sleep = Callable[[float], Awaitable[None]]


async def park(seconds: float) -> None:  # the heartbeat stays idle until shutdown
    await asyncio.Event().wait()


async def obey(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
    await cancel.wait()


class Executor:
    def __init__(self, store_for: Callable[[uuid.UUID], RunStore], behaviour: Behaviour) -> None:
        self.started, self.interrupted = asyncio.Event(), asyncio.Event()
        self._store_for, self._behaviour = store_for, behaviour

    async def execute(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, *, cancel: asyncio.Event
    ) -> None:
        self.started.set()
        try:
            await self._behaviour(self._store_for(workspace_id), run_id, cancel)
        except asyncio.CancelledError:
            self.interrupted.set()
            raise


class Env:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory, self.bus, self.logs = factory, EventBus(), LogCapture()
        self.workspace, self.conversation = uuid.uuid7(), uuid.uuid7()
        self.now, self.beats = START, asyncio.Queue[None]()
        self.supervisors: list[RunSupervisor] = []

    def store(self, workspace_id: uuid.UUID | None = None) -> RunStore:
        return RunStore(self.factory, workspace_id or self.workspace, self.bus)

    async def beat(self, seconds: float) -> None:
        await self.beats.get()

    def supervisor(
        self, behaviour: Behaviour = obey, sleep: Sleep = park, grace: float = 2
    ) -> tuple[RunSupervisor, Executor]:
        executor = Executor(self.store, behaviour)
        supervisor = RunSupervisor(
            self.store,
            executor,
            factory=self.factory,
            owner_id="me",
            cancel_grace_seconds=grace,
            clock=lambda: self.now,
            sleep=sleep,
        )
        self.supervisors.append(supervisor)
        return supervisor, executor

    async def run(self, *states: RunState) -> uuid.UUID:
        run_id = await self.store().create_run(self.conversation, {})
        for state in states:
            await self.store().transition(run_id, state)
        return run_id

    async def set_lease(self, run_id: uuid.UUID, owner: str, expires: datetime) -> None:
        async with scoped_session(self.factory, self.workspace, write=True) as session:
            values = {"lease_owner": owner, "lease_expires_at": expires}
            await session.execute(update(Run).where(Run.id == run_id).values(**values))

    async def lease(self, run_id: uuid.UUID) -> tuple[Any, ...]:
        async with scoped_session(self.factory, self.workspace) as session:
            run = await session.get_one(Run, run_id)
            return run.lease_owner, run.attempt

    async def until_logged(self, name: str) -> list[EventDict]:
        async with asyncio.timeout(WAIT):
            while not self.events(name):
                await self.read_once()  # a database read yields to the run task
        return self.events(name)

    async def until_released(self, run_id: uuid.UUID) -> None:
        async with asyncio.timeout(WAIT):
            while (await self.lease(run_id))[0] is not None:
                pass

    async def read_once(self) -> None:
        async with scoped_session(self.factory, self.workspace) as session:
            await session.get(Run, uuid.uuid7())

    def events(self, name: str) -> list[EventDict]:
        return [entry for entry in self.logs.entries if entry["event"] == name]


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_engine(database_url(tmp_path))
    env = Env(async_sessionmaker(engine, expire_on_commit=False))
    structlog.configure(processors=[structlog.contextvars.merge_contextvars, env.logs])
    async with env.factory() as session:
        session.add(user := User(display_name="Owner", password_hash="x"))  # noqa: S106
        await session.flush()
        session.add(Workspace(id=env.workspace, owner_user_id=user.id, name="w"))
        await session.flush()
        session.add(Conversation(id=env.conversation, workspace_id=env.workspace, title="c"))
        await session.commit()
    yield env
    for supervisor in env.supervisors:
        await supervisor.shutdown()
    await engine.dispose()
    structlog.reset_defaults()


async def test_a_task_ignoring_cancel_is_cancelled_after_the_grace_period(env: Env) -> None:
    async def grace_passes(seconds: float) -> None:
        if seconds != 0.5:
            await park(seconds)

    async def hang(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await asyncio.Event().wait()

    supervisor, executor = env.supervisor(hang, sleep=grace_passes, grace=0.5)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)
    async with asyncio.timeout(WAIT):
        await executor.started.wait()

    assert await supervisor.cancel(env.workspace, run_id) is True

    [line] = await env.until_logged("run.cancel_escalated")
    assert line["run_id"] == str(run_id)
    await env.until_released(run_id)
    assert await env.store().get_state(run_id) is RunState.CANCELLED


async def test_a_heartbeat_error_is_logged_while_the_confirmed_lease_lasts(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[datetime] = []
    extend = Leases.extend

    async def flaky(self: Leases, workspace_id: uuid.UUID, run_id: uuid.UUID) -> datetime | None:
        calls.append(env.now)
        if len(calls) == 1:
            raise LOCKED
        return await extend(self, workspace_id, run_id)

    monkeypatch.setattr(Leases, "extend", flaky)
    supervisor, _ = env.supervisor(sleep=env.beat)
    await supervisor.submit(env.workspace, await env.run())
    env.beats.put_nowait(None)
    await env.until_logged("run.heartbeat_failed")
    env.beats.put_nowait(None)

    async with asyncio.timeout(WAIT):
        while len(calls) < 2:
            await env.read_once()
    assert env.events("run.lease_lost") == []


async def test_heartbeat_errors_past_the_confirmed_lease_cancel_the_task(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: Leases, workspace_id: uuid.UUID, run_id: uuid.UUID) -> None:
        raise LOCKED

    monkeypatch.setattr(Leases, "extend", broken)
    supervisor, executor = env.supervisor(sleep=env.beat)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)
    async with asyncio.timeout(WAIT):
        await executor.started.wait()

    env.now = START + timedelta(seconds=31)  # the database stayed down past the lease
    env.beats.put_nowait(None)

    async with asyncio.timeout(WAIT):
        await executor.interrupted.wait()
    assert [line["run_id"] for line in env.events("run.lease_lost")] == [str(run_id)]
    assert await env.lease(run_id) == ("me", 1)  # a lost owner writes nothing
    assert await env.store().get_state(run_id) is RunState.RUNNING


async def test_a_stale_owner_cannot_write_the_final_state(env: Env) -> None:
    async def lose_lease(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await env.set_lease(run_id, "other", START + timedelta(hours=1))

    supervisor, _ = env.supervisor(lose_lease)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    [line] = await env.until_logged("run.lease_lost")
    assert line["reason"] == "write_fenced"
    assert await env.store().get_state(run_id) is RunState.RUNNING
    assert (await env.lease(run_id))[0] == "other"


async def test_recover_skips_runs_it_cannot_acquire(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken, missing = await env.run(RunState.RUNNING), uuid.uuid7()
    await env.set_lease(taken, "other", START + timedelta(hours=1))

    async def stale_scan(self: Leases) -> list[tuple[uuid.UUID, uuid.UUID, RunState]]:
        return [
            (env.workspace, taken, RunState.RUNNING),
            (env.workspace, missing, RunState.RUNNING),
        ]

    monkeypatch.setattr(Leases, "expired", stale_scan)
    supervisor, _ = env.supervisor()

    assert await supervisor.recover() == []
    assert await env.lease(taken) == ("other", 0)
    assert [line["run_id"] for line in env.events("run.recover_failed")] == [str(missing)]


async def test_recover_fails_a_run_whose_stored_state_the_executor_cannot_read(env: Env) -> None:
    async def refuse(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        raise UnsupportedCheckpoint("graph state v99 is not v1")  # P1-03: the executor's check

    supervisor, executor = env.supervisor(refuse)
    run_id = await env.run(RunState.RUNNING)
    assert await supervisor.recover() == [run_id]
    await env.until_logged("run.resume_failed")
    await env.until_released(run_id)
    assert await env.store().get_state(run_id) is RunState.FAILED
    assert executor.started.is_set()
    events = await env.store().events_after(run_id, 0)
    reasons = [getattr(e, "reason", None) for e in events if e.type == "run.state_changed"]
    assert reasons[-1] == "unsupported_checkpoint"


async def test_a_failed_settle_and_release_are_logged(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def delete_run(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        async with scoped_session(env.factory, env.workspace, write=True) as session:
            await session.execute(delete(Run).where(Run.id == run_id))

    async def broken(self: Leases, workspace_id: uuid.UUID, run_id: uuid.UUID) -> None:
        raise LOCKED

    monkeypatch.setattr(Leases, "release", broken)
    supervisor, _ = env.supervisor(delete_run)
    await supervisor.submit(env.workspace, await env.run())

    await env.until_logged("run.release_failed")
    assert len(env.events("run.settle_failed")) == 1


async def test_a_start_up_error_is_logged_and_the_lease_released(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def vanished(self: RunStore, run_id: uuid.UUID) -> RunState:
        raise RunNotFound(f"run {run_id} not found")

    supervisor, executor = env.supervisor()
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)
    monkeypatch.setattr(RunStore, "get_state", vanished)  # before the task's first step

    await env.until_released(run_id)
    assert len(env.events("run.start_failed")) == len(env.events("run.settle_failed")) == 1
    assert not executor.started.is_set()
