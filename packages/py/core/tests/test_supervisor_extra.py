"""Branches and error paths of the run supervisor that the P0-13 locked tests do not reach."""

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

from threadhaven_contracts.runs import RunState, StepState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunNotFound, RunStore
from threadhaven_core.runs.supervisor import LeaseUnavailable, RunSupervisor, utc_now
from threadhaven_core.settings import Settings
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Run, Step, User, Workspace
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[2] / "db"
START = datetime(2026, 1, 1, tzinfo=UTC)
WAIT = 2

type Sleep = Callable[[float], Awaitable[None]]
type Behaviour = Callable[[RunStore, uuid.UUID, asyncio.Event], Awaitable[None]]


async def park(seconds: float) -> None:  # the heartbeat stays idle until shutdown
    await asyncio.Event().wait()


class Executor:
    def __init__(self, store_for: Callable[[uuid.UUID], RunStore], behaviour: Behaviour) -> None:
        self.started = asyncio.Event()
        self._store_for, self._behaviour = store_for, behaviour

    async def execute(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, *, resume: object, cancel: asyncio.Event
    ) -> None:
        self.started.set()
        await self._behaviour(self._store_for(workspace_id), run_id, cancel)


class Env:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory, self.bus, self.logs = factory, EventBus(), LogCapture()
        self.workspace, self.conversation = uuid.uuid7(), uuid.uuid7()
        self.supervisors: list[RunSupervisor] = []

    def store(self, workspace_id: uuid.UUID | None = None) -> RunStore:
        return RunStore(self.factory, workspace_id or self.workspace, self.bus)

    def supervisor(self, behaviour: Behaviour, sleep: Sleep) -> tuple[RunSupervisor, Executor]:
        executor = Executor(self.store, behaviour)
        supervisor = RunSupervisor(
            self.store, executor, factory=self.factory, owner_id="me", sleep=sleep
        )
        self.supervisors.append(supervisor)
        return supervisor, executor

    async def run(self) -> uuid.UUID:
        return await self.store().create_run(self.conversation, {})

    async def lease(self, run_id: uuid.UUID) -> tuple[Any, ...]:
        async with scoped_session(self.factory, self.workspace) as session:
            run = await session.get_one(Run, run_id)
            return run.lease_owner, run.attempt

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
        user = User(display_name="Owner", password_hash="x")  # noqa: S106
        session.add(user)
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


