"""Locked tests for P0-24: conversations and runs API, with a fake executor on app.state.
P1-03: execute takes no checkpoint (setup only)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_api.main import create_app
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.store import RunStore
from threadhaven_db.engine import database_url
from threadhaven_db.models import Message, User, Workspace
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[4] / "packages" / "py" / "db"
PASSWORD = "correct horse battery"  # noqa: S105 (a test credential)
BASE = "/api/v1"
TIMEOUT = 10  # a guard against a hung wait, not something a passing test waits on


class FakeExecutor:
    """Holds every run open until it is cancelled or released."""

    def __init__(self) -> None:
        self.started: list[uuid.UUID] = []
        self.release = asyncio.Event()

    async def execute(
        self,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        *,
        cancel: asyncio.Event,
    ) -> None:
        self.started.append(run_id)
        waiters = [asyncio.create_task(cancel.wait()), asyncio.create_task(self.release.wait())]
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        for waiter in waiters:
            waiter.cancel()


class Env:
    def __init__(self, app: FastAPI, client: AsyncClient, workspace_id: uuid.UUID) -> None:
        self.app = app
        self.client = client
        self.workspace_id = workspace_id
        self.factory: async_sessionmaker[AsyncSession] = app.state.sessionmaker

    async def wait_for_state(self, run_id: str, wanted: str) -> None:
        async with asyncio.timeout(TIMEOUT):
            while (await self.client.get(f"{BASE}/runs/{run_id}")).json()["state"] != wanted:  # noqa: ASYNC110 (polls a state over HTTP)
                await asyncio.sleep(0.01)

    async def create(self, title: str | None = None) -> Response:
        body = {} if title is None else {"title": title}
        return await self.client.post(f"{BASE}/conversations", json=body)

    async def start(self, conversation_id: str, message: str = "hello") -> Response:
        return await self.client.post(
            f"{BASE}/conversations/{conversation_id}/runs", json={"message": message}
        )


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("THREADHAVEN_DATA_DIR", str(tmp_path))
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    command.upgrade(config, "head")
    return tmp_path


async def logged_in(app: FastAPI) -> AsyncIterator[Env]:
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            created = await client.post(
                f"{BASE}/auth/setup", json={"display_name": "Owner", "password": PASSWORD}
            )
            assert created.status_code == 201
            yield Env(app, client, uuid.UUID(created.json()["workspace_id"]))


@pytest.fixture
async def env(data_dir: Path) -> AsyncIterator[Env]:
    app = create_app()
    app.state.executor = FakeExecutor()
    async for value in logged_in(app):
        yield value


@pytest.fixture
async def env_without_executor(data_dir: Path) -> AsyncIterator[Env]:
    app = create_app()
    async for value in logged_in(app):
        yield value


async def test_create_and_list_conversations_newest_first(env: Env) -> None:
    first = await env.create("First")
    second = await env.create()

    listed = await env.client.get(f"{BASE}/conversations")

    assert first.status_code == 201
    assert second.json()["title"] == "New conversation"
    assert [item["id"] for item in listed.json()] == [second.json()["id"], first.json()["id"]]


async def test_another_workspaces_conversation_is_404(env: Env) -> None:
    async with env.factory() as session:
        stranger = User(display_name="Stranger", password_hash="argon2-placeholder")  # noqa: S106
        session.add(stranger)
        await session.flush()
        other = Workspace(owner_user_id=stranger.id, name="Other")
        session.add(other)
        await session.commit()
    async with scoped_session(env.factory, other.id, write=True) as session:
        from threadhaven_db.repositories.conversations import ConversationRepo

        foreign = await ConversationRepo(session).create("Foreign")

    detail = await env.client.get(f"{BASE}/conversations/{foreign.id}")
    messages = await env.client.get(f"{BASE}/conversations/{foreign.id}/messages")
    started = await env.start(str(foreign.id))

    assert [detail.status_code, messages.status_code, started.status_code] == [404, 404, 404]


async def test_starting_a_run_saves_the_user_message_and_returns_the_events_url(env: Env) -> None:
    conversation_id = (await env.create()).json()["id"]

    response = await env.start(conversation_id, "What is 2+2?")

    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert response.json()["events_url"] == f"{BASE}/runs/{run_id}/events"
    messages = (await env.client.get(f"{BASE}/conversations/{conversation_id}/messages")).json()
    assert [(m["seq"], m["role"], m["text"]) for m in messages] == [(1, "user", "What is 2+2?")]
    assert messages[0]["run_id"] is None or messages[0]["run_id"] == run_id
    await env.wait_for_state(run_id, "running")
    assert (await env.client.get(f"{BASE}/runs/{run_id}")).json()["conversation_id"] == (
        conversation_id
    )


async def test_a_second_start_while_the_first_is_active_is_409(env: Env) -> None:
    conversation_id = (await env.create()).json()["id"]
    assert (await env.start(conversation_id)).status_code == 202

    second = await env.start(conversation_id)

    assert second.status_code == 409
    messages = (await env.client.get(f"{BASE}/conversations/{conversation_id}/messages")).json()
    assert len(messages) == 1


async def test_a_start_with_no_executor_is_503(env_without_executor: Env) -> None:
    conversation_id = (await env_without_executor.create()).json()["id"]

    response = await env_without_executor.start(conversation_id)

    assert response.status_code == 503


async def test_cancel_moves_the_run_to_cancelled(env: Env) -> None:
    conversation_id = (await env.create()).json()["id"]
    run_id = (await env.start(conversation_id)).json()["run_id"]
    await env.wait_for_state(run_id, "running")

    cancelled = await env.client.post(f"{BASE}/runs/{run_id}/cancel")

    assert cancelled.status_code == 202
    await env.wait_for_state(run_id, "cancelled")
    again = await env.client.post(f"{BASE}/runs/{run_id}/cancel")
    assert again.status_code == 409


async def test_get_conversation_shows_the_latest_run(env: Env) -> None:
    conversation_id = (await env.create()).json()["id"]
    before = await env.client.get(f"{BASE}/conversations/{conversation_id}")
    run_id = (await env.start(conversation_id)).json()["run_id"]

    after = await env.client.get(f"{BASE}/conversations/{conversation_id}")

    assert before.json()["latest_run"] is None
    assert after.json()["latest_run"]["id"] == run_id
    assert after.json()["latest_run"]["conversation_id"] == conversation_id


async def test_unknown_run_is_404(env: Env) -> None:
    assert (await env.client.get(f"{BASE}/runs/{uuid.uuid4()}")).status_code == 404
    assert (await env.client.post(f"{BASE}/runs/{uuid.uuid4()}/cancel")).status_code == 404


async def test_a_stored_messages_content_is_versioned(env: Env) -> None:
    conversation_id = (await env.create()).json()["id"]
    await env.start(conversation_id, "stored text")

    async with scoped_session(env.factory, env.workspace_id) as session:
        rows = list((await session.execute(select(Message))).scalars())

    assert [row.content for row in rows] == [{"v": 1, "text": "stored text"}]


async def test_a_finished_run_allows_a_new_start(env: Env) -> None:
    conversation_id = (await env.create()).json()["id"]
    run_id = (await env.start(conversation_id)).json()["run_id"]
    await env.wait_for_state(run_id, "running")
    store = RunStore(env.factory, env.workspace_id, env.app.state.event_bus)
    await store.transition(uuid.UUID(run_id), RunState.COMPLETED)

    second = await env.start(conversation_id)

    assert second.status_code == 202
