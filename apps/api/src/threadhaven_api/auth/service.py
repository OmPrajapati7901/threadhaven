"""Owner setup, password login with lockout, and DB-backed sessions.

Every unit of work that reads then writes opens with begin_write and commits. Password hashing
runs in a worker thread and never while a write transaction is open. Callers pass `now` (from
the app clock) so tests drive time without waiting.
"""

import asyncio
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NoReturn

import structlog
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_contracts.auth import Me
from threadhaven_db.models import AuthSession, User, Workspace
from threadhaven_db.scoping import begin_write

MAX_FAILED_LOGINS = 10
LOCK_DURATION = timedelta(minutes=15)
WORKSPACE_NAME = "Personal"

_HASHER = PasswordHasher()
_log = structlog.get_logger()


class SetupAlreadyDoneError(Exception):
    """The owner account exists; setup is closed."""


class InvalidCredentialsError(Exception):
    """The password did not match (or no owner exists)."""


class LockedError(Exception):
    """Too many failed logins; `retry_after` is the seconds until the lock ends."""

    def __init__(self, retry_after: int) -> None:
        super().__init__("login locked")
        self.retry_after = retry_after


@dataclass(frozen=True)
class SessionIdentity:
    user_id: uuid.UUID
    workspace_id: uuid.UUID


@dataclass(frozen=True)
class IssuedSession:
    """A new session: the raw token goes only into the cookie, never into the database."""

    me: Me
    token: str


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _retry_after(locked_until: datetime, now: datetime) -> int:
    return max(1, int((locked_until - now).total_seconds() + 0.999))


def _new_session(user_id: uuid.UUID, now: datetime, session_days: int) -> tuple[AuthSession, str]:
    token = secrets.token_urlsafe(32)
    row = AuthSession(
        user_id=user_id,
        token_hash=hash_token(token),
        created_at=now,
        expires_at=now + timedelta(days=session_days),
        last_seen_at=now,
    )
    return row, token


async def has_owner(db: AsyncSession) -> bool:
    count = (await db.execute(select(func.count()).select_from(User))).scalar_one()
    return count > 0


async def _hash_password(limit: asyncio.Semaphore, password: str) -> str:
    async with limit:
        return await asyncio.to_thread(_HASHER.hash, password)


async def setup_owner(
    db: AsyncSession,
    *,
    display_name: str,
    password: str,
    now: datetime,
    session_days: int,
    hash_limit: asyncio.Semaphore,
) -> IssuedSession:
    """Create the owner, the "Personal" workspace and a first session; 409 if one exists.

    A cheap read rejects a second setup before any hashing; the recheck inside the write
    transaction closes the race between two concurrent setups.
    """
    if await has_owner(db):
        await db.rollback()
        raise SetupAlreadyDoneError
    await db.rollback()
    password_hash = await _hash_password(hash_limit, password)
    await begin_write(db)
    if await has_owner(db):
        await db.rollback()
        raise SetupAlreadyDoneError
    user = User(display_name=display_name, password_hash=password_hash)
    db.add(user)
    await db.flush()
    workspace = Workspace(owner_user_id=user.id, name=WORKSPACE_NAME)
    db.add(workspace)
    row, token = _new_session(user.id, now, session_days)
    db.add(row)
    await db.commit()
    _log.info("auth.setup", user_id=str(user.id))
    return IssuedSession(
        Me(user_id=user.id, workspace_id=workspace.id, display_name=display_name), token
    )


@dataclass(frozen=True)
class _OwnerSnapshot:
    id: uuid.UUID
    password_hash: str
    locked_until: datetime | None


async def _read_owner(db: AsyncSession) -> _OwnerSnapshot | None:
    user = (await db.execute(select(User).order_by(User.created_at).limit(1))).scalar_one_or_none()
    snapshot = (
        None if user is None else _OwnerSnapshot(user.id, user.password_hash, user.locked_until)
    )
    await db.rollback()  # release the read transaction before hashing
    return snapshot


async def _password_matches(limit: asyncio.Semaphore, password_hash: str, password: str) -> bool:
    try:
        async with limit:
            return await asyncio.to_thread(_HASHER.verify, password_hash, password)
    except VerificationError, InvalidHashError:
        return False


async def verify_login(
    db: AsyncSession,
    *,
    password: str,
    now: datetime,
    session_days: int,
    hash_limit: asyncio.Semaphore,
) -> IssuedSession:
    """Check the password; record the outcome and lock after ten failures in a row."""
    snapshot = await _read_owner(db)
    if snapshot is None:
        raise InvalidCredentialsError
    if snapshot.locked_until is not None and snapshot.locked_until > now:
        raise LockedError(_retry_after(snapshot.locked_until, now))
    matches = await _password_matches(hash_limit, snapshot.password_hash, password)
    return await _record_outcome(db, snapshot.id, matches, now, session_days)


async def _record_outcome(
    db: AsyncSession, user_id: uuid.UUID, matches: bool, now: datetime, session_days: int
) -> IssuedSession:
    await begin_write(db)
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one()
    if user.locked_until is not None:
        if user.locked_until > now:
            await db.rollback()
            raise LockedError(_retry_after(user.locked_until, now))
        user.failed_logins = 0  # the lock ran out: start counting again
        user.locked_until = None
    if not matches:
        await _record_failure(db, user, now)
    user.failed_logins = 0
    user.locked_until = None
    workspace_id = (
        await db.execute(select(Workspace.id).where(Workspace.owner_user_id == user.id))
    ).scalar_one()
    row, token = _new_session(user.id, now, session_days)
    db.add(row)
    await db.commit()
    _log.info("auth.login", user_id=str(user_id))
    return IssuedSession(
        Me(user_id=user_id, workspace_id=workspace_id, display_name=user.display_name), token
    )


async def _record_failure(db: AsyncSession, user: User, now: datetime) -> NoReturn:
    user.failed_logins += 1
    locked = user.failed_logins >= MAX_FAILED_LOGINS
    if locked:
        user.locked_until = now + LOCK_DURATION
    user_id = str(user.id)
    failed = user.failed_logins
    await db.commit()
    _log.warning("auth.login_failed", user_id=user_id, failed_logins=failed, locked=locked)
    if locked:
        raise LockedError(int(LOCK_DURATION.total_seconds()))
    raise InvalidCredentialsError


async def delete_session(db: AsyncSession, token: str) -> None:
    await begin_write(db)
    await db.execute(delete(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    await db.commit()


async def resolve_session(db: AsyncSession, token: str, now: datetime) -> SessionIdentity | None:
    """Return the identity for a live token and touch last_seen_at; None if unknown or expired.

    An expired row is deleted. The unit of work commits, so `db` holds no transaction afterwards.
    """
    await begin_write(db)
    row = (
        await db.execute(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    ).scalar_one_or_none()
    if row is None:
        await db.rollback()
        return None
    if row.expires_at <= now:
        await db.delete(row)
        await db.commit()
        return None
    row.last_seen_at = now
    workspace_id = (
        await db.execute(select(Workspace.id).where(Workspace.owner_user_id == row.user_id))
    ).scalar_one()
    identity = SessionIdentity(user_id=row.user_id, workspace_id=workspace_id)
    await db.commit()
    return identity
