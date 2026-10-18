"""Locked tests for P0-14: the run event stream (SSE) with replay, live tail and fall-behind."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import threadhaven_core.runs.bus as bus_module
from threadhaven_api.main import create_app
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_db.engine import database_url
from threadhaven_db.models import Conversation, User, Workspace

DB_PACKAGE = Path(__file__).resolve().parents[4] / "packages" / "py" / "db"
PASSWORD = "correct horse battery"  # noqa: S105 (a test credential)
BUDGET = {"max_steps": 10}
TIMEOUT = 10  # a guard against a hung stream, not something a passing test waits on


class Env:
    def __init__(self, app: FastAPI, client: AsyncClient, workspace_id: uuid.UUID) -> None:
        self.app = app
        self.client = client
        self.workspace_id = workspace_id
        self.bus: EventBus = app.state.event_bus
        self.factory: async_sessionmaker[AsyncSession] = app.state.sessionmaker

    def store(self, bus: EventBus | None = None, workspace_id: uuid.UUID | None = None) -> RunStore:
        return RunStore(self.factory, workspace_id or self.workspace_id, bus or self.bus)

    async def new_run(self, store: RunStore, workspace_id: uuid.UUID | None = None) -> uuid.UUID:
        async with self.factory() as session:
            conversation = Conversation(workspace_id=workspace_id or self.workspace_id, title="c")
            session.add(conversation)
            await session.commit()
        return await store.create_run(conversation.id, BUDGET)

    async def stream(self, run_id: uuid.UUID, **kwargs: object) -> Response:
        async with asyncio.timeout(TIMEOUT):
            return await self.client.get(f"/api/v1/runs/{run_id}/events", **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("THREADHAVEN_DATA_DIR", str(tmp_path))
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    command.upgrade(config, "head")
    return tmp_path


@pytest.fixture
async def env(data_dir: Path) -> AsyncIterator[Env]:
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            created = await client.post(
                "/api/v1/auth/setup", json={"display_name": "Owner", "password": PASSWORD}
            )
            assert created.status_code == 201
            yield Env(app, client, uuid.UUID(created.json()["workspace_id"]))


def frames(response: Response) -> list[dict[str, str]]:
    """Parse an SSE body into one dict per frame (comments such as pings are skipped)."""
    parsed: list[dict[str, str]] = []
    for block in response.text.replace("\r\n", "\n").split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.split("\n") if line and not line.startswith(":")
        )
        if fields:
            parsed.append(fields)
    return parsed


def ids(response: Response) -> list[int]:
    return [int(frame["id"]) for frame in frames(response)]


def subscription_signal(bus: EventBus, monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Set when a stream subscribes, so a test appends only once the stream is attached."""
    subscribed = asyncio.Event()
    original: Callable[[uuid.UUID], bus_module.EventQueue] = bus.subscribe

    def subscribe(run_id: uuid.UUID) -> bus_module.EventQueue:
        queue = original(run_id)
        subscribed.set()
        return queue

    monkeypatch.setattr(bus, "subscribe", subscribe)
    return subscribed


async def finished_run(env: Env, usage_events: int = 3) -> uuid.UUID:
    """A completed run with seq 1 queued, 2 running, usage_events usage events, then 2 closing."""
    store = env.store()
    run_id = await env.new_run(store)
    await store.transition(run_id, RunState.RUNNING)
    for index in range(usage_events):
        await store.append(
            run_id, "usage.updated", {"tokens_in": index, "tokens_out": index}
        )
    await store.transition(run_id, RunState.COMPLETED)
    return run_id


async def test_frames_carry_id_event_and_data(env: Env) -> None:
    run_id = await finished_run(env)

    response = await env.stream(run_id)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    parsed = frames(response)
    assert [frame["id"] for frame in parsed] == ["1", "2", "3", "4", "5", "6", "7"]
    assert parsed[0]["event"] == "run.state_changed"
    assert parsed[2]["event"] == "usage.updated"
    assert parsed[-1]["event"] == "run.completed"
    for frame in parsed:
        data = json.loads(frame["data"])
        assert data["seq"] == int(frame["id"])
        assert data["type"] == frame["event"]
        assert data["run_id"] == str(run_id)


async def test_reconnecting_with_last_event_id_receives_only_later_events(env: Env) -> None:
    run_id = await finished_run(env)

    first = await env.stream(run_id)
    second = await env.stream(run_id, headers={"Last-Event-ID": "3"})

    assert ids(first)[:3] == [1, 2, 3]
    assert ids(second) == [4, 5, 6, 7]


async def test_events_appended_while_connected_arrive_live(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = env.store()
    run_id = await env.new_run(store)
    subscribed = subscription_signal(env.bus, monkeypatch)

    reader = asyncio.create_task(env.stream(run_id))
    async with asyncio.timeout(TIMEOUT):
        await subscribed.wait()
    await store.transition(run_id, RunState.RUNNING)
    await store.append(run_id, "usage.updated", {"tokens_in": 1, "tokens_out": 2})
    await store.transition(run_id, RunState.COMPLETED)
    response = await reader

    assert ids(response) == [1, 2, 3, 4, 5]
    assert frames(response)[2]["event"] == "usage.updated"


async def test_the_stream_ends_after_run_completed(env: Env) -> None:
    run_id = await finished_run(env, usage_events=0)

    response = await env.stream(run_id)

    assert [frame["event"] for frame in frames(response)][-1] == "run.completed"
    assert ids(response) == [1, 2, 3, 4]


async def test_unknown_run_is_404(env: Env) -> None:
    response = await env.stream(uuid.uuid4())

    assert response.status_code == 404


async def test_another_workspaces_run_is_404(env: Env) -> None:
    async with env.factory() as session:
        stranger = User(display_name="Stranger", password_hash="argon2-placeholder")  # noqa: S106
        session.add(stranger)
        await session.flush()
        other = Workspace(owner_user_id=stranger.id, name="Other")
        session.add(other)
        await session.commit()
    other_store = env.store(workspace_id=other.id)
    run_id = await env.new_run(other_store, workspace_id=other.id)

    response = await env.stream(run_id)

    assert response.status_code == 404


async def test_no_cookie_is_401(env: Env) -> None:
    run_id = await finished_run(env)
    env.client.cookies.clear()

    response = await env.stream(run_id)

    assert response.status_code == 401


async def test_a_client_that_falls_behind_is_closed_and_replays_with_no_gap_or_duplicate(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bus_module, "QUEUE_SIZE", 3)
    store = env.store()
    run_id = await env.new_run(store)
    await store.transition(run_id, RunState.RUNNING)
    quiet = env.store(bus=EventBus())  # writes rows without notifying the stream's bus
    subscribed = subscription_signal(env.bus, monkeypatch)

    reader = asyncio.create_task(env.stream(run_id))
    async with asyncio.timeout(TIMEOUT):
        await subscribed.wait()
    for index in range(10):
        await quiet.append(run_id, "usage.updated", {"tokens_in": index, "tokens_out": index})
    for event in await quiet.events_after(run_id, 2):
        env.bus.publish(event)  # one synchronous burst: the 4th event overflows the queue
    first = await reader
    await quiet.transition(run_id, RunState.COMPLETED)
    last_seen = ids(first)[-1]
    second = await env.stream(run_id, headers={"Last-Event-ID": str(last_seen)})

    assert frames(first)[-1]["event"] != "run.completed"
    assert ids(second) == list(range(last_seen + 1, 15))
    assert ids(first) + ids(second) == list(range(1, 15))
