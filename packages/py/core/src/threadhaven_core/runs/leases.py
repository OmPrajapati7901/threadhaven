"""Lease queries for the run supervisor: one short write session each.

Every `now` is read from the injected clock after the session's BEGIN IMMEDIATE, so a writer
that waited on the database lock never stamps a lease with a time from before the wait.
"""

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final, cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.states import TERMINAL
from threadhaven_core.runs.store import RunNotFound
from threadhaven_db.models import Run
from threadhaven_db.scoping import ALLOW_UNSCOPED_OPTION, scoped_session

# Unfinished states a crashed or slept owner can leave behind (queued runs wait for submit()).
# M3 resumes waiting_approval runs only once their approval has a decision (ADR-0004).
RECOVERABLE: Final = (
    RunState.RUNNING,
    RunState.PAUSED,
    RunState.WAITING_APPROVAL,
    RunState.CANCELLING,
)


class Leases:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        owner_id: str,
        lease: timedelta,
        clock: Callable[[], datetime],
    ) -> None:
        self._factory = factory
        self._owner_id = owner_id
        self._lease = lease
        self._clock = clock

    async def acquire(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID
    ) -> tuple[int, datetime] | None:
        """Take the lease if nobody holds a live one: (new attempt, expiry), or None.

        Raises RunNotFound for a run that does not exist in the workspace."""
        async with scoped_session(self._factory, workspace_id, write=True) as session:
            now = self._clock()
            expires = now + self._lease
            statement = (
                update(Run)
                .where(
                    Run.id == run_id,
                    Run.state.not_in(TERMINAL),
                    or_(Run.lease_owner.is_(None), Run.lease_expires_at < now),
                )
                .values(
                    lease_owner=self._owner_id, lease_expires_at=expires, attempt=Run.attempt + 1
                )
                .returning(Run.attempt)
                .execution_options(synchronize_session=False)
            )
            attempt = (await session.execute(statement)).scalar_one_or_none()
            if attempt is None and await session.get(Run, run_id) is None:
                raise RunNotFound(f"run {run_id} not found")
        return None if attempt is None else (attempt, expires)

    async def extend(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> datetime | None:
        """Extend our lease: the new expiry, or None when another owner holds it now."""
        async with scoped_session(self._factory, workspace_id, write=True) as session:
            expires = self._clock() + self._lease
            statement = (
                update(Run)
                .where(Run.id == run_id, Run.lease_owner == self._owner_id)
                .values(lease_expires_at=expires)
                .execution_options(synchronize_session=False)
            )
            result = cast(CursorResult[Any], await session.execute(statement))
            return expires if result.rowcount == 1 else None

    async def release(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> None:
        """Clear the lease if we still hold it."""
        statement = (
            update(Run)
            .where(Run.id == run_id, Run.lease_owner == self._owner_id)
            .values(lease_owner=None, lease_expires_at=None)
            .execution_options(synchronize_session=False)
        )
        async with scoped_session(self._factory, workspace_id, write=True) as session:
            await session.execute(statement)

    async def expired(self) -> list[tuple[uuid.UUID, uuid.UUID, RunState]]:
        """(workspace_id, run_id, state) of unfinished runs with no live lease, all workspaces."""
        async with self._factory() as session:
            now = self._clock()
            statement = (
                select(Run.workspace_id, Run.id, Run.state)
                .where(
                    Run.state.in_(RECOVERABLE),
                    or_(Run.lease_owner.is_(None), Run.lease_expires_at < now),
                )
                .order_by(Run.created_at)
                .execution_options(**{ALLOW_UNSCOPED_OPTION: True})
            )
            rows = (await session.execute(statement)).all()
        return [(row.workspace_id, row.id, row.state) for row in rows]
