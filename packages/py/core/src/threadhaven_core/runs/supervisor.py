"""The run supervisor: one asyncio task per run, holding a database lease that a heartbeat extends.

Lease rules (P0-13, ADR-0004):
- Acquire with one UPDATE that succeeds only when nobody holds a live lease; it bumps `attempt`.
- Only the owner extends the lease. An extend that matches no row means another owner took it:
  the task is cancelled before its next write and `run.lease_lost` is logged.
- A terminal state releases the lease. `shutdown()` leaves leases to expire on their own.
- `recover()` re-acquires expired leases of unfinished runs and resumes each from its last
  checkpoint, skipping runs whose task is still live here.

Lease sessions are short and never span a call into RunStore or the executor.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast

import structlog
from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.runs import RunState
from threadhaven_core.interfaces.executor import RunExecutor
from threadhaven_core.runs.states import ALLOWED, TERMINAL
from threadhaven_core.runs.store import Checkpoint, RunNotFound, RunStore, UnsupportedCheckpoint
from threadhaven_db.models import Run
from threadhaven_db.scoping import ALLOW_UNSCOPED_OPTION, scoped_session

# Unfinished states a crashed or slept owner can leave behind (queued runs wait for submit()).
# M3 resumes waiting_approval runs only once their approval has a decision (ADR-0004).
RECOVERABLE: Final = (RunState.RUNNING, RunState.PAUSED, RunState.WAITING_APPROVAL)

log = structlog.get_logger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


class LeaseUnavailable(RuntimeError):
    """Raised by submit() when the run's lease is live elsewhere, its task is already live here,
    or the run has finished."""


@dataclass(frozen=True)
class _LiveRun:
    workspace_id: uuid.UUID
    task: asyncio.Task[None]
    cancel: asyncio.Event


class RunSupervisor:
    def __init__(
        self,
        store_for: Callable[[uuid.UUID], RunStore],
        executor: RunExecutor,
        *,
        factory: async_sessionmaker[AsyncSession],
        owner_id: str,
        lease_seconds: int = 30,
        heartbeat_seconds: int = 5,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store_for = store_for
        self._executor = executor
        self._factory = factory
        self._owner_id = owner_id
        self._lease = timedelta(seconds=lease_seconds)
        self._heartbeat_seconds = heartbeat_seconds
        self._clock = clock
        self._sleep = sleep
        self._live: dict[uuid.UUID, _LiveRun] = {}

    async def submit(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> None:
        """Take the run's lease and start its task. Raises LeaseUnavailable or RunNotFound."""
        if run_id in self._live:
            raise LeaseUnavailable(f"run {run_id} is already running in this supervisor")
        attempt = await self._acquire(workspace_id, run_id)
        if attempt is None:
            raise LeaseUnavailable(f"run {run_id} has finished or another owner holds its lease")
        await self._start(workspace_id, run_id, attempt)

    async def cancel(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> bool:
        """Move a run live here to `cancelling` and signal its executor; the task's end moves
        it to `cancelled`. Returns False when no task for the run is live in this supervisor."""
        live = self._live.get(run_id)
        if live is None or live.workspace_id != workspace_id:
            return False
        store = self._store_for(workspace_id)
        state = await store.get_state(run_id)
        if state is not RunState.CANCELLING:
            if RunState.CANCELLING not in ALLOWED[state]:
                return False
            await store.transition(run_id, RunState.CANCELLING, reason="cancel requested")
        live.cancel.set()
        return True

    async def recover(self) -> list[uuid.UUID]:
        """Re-acquire expired leases of unfinished runs and resume each; returns their ids."""
        resumed: list[uuid.UUID] = []
        for workspace_id, run_id in await self._expired(self._clock()):
            if run_id in self._live:
                continue
            try:
                attempt = await self._acquire(workspace_id, run_id)
                if attempt is None:
                    continue  # another owner took it since the scan
                await self._start(workspace_id, run_id, attempt)
            except RunNotFound, UnsupportedCheckpoint, SQLAlchemyError:
                log.exception("run.recover_failed", run_id=str(run_id))
                continue
            log.info("run.resumed", run_id=str(run_id), attempt=attempt)
            resumed.append(run_id)
        return resumed

    async def shutdown(self) -> None:
        """Cancel every live task and wait for them; their leases expire on their own."""
        tasks = [live.task for live in self._live.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._live.clear()

    # -- run tasks --

    async def _start(self, workspace_id: uuid.UUID, run_id: uuid.UUID, attempt: int) -> None:
        log.info("run.lease_acquired", run_id=str(run_id), attempt=attempt, owner=self._owner_id)
        store = self._store_for(workspace_id)
        try:
            if await store.get_state(run_id) is RunState.QUEUED:
                await store.transition(run_id, RunState.RUNNING, reason="lease acquired")
            resume = await store.last_checkpoint(run_id)
        except BaseException:
            await self._release(workspace_id, run_id)
            raise
        cancel = asyncio.Event()
        task = asyncio.create_task(self._run(workspace_id, run_id, attempt, resume, cancel))
        self._live[run_id] = _LiveRun(workspace_id, task, cancel)
        task.add_done_callback(lambda done: self._forget(run_id, done))

    def _forget(self, run_id: uuid.UUID, task: asyncio.Task[None]) -> None:
        live = self._live.get(run_id)
        if live is not None and live.task is task:
            del self._live[run_id]

    async def _run(
        self,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        attempt: int,
        resume: Checkpoint | None,
        cancel: asyncio.Event,
    ) -> None:
        # Every log line written in this task (the executor's too) carries run_id and attempt.
        with structlog.contextvars.bound_contextvars(run_id=str(run_id), attempt=attempt):
            run_task = asyncio.current_task()
            assert run_task is not None  # noqa: S101 (always inside a task)
            heartbeat = asyncio.create_task(self._heartbeat(workspace_id, run_id, run_task))
            try:
                failed = await self._execute(workspace_id, run_id, resume, cancel)
            finally:
                heartbeat.cancel()
            await self._settle(workspace_id, run_id, failed=failed)

    async def _execute(
        self,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        resume: Checkpoint | None,
        cancel: asyncio.Event,
    ) -> bool:
        """Run the executor; return True when it raised (a cancelled task re-raises instead)."""
        try:
            await self._executor.execute(workspace_id, run_id, resume=resume, cancel=cancel)
        except Exception:
            log.exception("run.executor_failed")
            return True
        return False

    async def _settle(self, workspace_id: uuid.UUID, run_id: uuid.UUID, *, failed: bool) -> None:
        """Finish a cancel or a crashed executor, then release the lease of a terminal run."""
        store = self._store_for(workspace_id)
        try:
            state = await store.get_state(run_id)
            if state is RunState.CANCELLING:
                state = (await store.transition(run_id, RunState.CANCELLED)).to_state
            elif failed and RunState.FAILED in ALLOWED[state]:
                changed = await store.transition(run_id, RunState.FAILED, reason="executor_error")
                state = changed.to_state
            if state in TERMINAL:
                await self._release(workspace_id, run_id)
        except RunNotFound, SQLAlchemyError:
            log.exception("run.settle_failed")

    async def _heartbeat(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, run_task: asyncio.Task[Any]
    ) -> None:
        while True:
            await self._sleep(self._heartbeat_seconds)
            try:
                extended = await self._extend(workspace_id, run_id)
            except SQLAlchemyError:
                log.exception("run.heartbeat_failed")
                continue
            if not extended:
                log.warning("run.lease_lost", owner=self._owner_id)
                run_task.cancel()
                return

    # -- lease queries: one short write session each --

    async def _acquire(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> int | None:
        """Take the lease if nobody holds a live one; return the new attempt, or None."""
        now = self._clock()
        statement = (
            update(Run)
            .where(
                Run.id == run_id,
                Run.state.not_in(TERMINAL),
                or_(Run.lease_owner.is_(None), Run.lease_expires_at < now),
            )
            .values(
                lease_owner=self._owner_id,
                lease_expires_at=now + self._lease,
                attempt=Run.attempt + 1,
            )
            .returning(Run.attempt)
            .execution_options(synchronize_session=False)
        )
        async with scoped_session(self._factory, workspace_id, write=True) as session:
            attempt = (await session.execute(statement)).scalar_one_or_none()
            if attempt is None and await session.get(Run, run_id) is None:
                raise RunNotFound(f"run {run_id} not found")
        return attempt

    async def _extend(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> bool:
        """Extend our lease; False when another owner holds it now."""
        statement = (
            update(Run)
            .where(Run.id == run_id, Run.lease_owner == self._owner_id)
            .values(lease_expires_at=self._clock() + self._lease)
            .execution_options(synchronize_session=False)
        )
        async with scoped_session(self._factory, workspace_id, write=True) as session:
            result = cast(CursorResult[Any], await session.execute(statement))
            return result.rowcount == 1

    async def _release(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> None:
        statement = (
            update(Run)
            .where(Run.id == run_id, Run.lease_owner == self._owner_id)
            .values(lease_owner=None, lease_expires_at=None)
            .execution_options(synchronize_session=False)
        )
        async with scoped_session(self._factory, workspace_id, write=True) as session:
            await session.execute(statement)

    async def _expired(self, now: datetime) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """(workspace_id, run_id) of unfinished runs with no live lease, across workspaces."""
        statement = (
            select(Run.workspace_id, Run.id)
            .where(
                Run.state.in_(RECOVERABLE),
                or_(Run.lease_owner.is_(None), Run.lease_expires_at < now),
            )
            .order_by(Run.created_at)
            .execution_options(**{ALLOW_UNSCOPED_OPTION: True})
        )
        async with self._factory() as session:
            rows = (await session.execute(statement)).all()
        return [(row.workspace_id, row.id) for row in rows]
