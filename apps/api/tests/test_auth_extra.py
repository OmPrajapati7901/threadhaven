"""Auth branches the locked P0-07 tests do not reach."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text

from threadhaven_api.main import create_app
from threadhaven_db.engine import create_engine, database_url

DB_PACKAGE = Path(__file__).resolve().parents[3] / "packages" / "py" / "db"
PASSWORD = "correct horse battery"  # noqa: S105 (a test credential)


class FakeClock:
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


async def test_an_expired_session_is_401_and_its_row_is_deleted(
    client: AsyncClient, clock: FakeClock, data_dir: Path
) -> None:
    await setup_owner(client)

    clock.advance(timedelta(days=7, seconds=1))
    response = await client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert await rows(data_dir, "SELECT id FROM auth_sessions") == []


async def test_a_live_session_gets_last_seen_at_updated(
    client: AsyncClient, clock: FakeClock, data_dir: Path
) -> None:
    await setup_owner(client)
    clock.advance(timedelta(days=1))

    response = await client.get("/api/v1/auth/me")

    stored = await rows(data_dir, "SELECT last_seen_at, created_at FROM auth_sessions")
    assert response.status_code == 200
    assert stored[0][0] != stored[0][1]


async def test_login_before_setup_is_401(client: AsyncClient) -> None:
    response = await login(client, PASSWORD)

    assert response.status_code == 401


async def test_logout_without_a_cookie_is_204(client: AsyncClient) -> None:
    response = await client.post("/api/v1/auth/logout")

    assert response.status_code == 204


async def test_setup_rejects_a_short_password(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/setup", json={"display_name": "Owner", "password": "short"}
    )

    assert response.status_code == 422
    assert (await client.get("/api/v1/auth/status")).json() == {"setup_required": True}


async def test_status_needs_no_session_after_setup(client: AsyncClient) -> None:
    await setup_owner(client)
    client.cookies.clear()

    response = await client.get("/api/v1/auth/status")

    assert response.status_code == 200


async def test_the_cookie_is_secure_when_settings_say_so(
    data_dir: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("THREADHAVEN_COOKIE_SECURE", "true")
    app = create_app()
    app.state.clock = clock
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await setup_owner(client)

    assert "secure" in response.headers["set-cookie"].lower().replace("samesite", "")
