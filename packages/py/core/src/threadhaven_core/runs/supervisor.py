"""The run supervisor: one asyncio task per run, holding a database lease that a heartbeat extends.

Lease rules (P0-13, ADR-0004):
- Acquire with one UPDATE that succeeds only when nobody holds a live lease; it bumps `attempt`.
- Only the owner extends the lease. An extend that matches no row, or a run of failed extends
  that outlives the last confirmed expiry, means the lease is lost: the task is cancelled and
  `run.lease_lost` is logged. The supervisor's own state writes are fenced on ownership
  (`RunStore.transition_as`), so a stale owner never writes.
- A terminal state releases the lease, and so does a run that stops to wait for a person
  (waiting_approval, paused, needs_attention). `shutdown()` leaves other leases to expire.
- `recover()` re-acquires expired leases of unfinished runs and resumes each (the executor
  continues from its own stored state),
  skipping runs whose task is still live here; a `cancelling` run is finished as
  `cancelled` without starting the executor.

Lease sessions are short and never span a call into RunStore or the executor.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.runs import RunState
from threadhaven_core.interfaces.executor import RunExecutor, UnsupportedCheckpoint
from threadhaven_core.runs.leases import Leases
from threadhaven_core.runs.states import ALLOWED, TERMINAL, InvalidTransition, failure_error
from threadhaven_core.runs.store import RunStore

log = structlog.get_logger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


class LeaseUnavailable(RuntimeError):
    """Raised by submit() when the run's lease is live elsewhere, its task is already live here,
    or the run has finished."""


class SupervisorClosed(RuntimeError):
    """Raised by submit() after shutdown()."""


@dataclass
class _LiveRun:
    workspace_id: uuid.UUID
    attempt: int
    lease_until: datetime  # the last expiry the database confirmed
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    lease_lost: bool = False
    task: asyncio.Task[None] = field(init=False)
    escalation: asyncio.Task[None] | None = None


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
        cancel_grace_seconds: float = 2,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store_for = store_for
        self._executor = executor
        self._owner_id = owner_id
        self._leases = Leases(factory, owner_id, timedelta(seconds=lease_seconds), clock)
        self._heartbeat_seconds = heartbeat_seconds
        self._cancel_grace = cancel_grace_seconds
        self._clock = clock
        self._sleep = sleep
        self._live: dict[uuid.UUID, _LiveRun] = {}
        self._closed = False

    async def submit(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> None:
        """Take the run's lease and start its task. Raises LeaseUnavailable, RunNotFound or
        SupervisorClosed."""
        if self._closed:
            raise SupervisorClosed("the supervisor is shut down")
        if run_id in self._live:
            raise LeaseUnavailable(f"run {run_id} is already running in this supervisor")
        lease = await self._leases.acquire(workspace_id, run_id)
        if lease is None:
            raise LeaseUnavailable(f"run {run_id} has finished or another owner holds its lease")
        self._launch(workspace_id, run_id, *lease)

    async def cancel(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> bool:
        """Move a run live here to `cancelling` and signal its executor; the task's end moves
        it to `cancelled`, and a task still alive after the grace period is cancelled. Returns
        False when no task for the run is live here or the run has already finished."""
        live = self._live.get(run_id)
        if live is None or live.workspace_id != workspace_id or live.task.done():
            return False
        state = await self._store_for(workspace_id).get_state(run_id)
        if state not in (RunState.QUEUED, RunState.CANCELLING):  # queued: still starting up
            try:
                if not await self._fenced(run_id, live, RunState.CANCELLING, "cancel requested"):
                    return False
            except InvalidTransition:
                return False  # the run finished meanwhile
        live.cancel.set()
        if live.escalation is None:
            live.escalation = asyncio.create_task(self._escalate(run_id, live))
        return True

    async def recover(self) -> list[uuid.UUID]:
        """Re-acquire expired leases of unfinished runs and resume each; returns their ids."""
        resumed: list[uuid.UUID] = []
        for workspace_id, run_id, state in await self._leases.expired():
            if self._closed:
                break
            if run_id in self._live:
                continue
            lease = await self._try_acquire(workspace_id, run_id)
            if lease is None:
                continue
            if state is not RunState.CANCELLING:
                log.info("run.resumed", run_id=str(run_id), attempt=lease[0])
                resumed.append(run_id)
            self._launch(workspace_id, run_id, *lease)
        return resumed

    async def shutdown(self) -> None:
        """Stop accepting work, cancel every live task and wait for them."""
        self._closed = True
        lives = list(self._live.values())
        tasks = [live.task for live in lives]
        tasks += [live.escalation for live in lives if live.escalation is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._live.clear()

    # -- run tasks --

    async def _try_acquire(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID
    ) -> tuple[int, datetime] | None:
        try:
            return await self._leases.acquire(workspace_id, run_id)
        except Exception:
            log.exception("run.recover_failed", run_id=str(run_id))
            return None

    def _launch(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, attempt: int, expires: datetime
    ) -> None:
        """Register the run and start its task, with no await after the lease was taken."""
        log.info("run.lease_acquired", run_id=str(run_id), attempt=attempt, owner=self._owner_id)
        live = _LiveRun(workspace_id, attempt, expires)
        live.task = asyncio.create_task(self._run(run_id, live))
        self._live[run_id] = live
        live.task.add_done_callback(lambda _: self._forget(run_id, live))

    def _forget(self, run_id: uuid.UUID, live: _LiveRun) -> None:
        # _run handles every error itself (run.start_failed, run.settle_failed), so the task
        # ends either normally or cancelled; nothing is left to retrieve here.
        if self._live.get(run_id) is live:
            del self._live[run_id]
        if live.escalation is not None:
            live.escalation.cancel()

    async def _run(self, run_id: uuid.UUID, live: _LiveRun) -> None:
        # Every log line written in this task (the executor's too) carries run_id and attempt.
        with structlog.contextvars.bound_contextvars(run_id=str(run_id), attempt=live.attempt):
            heartbeat = asyncio.create_task(self._heartbeat(run_id, live))
            try:
                failure = await self._drive(run_id, live)
            except asyncio.CancelledError:
                await self._wind_down(heartbeat, run_id, live, None, cancelled=True)
                raise
            except Exception:  # e.g. the run vanished or the database failed during start-up
                log.exception("run.start_failed")
                failure = "start_error"
            await self._wind_down(heartbeat, run_id, live, failure, cancelled=False)

    async def _drive(self, run_id: uuid.UUID, live: _LiveRun) -> str | None:
        """Start the run up and execute it; return a failure reason, or None."""
        store = self._store_for(live.workspace_id)
        state = await store.get_state(run_id)
        if state is RunState.CANCELLING:
            return None  # never start the executor; _settle finishes the cancel
        if state is RunState.QUEUED:
            target = RunState.CANCELLED if live.cancel.is_set() else RunState.RUNNING
            if not await self._fenced(run_id, live, target, "lease acquired"):
                return None
            if target is RunState.CANCELLED:
                return None
        if live.cancel.is_set():
            return None
        try:
            await self._executor.execute(live.workspace_id, run_id, cancel=live.cancel)
        except UnsupportedCheckpoint:
            log.exception("run.resume_failed")
            return "unsupported_checkpoint"
        except Exception:
            log.exception("run.executor_failed")
            return "executor_error"
        return None

    async def _wind_down(
        self,
        heartbeat: asyncio.Task[None],
        run_id: uuid.UUID,
        live: _LiveRun,
        failure: str | None,
        *,
        cancelled: bool,
    ) -> None:
        heartbeat.cancel()
        await asyncio.wait([heartbeat])
        if live.lease_lost:
            return  # another owner has the run: write nothing
        try:
            await self._settle(run_id, live, failure, cancelled=cancelled)
        except Exception:
            log.exception("run.settle_failed")
            try:
                await self._leases.release(live.workspace_id, run_id)
            except Exception:
                log.exception("run.release_failed")

    async def _settle(
        self, run_id: uuid.UUID, live: _LiveRun, failure: str | None, *, cancelled: bool
    ) -> None:
        """Finish a cancel or an unfinished run, and release the lease when nobody runs it."""
        state = await self._store_for(live.workspace_id).get_state(run_id)
        if state in TERMINAL:
            await self._leases.release(live.workspace_id, run_id)
        elif state is RunState.CANCELLING:
            await self._fenced(run_id, live, RunState.CANCELLED, "cancelled")
        elif cancelled:
            return  # shutdown: the lease expires and recover() resumes the run
        elif live.cancel.is_set() and RunState.CANCELLING in ALLOWED[state]:
            if await self._fenced(run_id, live, RunState.CANCELLING, "cancel requested"):
                await self._fenced(run_id, live, RunState.CANCELLED, "cancelled")
        elif state is RunState.RUNNING:
            reason = failure or "executor_incomplete"
            await self._fenced(run_id, live, RunState.FAILED, reason, failure_error(reason))
        else:  # waiting_approval, paused or needs_attention: a person acts next (ADR-0004)
            await self._leases.release(live.workspace_id, run_id)
            log.info("run.lease_released_waiting", state=state.value)

    async def _fenced(
        self,
        run_id: uuid.UUID,
        live: _LiveRun,
        target: RunState,
        reason: str,
        error: dict[str, Any] | None = None,
    ) -> bool:
        """Transition only while we hold the lease; on False the lease is lost."""
        store = self._store_for(live.workspace_id)
        if await store.transition_as(run_id, target, self._owner_id, reason, error) is not None:
            return True
        if not live.lease_lost:
            live.lease_lost = True
            log.warning("run.lease_lost", run_id=str(run_id), reason="write_fenced")
        return False

    async def _heartbeat(self, run_id: uuid.UUID, live: _LiveRun) -> None:
        while True:
            await self._sleep(self._heartbeat_seconds)
            try:
                expires = await self._leases.extend(live.workspace_id, run_id)
            except Exception:
                log.exception("run.heartbeat_failed")
                if self._clock() < live.lease_until:
                    continue  # the last confirmed lease still covers us
                expires = None
            if expires is None:
                live.lease_lost = True
                log.warning("run.lease_lost", owner=self._owner_id)
                live.task.cancel()
                return
            live.lease_until = expires

    async def _escalate(self, run_id: uuid.UUID, live: _LiveRun) -> None:
        await self._sleep(self._cancel_grace)
        if not live.task.done():
            log.warning("run.cancel_escalated", run_id=str(run_id))
            live.task.cancel()
