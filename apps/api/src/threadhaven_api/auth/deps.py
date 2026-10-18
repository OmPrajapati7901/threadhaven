"""Authentication dependency: resolve the session cookie into a workspace-scoped context."""

import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_api.auth.service import resolve_session
from threadhaven_api.db import get_db

COOKIE_NAME = "th_session"


@dataclass(frozen=True)
class AuthContext:
    user_id: uuid.UUID
    workspace_id: uuid.UUID


def unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Not authenticated")


async def current_user(request: Request, db: AsyncSession = Depends(get_db)) -> AuthContext:  # noqa: B008
    """Validate the th_session cookie in its own short write session, then scope `db`.

    The lookup, expiry cleanup and last_seen_at update commit before this returns, so the request
    session holds no transaction (a long response such as an SSE stream never holds a lock).
    """
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise unauthorized()
    async with request.app.state.sessionmaker() as auth_db:
        identity = await resolve_session(auth_db, token, request.app.state.clock())
    if identity is None:
        raise unauthorized()
    db.info["workspace_id"] = identity.workspace_id
    return AuthContext(user_id=identity.user_id, workspace_id=identity.workspace_id)