async def wait_cancelled(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
    await cancel.wait()


async def until(check: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(WAIT):
        while not await check():  # each check reads the database, which yields to the run task
            pass


def test_lease_defaults_and_the_default_clock() -> None:
    assert (Settings().lease_seconds, Settings().heartbeat_seconds) == (30, 5)
    assert utc_now().tzinfo is UTC


async def test_submit_rejects_a_run_already_live_here(env: Env) -> None:
    supervisor, _ = env.supervisor(wait_cancelled, park)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    with pytest.raises(LeaseUnavailable, match="already running"):
        await supervisor.submit(env.workspace, run_id)


async def test_submit_raises_run_not_found_for_an_unknown_run(env: Env) -> None:
    supervisor, _ = env.supervisor(wait_cancelled, park)

    with pytest.raises(RunNotFound):
        await supervisor.submit(env.workspace, uuid.uuid7())


async def test_submit_rejects_a_finished_run_without_counting_an_attempt(env: Env) -> None:
    supervisor, _ = env.supervisor(wait_cancelled, park)
    run_id = await env.run()
    await env.store().transition(run_id, RunState.CANCELLED)

    with pytest.raises(LeaseUnavailable, match="finished"):
        await supervisor.submit(env.workspace, run_id)
    assert await env.lease(run_id) == (None, 0)


async def test_cancel_returns_false_without_a_live_task_here(env: Env) -> None:
    supervisor, _ = env.supervisor(wait_cancelled, park)
    run_id = await env.run()

    assert await supervisor.cancel(env.workspace, run_id) is False
    await supervisor.submit(env.workspace, run_id)
    assert await supervisor.cancel(uuid.uuid7(), run_id) is False
    assert await env.store().get_state(run_id) is RunState.RUNNING


async def test_cancel_returns_false_once_the_run_has_finished(env: Env) -> None:
    gate = asyncio.Event()

    async def finish_then_wait(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await store.transition(run_id, RunState.COMPLETED)
        gate.set()
        await asyncio.Event().wait()

    supervisor, _ = env.supervisor(finish_then_wait, park)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)
    async with asyncio.timeout(WAIT):
        await gate.wait()

    assert await supervisor.cancel(env.workspace, run_id) is False


async def test_a_second_cancel_is_accepted_and_the_run_still_ends_cancelled(env: Env) -> None:
    release = asyncio.Event()

    async def ignore_cancel(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await release.wait()

    supervisor, _ = env.supervisor(ignore_cancel, park)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    assert await supervisor.cancel(env.workspace, run_id) is True
    assert await supervisor.cancel(env.workspace, run_id) is True
    release.set()
    await until(lambda: _lease_is(env, run_id, (None, 1)))
    assert await env.store().get_state(run_id) is RunState.CANCELLED


async def test_an_executor_error_fails_the_run_and_releases_the_lease(env: Env) -> None:
    async def crash(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        raise RuntimeError("boom")

    supervisor, _ = env.supervisor(crash, park)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    await until(lambda: _lease_is(env, run_id, (None, 1)))
    assert await env.store().get_state(run_id) is RunState.FAILED
    [line] = env.events("run.executor_failed")
    assert line["run_id"] == str(run_id)


async def test_an_executor_error_in_a_paused_run_keeps_its_state_and_lease(env: Env) -> None:
    async def pause_then_crash(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await store.transition(run_id, RunState.PAUSED)
        raise RuntimeError("boom")

    supervisor, _ = env.supervisor(pause_then_crash, park)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    await until(lambda: _logged(env, "run.executor_failed"))
    await supervisor.shutdown()
    assert await env.store().get_state(run_id) is RunState.PAUSED
    assert await env.lease(run_id) == ("me", 1)


async def test_a_run_deleted_under_its_task_logs_settle_failed(env: Env) -> None:
    async def delete_run(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        async with scoped_session(env.factory, env.workspace, write=True) as session:
            await session.execute(delete(Run).where(Run.id == run_id))

    supervisor, _ = env.supervisor(delete_run, park)
    await supervisor.submit(env.workspace, await env.run())

    await until(lambda: _logged(env, "run.settle_failed"))


async def test_a_heartbeat_database_error_is_logged_and_the_heartbeat_continues(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    extended_twice = asyncio.Event()
    beats = asyncio.Queue[None]()

    async def sleep(seconds: float) -> None:
        await beats.get()

    async def flaky_extend(workspace_id: uuid.UUID, run_id: uuid.UUID) -> bool:
        calls.append("extend")
        if len(calls) == 1:
            raise OperationalError("UPDATE runs", {}, Exception("database is locked"))
        extended_twice.set()
        return True

    supervisor, _ = env.supervisor(wait_cancelled, sleep)
    monkeypatch.setattr(supervisor, "_extend", flaky_extend)
    await supervisor.submit(env.workspace, await env.run())
    beats.put_nowait(None)
    beats.put_nowait(None)

    async with asyncio.timeout(WAIT):
        await extended_twice.wait()
    assert len(env.events("run.heartbeat_failed")) == 1
    assert env.events("run.lease_lost") == []


async def test_recover_skips_a_run_another_owner_took_since_the_scan(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor, _ = env.supervisor(wait_cancelled, park)
    run_id = await env.run()
    await env.store().transition(run_id, RunState.RUNNING)
    taken = {"lease_owner": "other", "lease_expires_at": utc_now() + timedelta(hours=1)}
    async with scoped_session(env.factory, env.workspace, write=True) as session:
        await session.execute(update(Run).where(Run.id == run_id).values(**taken))

    async def stale_scan(now: datetime) -> list[tuple[uuid.UUID, uuid.UUID]]:
        return [(env.workspace, run_id)]

    monkeypatch.setattr(supervisor, "_expired", stale_scan)

    assert await supervisor.recover() == []
    assert await env.lease(run_id) == ("other", 0)


async def test_recover_logs_a_run_it_cannot_resume_and_releases_its_lease(env: Env) -> None:
    supervisor, executor = env.supervisor(wait_cancelled, park)
    run_id = await env.run()
    store = env.store()
    await store.transition(run_id, RunState.RUNNING)
    step_id, _ = await store.start_step(run_id, "model")
    await store.finish_step(step_id, StepState.SUCCEEDED, {})
    async with scoped_session(env.factory, env.workspace, write=True) as session:
        await session.execute(update(Step).where(Step.id == step_id).values(checkpoint={"v": 99}))

    assert await supervisor.recover() == []
    assert [line["run_id"] for line in env.events("run.recover_failed")] == [str(run_id)]
    assert await env.lease(run_id) == (None, 1)
    assert not executor.started.is_set()


async def _lease_is(env: Env, run_id: uuid.UUID, expected: tuple[Any, ...]) -> bool:
    return await env.lease(run_id) == expected


async def _logged(env: Env, name: str) -> bool:
    await asyncio.sleep(0)
    return bool(env.events(name))
