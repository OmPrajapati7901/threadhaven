"""Extra P0-24 tests: seq continuity, cancel without a live task, message content versions."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_api.main import create_app
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.store import RunStore
from threadhaven_db.engine import database_url
from threadhaven_db.repositories.conversations import ConversationRepo
from threadhaven_db.repositories.messages import MessageRepo, message_text
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[3] / "packages" / "py" / "db"
BASE = "/api/v1"
TIMEOUT = 10


class HoldExecutor:
    async def execute(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, *, resume: object, cancel: asyncio.Event
    ) -> None:
        await cancel.wait()


class Env:
    def __init__(self, client: AsyncClient, factory: async_sessionmaker[AsyncSession]) -> None:
        self.client = client
        self.factory = factory
        self.workspace_id = uuid.UUID(int=0)
        self.store: RunStore


@pytest.fixture
def migrated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADHAVEN_DATA_DIR", str(tmp_path))
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    command.upgrade(config, "head")


async def client_for(executor: object | None) -> AsyncIterator[Env]:
    app = create_app()
    app.state.executor = executor
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        created = await client.post(
            f"{BASE}/auth/setup", json={"display_name": "Owner", "password": "correct horse"}
        )
        env = Env(client, app.state.sessionmaker)
        env.workspace_id = uuid.UUID(created.json()["workspace_id"])
        env.store = RunStore(env.factory, env.workspace_id, app.state.event_bus)
        yield env


@pytest.fixture
async def env(migrated: None) -> AsyncIterator[Env]:
    async for value in client_for(HoldExecutor()):
        yield value


@pytest.fixture
async def bare_env(migrated: None) -> AsyncIterator[Env]:
    async for value in client_for(None):
        yield value


async def wait_for_state(env: Env, run_id: str, wanted: str) -> None:
    async with asyncio.timeout(TIMEOUT):
        while (await env.client.get(f"{BASE}/runs/{run_id}")).json()["state"] != wanted:  # noqa: ASYNC110 (polls a state over HTTP)
            await asyncio.sleep(0.01)


async def new_conversation(env: Env) -> str:
    return (await env.client.post(f"{BASE}/conversations", json={})).json()["id"]


async def test_message_seqs_stay_gapless_across_two_runs(env: Env) -> None:
    conversation_id = await new_conversation(env)
    for text in ("first", "second"):
        started = await env.client.post(
            f"{BASE}/conversations/{conversation_id}/runs", json={"message": text}
        )
        run_id = started.json()["run_id"]
        await wait_for_state(env, run_id, "running")
        await env.client.post(f"{BASE}/runs/{run_id}/cancel")
        await wait_for_state(env, run_id, "cancelled")

    messages = (await env.client.get(f"{BASE}/conversations/{conversation_id}/messages")).json()

    assert [(m["seq"], m["text"]) for m in messages] == [(1, "first"), (2, "second")]


async def test_cancelling_a_queued_run_with_no_live_task_cancels_it(env: Env) -> None:
    conversation_id = uuid.UUID(await new_conversation(env))
    run_id = await env.store.create_run(conversation_id, {"max_steps": 1})

    response = await env.client.post(f"{BASE}/runs/{run_id}/cancel")

    assert response.status_code == 202
    assert await env.store.get_state(run_id) is RunState.CANCELLED


async def test_cancelling_a_running_run_with_no_live_task_marks_it_cancelling(env: Env) -> None:
    conversation_id = uuid.UUID(await new_conversation(env))
    run_id = await env.store.create_run(conversation_id, {"max_steps": 1})
    await env.store.transition(run_id, RunState.RUNNING)

    first = await env.client.post(f"{BASE}/runs/{run_id}/cancel")
    second = await env.client.post(f"{BASE}/runs/{run_id}/cancel")

    assert (first.status_code, second.status_code) == (202, 202)
    assert await env.store.get_state(run_id) is RunState.CANCELLING


async def test_cancelling_a_finished_run_is_409_without_a_supervisor(bare_env: Env) -> None:
    conversation_id = uuid.UUID(await new_conversation(bare_env))
    run_id = await bare_env.store.create_run(conversation_id, {"max_steps": 1})
    await bare_env.store.transition(run_id, RunState.CANCELLED)

    response = await bare_env.client.post(f"{BASE}/runs/{run_id}/cancel")

    assert response.status_code == 409


async def test_a_message_with_an_unknown_content_version_raises_value_error(env: Env) -> None:
    async with scoped_session(env.factory, env.workspace_id, write=True) as session:
        conversation = await ConversationRepo(session).create("c")
        message = await MessageRepo(session).append(conversation.id, "user", "hi")
        message.content = {"v": 2, "text": "hi"}

    with pytest.raises(ValueError, match="v2"):
        message_text(message)


async def test_blank_and_oversized_inputs_are_422(env: Env) -> None:
    conversation_id = await new_conversation(env)

    blank = await env.client.post(
        f"{BASE}/conversations/{conversation_id}/runs", json={"message": ""}
    )
    title = await env.client.post(f"{BASE}/conversations", json={"title": "x" * 201})

    assert (blank.status_code, title.status_code) == (422, 422)
