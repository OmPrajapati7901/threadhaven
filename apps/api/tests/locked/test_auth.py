"""Locked tests for P0-07: single-user setup, login, sessions and lockout."""

import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_api.auth.deps import AuthContext, current_user
from threadhaven_api.db import get_db
from threadhaven_api.main import create_app
from threadhaven_db.engine import create_engine, database_url

DB_PACKAGE = Path(__file__).resolve().parents[4] / "packages" / "py" / "db"
PASSWORD = "correct horse battery"  # noqa: S105 (a test credential)
WRONG = "not the password"  # noqa: S105
MAX_FAILURES = 10
LOCK_MINUTES = 15
SESSION_DAYS = 7


class FakeClock:
    """A settable clock the app reads through app.state.clock; tests never wait on real time."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("THREADHAVEN_DATA_DIR", str(tmp_path))
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    command.upgrade(config, "head")
    return tmp_path


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def app(data_dir: Path, clock: FakeClock) -> AsyncIterator[FastAPI]:
    app = create_app()
    app.state.clock = clock
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def setup_owner(client: AsyncClient) -> Response:
    return await client.post(
        "/api/v1/auth/setup", json={"display_name": "Owner", "password": PASSWORD}
    )


async def login(client: AsyncClient, password: str) -> Response:
    return await client.post("/api/v1/auth/login", json={"password": password})


async def rows(data_dir: Path, sql: str) -> list[tuple[object, ...]]:
    engine = create_engine(database_url(data_dir))
    try:
        async with engine.connect() as connection:
            return [tuple(row) for row in (await connection.execute(text(sql))).all()]
    finally:
        await engine.dispose()


async def test_status_reports_setup_required_until_the_owner_exists(client: AsyncClient) -> None:
    before = await client.get("/api/v1/auth/status")
    created = await setup_owner(client)
    after = await client.get("/api/v1/auth/status")

    assert before.status_code == 200
    assert before.json() == {"setup_required": True}
    assert created.status_code == 201
    assert after.json() == {"setup_required": False}


async def test_setup_returns_me_and_a_working_session(client: AsyncClient) -> None:
    created = await setup_owner(client)
    me = await client.get("/api/v1/auth/me")

    body = created.json()
    assert body["display_name"] == "Owner"
    assert me.status_code == 200
    assert me.json() == body


async def test_second_setup_is_409(client: AsyncClient) -> None:
    await setup_owner(client)

    second = await setup_owner(client)

    assert second.status_code == 409


async def test_login_with_the_wrong_password_is_401(client: AsyncClient) -> None:
    await setup_owner(client)
    client.cookies.clear()

    response = await login(client, WRONG)

    assert response.status_code == 401
    assert "set-cookie" not in response.headers


async def test_login_with_the_right_password_returns_me_and_a_cookie(client: AsyncClient) -> None:
    created = await setup_owner(client)
    client.cookies.clear()

    response = await login(client, PASSWORD)

    assert response.status_code == 200
    assert response.json() == created.json()
    assert (await client.get("/api/v1/auth/me")).status_code == 200


async def test_tenth_failure_locks_and_the_eleventh_attempt_is_423(client: AsyncClient) -> None:
    await setup_owner(client)
    client.cookies.clear()

    early = [(await login(client, WRONG)).status_code for _ in range(MAX_FAILURES - 1)]
    tenth = await login(client, WRONG)
    eleventh = await login(client, PASSWORD)

    assert early == [401] * (MAX_FAILURES - 1)
    assert tenth.status_code == 423
    assert eleventh.status_code == 423
    assert int(eleventh.headers["retry-after"]) == LOCK_MINUTES * 60
    assert "set-cookie" not in eleventh.headers


async def test_retry_after_counts_down_while_locked(client: AsyncClient, clock: FakeClock) -> None:
    await setup_owner(client)
    for _ in range(MAX_FAILURES):
        await login(client, WRONG)
    clock.advance(timedelta(minutes=5))

    response = await login(client, PASSWORD)

    assert response.status_code == 423
    assert int(response.headers["retry-after"]) == (LOCK_MINUTES - 5) * 60


async def test_login_after_the_lock_passes_succeeds_and_resets_the_counter(
    client: AsyncClient, clock: FakeClock, data_dir: Path
) -> None:
    await setup_owner(client)
    client.cookies.clear()
    for _ in range(MAX_FAILURES):
        await login(client, WRONG)
    clock.advance(timedelta(minutes=LOCK_MINUTES, seconds=1))

    response = await login(client, PASSWORD)
    counters = await rows(data_dir, "SELECT failed_logins, locked_until FROM users")
    after_reset = [(await login(client, WRONG)).status_code for _ in range(MAX_FAILURES - 1)]

    assert response.status_code == 200
    assert counters == [(0, None)]
    assert after_reset == [401] * (MAX_FAILURES - 1)


async def test_a_success_between_failures_resets_the_counter(client: AsyncClient) -> None:
    await setup_owner(client)
    for _ in range(MAX_FAILURES - 1):
        await login(client, WRONG)
    await login(client, PASSWORD)

    statuses = [(await login(client, WRONG)).status_code for _ in range(MAX_FAILURES - 1)]

    assert statuses == [401] * (MAX_FAILURES - 1)


async def test_me_is_401_without_the_cookie_and_200_with_it(client: AsyncClient) -> None:
    await setup_owner(client)
    with_cookie = await client.get("/api/v1/auth/me")
    client.cookies.clear()

    without_cookie = await client.get("/api/v1/auth/me")

    assert with_cookie.status_code == 200
    assert without_cookie.status_code == 401


async def test_me_is_401_with_an_unknown_token(client: AsyncClient) -> None:
    await setup_owner(client)
    client.cookies.clear()
    client.cookies.set("th_session", "not-a-real-token")

    response = await client.get("/api/v1/auth/me")

    assert response.status_code == 401


async def test_the_cookie_is_httponly_samesite_strict_and_lives_session_days(
    client: AsyncClient,
) -> None:
    response = await setup_owner(client)

    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("th_session=")
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "path=/" in cookie
    assert f"max-age={SESSION_DAYS * 86400}" in cookie
    assert "secure" not in cookie.replace("samesite", "")


async def test_the_stored_password_hash_is_argon2id(client: AsyncClient, data_dir: Path) -> None:
    await setup_owner(client)

    stored = await rows(data_dir, "SELECT password_hash FROM users")

    assert len(stored) == 1
    assert str(stored[0][0]).startswith("$argon2id$")
    assert PASSWORD not in str(stored[0][0])


async def test_the_session_table_never_contains_the_raw_token(
    client: AsyncClient, data_dir: Path
) -> None:
    await setup_owner(client)
    token = client.cookies["th_session"]

    stored = await rows(data_dir, "SELECT * FROM auth_sessions")
    hashes = await rows(data_dir, "SELECT token_hash FROM auth_sessions")

    assert len(stored) == 1
    assert token not in " ".join(str(value) for value in stored[0])
    assert hashes == [(hashlib.sha256(token.encode()).hexdigest(),)]


async def test_setup_creates_the_personal_workspace_owned_by_the_user(
    client: AsyncClient, data_dir: Path
) -> None:
    created = await setup_owner(client)

    workspaces = await rows(data_dir, "SELECT id, owner_user_id, name FROM workspaces")

    assert len(workspaces) == 1
    assert workspaces[0][2] == "Personal"
    body = created.json()
    assert str(workspaces[0][0]).replace("-", "") == body["workspace_id"].replace("-", "")
    assert str(workspaces[0][1]).replace("-", "") == body["user_id"].replace("-", "")


async def test_logout_deletes_the_session_and_me_is_401(
    client: AsyncClient, data_dir: Path
) -> None:
    await setup_owner(client)
    token = client.cookies["th_session"]

    response = await client.post("/api/v1/auth/logout")
    client.cookies.set("th_session", token)
    replay = await client.get("/api/v1/auth/me")

    assert response.status_code == 204
    assert "th_session=" in response.headers["set-cookie"]
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert replay.status_code == 401
    assert await rows(data_dir, "SELECT id FROM auth_sessions") == []


async def test_the_request_session_holds_no_transaction_after_current_user(
    app: FastAPI, client: AsyncClient
) -> None:
    observed: list[bool] = []

    @app.get("/probe")
    async def probe(
        context: AuthContext = Depends(current_user),  # noqa: B008
        db: AsyncSession = Depends(get_db),  # noqa: B008
    ) -> dict[str, str]:
        observed.append(db.in_transaction())
        assert db.info["workspace_id"] == context.workspace_id
        return {"workspace_id": str(context.workspace_id)}

    created = await setup_owner(client)
    response = await client.get("/probe")

    assert response.status_code == 200
    assert response.json() == {"workspace_id": created.json()["workspace_id"]}
    assert observed == [False]

