"""FastAPI database dependency."""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a plain session with no workspace yet; close it after the response.

    The current_user dependency (P0-07) sets session.info["workspace_id"]. A route that writes
    calls `await begin_write(db)` before its first statement and commits.
    """
    async with request.app.state.sessionmaker() as session:
        yield session
