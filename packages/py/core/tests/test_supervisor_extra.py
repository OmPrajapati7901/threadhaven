"""Supervisor branches the P0-13 locked tests do not reach: submit, cancel, shutdown, settle."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC
from pathlib import Path
from typing import Any

import pytest
import structlog
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import LogCapture
from structlog.typing import EventDict

from threadhaven_contracts.events import RunStateChanged
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunNotFound, RunStore
from threadhaven_core.runs.supervisor import (
    LeaseUnavailable,
    RunSupervisor,
    SupervisorClosed,
    utc_now,
)
from threadhaven_core.settings import Settings
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Run, User, Workspace
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[2] / "db"
WAIT = 2

type Behaviour = Callable[[RunStore, uuid.UUID, asyncio.Event], Awaitable[None]]


async def park(seconds: float) -> None:  # the heartbeat stays idle until shutdown
    await asyncio.Event().wait()


async def obey(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
    await cancel.wait()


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

    def supervisor(self, behaviour: Behaviour = obey) -> tuple[RunSupervisor, Executor]:
        executor = Executor(self.store, behaviour)
        supervisor = RunSupervisor(
            self.store, executor, factory=self.factory, owner_id="me", sleep=park
        )
        self.supervisors.append(supervisor)
        return supervisor, executor

    async def run(self, *states: RunState) -> uuid.UUID:
        run_id = await self.store().create_run(self.conversation, {})
        for state in states:
            await self.store().transition(run_id, state)
        return run_id

    async def lease(self, run_id: uuid.UUID) -> tuple[Any, ...]:
        async with scoped_session(self.factory, self.workspace) as session:
            run = await session.get_one(Run, run_id)
            return run.lease_owner, run.attempt

    async def until_released(self, run_id: uuid.UUID) -> None:
        async with asyncio.timeout(WAIT):
            while (await self.lease(run_id))[0] is not None:  # each read yields to the task
                pass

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


async def started(executor: Executor) -> None:
    async with asyncio.timeout(WAIT):
        await executor.started.wait()


def test_lease_defaults_and_the_default_clock() -> None:
    assert (Settings().lease_seconds, Settings().heartbeat_seconds) == (30, 5)
    assert utc_now().tzinfo is UTC


async def test_submit_rejects_a_run_already_live_here(env: Env) -> None:
    supervisor, _ = env.supervisor()
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    with pytest.raises(LeaseUnavailable, match="already running"):
        await supervisor.submit(env.workspace, run_id)


async def test_submit_raises_run_not_found_for_an_unknown_run(env: Env) -> None:
    supervisor, _ = env.supervisor()

    with pytest.raises(RunNotFound):
        await supervisor.submit(env.workspace, uuid.uuid7())


async def test_submit_rejects_a_finished_run_without_counting_an_attempt(env: Env) -> None:
    supervisor, _ = env.supervisor()
    run_id = await env.run(RunState.CANCELLED)

    with pytest.raises(LeaseUnavailable, match="finished"):
        await supervisor.submit(env.workspace, run_id)
    assert await env.lease(run_id) == (None, 0)


async def test_a_cancelling_run_is_finished_without_starting_the_executor(env: Env) -> None:
    supervisor, executor = env.supervisor()
    run_id = await env.run(RunState.RUNNING, RunState.CANCELLING)

    await supervisor.submit(env.workspace, run_id)

    await env.until_released(run_id)
    assert await env.store().get_state(run_id) is RunState.CANCELLED
    assert not executor.started.is_set()


async def test_cancel_returns_false_without_a_live_task_here(env: Env) -> None:
    supervisor, executor = env.supervisor()
    run_id = await env.run()

    assert await supervisor.cancel(env.workspace, run_id) is False
    await supervisor.submit(env.workspace, run_id)
    await started(executor)
    assert await supervisor.cancel(uuid.uuid7(), run_id) is False
    assert await env.store().get_state(run_id) is RunState.RUNNING


async def test_cancel_returns_false_once_the_run_has_finished(env: Env) -> None:
    async def finish_then_hang(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await store.transition(run_id, RunState.COMPLETED)
        await asyncio.Event().wait()

    supervisor, executor = env.supervisor(finish_then_hang)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)
    await started(executor)
    async with asyncio.timeout(WAIT):
        while await env.store().get_state(run_id) is not RunState.COMPLETED:
            pass

    assert await supervisor.cancel(env.workspace, run_id) is False


async def test_cancel_during_start_up_cancels_without_starting_the_executor(env: Env) -> None:
    supervisor, executor = env.supervisor()
    run_id = await env.run()

    await supervisor.submit(env.workspace, run_id)
    assert await supervisor.cancel(env.workspace, run_id) is True  # the task has not run yet

    await env.until_released(run_id)
    assert await env.store().get_state(run_id) is RunState.CANCELLED
    assert not executor.started.is_set()


async def test_a_second_cancel_is_accepted_and_the_run_still_ends_cancelled(env: Env) -> None:
    release = asyncio.Event()

    async def ignore_cancel(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await release.wait()

    supervisor, executor = env.supervisor(ignore_cancel)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)
    await started(executor)

    assert await supervisor.cancel(env.workspace, run_id) is True
    assert await supervisor.cancel(env.workspace, run_id) is True
    release.set()
    await env.until_released(run_id)
    assert await env.store().get_state(run_id) is RunState.CANCELLED


async def test_shutdown_stops_a_task_still_starting_and_refuses_new_work(env: Env) -> None:
    supervisor, executor = env.supervisor()
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    await supervisor.shutdown()  # before the task ran its first step

    assert not executor.started.is_set()
    assert await env.store().get_state(run_id) is RunState.QUEUED
    with pytest.raises(SupervisorClosed):
        await supervisor.submit(env.workspace, await env.run())
    assert await supervisor.recover() == []


async def test_an_executor_error_fails_the_run_and_releases_the_lease(env: Env) -> None:
    async def crash(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        raise RuntimeError("boom")

    supervisor, _ = env.supervisor(crash)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    await env.until_released(run_id)
    assert await env.store().get_state(run_id) is RunState.FAILED
    assert [line["run_id"] for line in env.events("run.executor_failed")] == [str(run_id)]


async def test_an_executor_returning_a_running_run_fails_it(env: Env) -> None:
    async def give_up(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        return None

    supervisor, _ = env.supervisor(give_up)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    await env.until_released(run_id)
    history = await env.store().events_after(run_id, 0)
    changes = [e for e in history if isinstance(e, RunStateChanged)]
    assert (changes[-1].to_state, changes[-1].reason) == (RunState.FAILED, "executor_incomplete")


@pytest.mark.parametrize("state", [RunState.WAITING_APPROVAL, RunState.PAUSED])
async def test_a_run_left_waiting_for_a_person_releases_its_lease(
    env: Env, state: RunState
) -> None:
    async def wait_for_person(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
        await store.transition(run_id, state)
        if state is RunState.PAUSED:
            raise RuntimeError("an error after pausing changes nothing")

    supervisor, _ = env.supervisor(wait_for_person)
    run_id = await env.run()
    await supervisor.submit(env.workspace, run_id)

    await env.until_released(run_id)
    assert await env.store().get_state(run_id) is state
    assert [line["state"] for line in env.events("run.lease_released_waiting")] == [state.value]


async def test_recover_finishes_a_cancelling_run_without_the_executor(env: Env) -> None:
    supervisor, executor = env.supervisor()
    run_id = await env.run(RunState.RUNNING, RunState.CANCELLING)

    assert await supervisor.recover() == []

    async with asyncio.timeout(WAIT):
        while await env.store().get_state(run_id) is not RunState.CANCELLED:
            pass
    assert await env.lease(run_id) == (None, 1)
    assert not executor.started.is_set()
