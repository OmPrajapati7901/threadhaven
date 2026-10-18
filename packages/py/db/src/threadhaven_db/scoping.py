"""Workspace scoping: every ORM statement on a WorkspaceOwned table is filtered to the session's
workspace, and one run without a workspace fails instead of returning other data."""

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Final

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from threadhaven_db.base import WorkspaceOwned
from threadhaven_db.engine import WRITE

WORKSPACE_KEY: Final = "workspace_id"
ALLOW_UNSCOPED_OPTION: Final = "allow_unscoped"


class UnscopedQueryError(RuntimeError):
    """Raised when an ORM statement touches a WorkspaceOwned table without a workspace."""


def _touches_owned_table(state: ORMExecuteState) -> bool:
    return any(issubclass(mapper.class_, WorkspaceOwned) for mapper in state.all_mappers)


def _guard(state: ORMExecuteState) -> None:
    is_filtered_kind = state.is_select or state.is_update or state.is_delete
    if not is_filtered_kind or not _touches_owned_table(state):
        return
    workspace_id: uuid.UUID | None = state.session.info.get(WORKSPACE_KEY)
    if workspace_id is None:
        if state.execution_options.get(ALLOW_UNSCOPED_OPTION) is True:
            return
        raise UnscopedQueryError(
            "statement touches a workspace-owned table but the session has no workspace; "
            "use scoped_session() or pass execution_options(allow_unscoped=True)"
        )
    state.statement = state.statement.options(
        with_loader_criteria(
            WorkspaceOwned,
            lambda cls: cls.workspace_id == workspace_id,
            include_aliases=True,
        )
    )


def install_workspace_guard() -> None:
    """Register one do_orm_execute listener on sqlalchemy.orm.Session (idempotent)."""
    if not event.contains(Session, "do_orm_execute", _guard):
        event.listen(Session, "do_orm_execute", _guard)


async def begin_write(session: AsyncSession) -> None:
    """Start the session's transaction with BEGIN IMMEDIATE (the WRITE execution options).

    Call it before the session's first statement in any unit of work that writes.
    """
    if session.in_transaction():
        raise RuntimeError("begin_write must run before the session's first statement")
    await session.connection(execution_options=WRITE)


@asynccontextmanager
async def scoped_session(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID, *, write: bool = False
) -> AsyncGenerator[AsyncSession]:
    """Open a session for one workspace; commit on success, roll back on error.

    Every unit of work that writes passes write=True; reads keep the default.
    """
    async with factory() as session:
        session.info[WORKSPACE_KEY] = workspace_id
        try:
            if write:
                await begin_write(session)
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
