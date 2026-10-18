"""Branch tests for the run event stream: after_seq, header rules, paging, dedupe, disconnect."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from threadhaven_api.main import create_app
from threadhaven_api.runs import stream
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_db.engine import database_url
from threadhaven_db.models import Conversation

DB_PACKAGE = Path(__file__).resolve().parents[3] / "packages" / "py" / "db"
PASSWORD = "correct horse battery"  # noqa: S105 (a test credential)


class FakeRequest:
    """The one Request method the generator uses; `disconnected` flips it."""

    def __init__(self) -> None:
        self.disconnected = False

    async def is_disconnected(self) -> bool:
        return self.disconnected


class Env:
    def __init__(self, app: FastAPI, client: AsyncClient, workspace_id: uuid.UUID) -> None:
        self.client = client
        self.bus: EventBus = app.state.event_bus
        self.store = RunStore(app.state.sessionmaker, workspace_id, self.bus)
        self.factory = app.state.sessionmaker
        self.workspace_id = workspace_id

    async def run_with_usage(self, count: int) -> uuid.UUID:
        async with self.factory() as session:
            conversation = Conversation(workspace_id=self.workspace_id, title="c")
            session.add(conversation)
            await session.commit()
        run_id = await self.store.create_run(conversation.id, {})
        await self.store.transition(run_id, RunState.RUNNING)
        for index in range(count):
            await self.store.append(
                run_id, "usage.updated", {"tokens_in": index, "tokens_out": index}
            )
        return run_id

    async def get(
        self, run_id: uuid.UUID, query: str = "", headers: dict[str, str] | None = None
    ) -> Response:
        return await self.client.get(f"/api/v1/runs/{run_id}/events{query}", headers=headers)


def seqs(response: Response) -> list[int]:
    return [int(line[4:]) for line in response.text.splitlines() if line.startswith("id: ")]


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
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        created = await client.post(
            "/api/v1/auth/setup", json={"display_name": "Owner", "password": PASSWORD}
        )
        yield Env(app, client, uuid.UUID(created.json()["workspace_id"]))


async def finish(env: Env, run_id: uuid.UUID) -> None:
    await env.store.transition(run_id, RunState.COMPLETED)


async def test_after_seq_works_like_last_event_id(env: Env) -> None:
    run_id = await env.run_with_usage(3)
    await finish(env, run_id)

    by_query = await env.get(run_id, "?after_seq=3")
    by_header = await env.get(run_id, headers={"Last-Event-ID": "3"})

    assert seqs(by_query) == seqs(by_header) == [4, 5, 6, 7]


async def test_last_event_id_wins_over_after_seq(env: Env) -> None:
    run_id = await env.run_with_usage(3)
    await finish(env, run_id)

    response = await env.get(run_id, "?after_seq=1", headers={"Last-Event-ID": "5"})

    assert seqs(response) == [6, 7]


async def test_a_negative_after_seq_replays_from_the_start(env: Env) -> None:
    run_id = await env.run_with_usage(0)
    await finish(env, run_id)

    response = await env.get(run_id, "?after_seq=-4")

    assert seqs(response) == [1, 2, 3, 4]


async def test_a_non_integer_last_event_id_is_400(env: Env) -> None:
    run_id = await env.run_with_usage(0)

    response = await env.get(run_id, headers={"Last-Event-ID": "abc"})

    assert response.status_code == 400


async def test_a_run_longer_than_one_page_replays_every_page_once(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream, "PAGE_SIZE", 2)
    run_id = await env.run_with_usage(5)
    await finish(env, run_id)

    response = await env.get(run_id)

    assert seqs(response) == list(range(1, 10))


async def test_a_page_boundary_that_ends_exactly_on_a_page_still_tails_live(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream, "PAGE_SIZE", 2)
    run_id = await env.run_with_usage(2)  # 4 events: two full pages, then an empty one
    request = FakeRequest()
    frames = stream.replay_then_tail(request, env.store, env.bus, run_id, 0)  # type: ignore[arg-type]

    replayed = [await anext(frames) for _ in range(4)]
    await finish(env, run_id)
    live = [await anext(frames), await anext(frames)]

    assert [int(f["id"]) for f in replayed + live] == [1, 2, 3, 4, 5, 6]
    with pytest.raises(StopAsyncIteration):
        await anext(frames)


async def test_a_republished_event_is_skipped_and_the_next_one_arrives(env: Env) -> None:
    run_id = await env.run_with_usage(0)
    request = FakeRequest()
    frames = stream.replay_then_tail(request, env.store, env.bus, run_id, 0)  # type: ignore[arg-type]
    replayed = [await anext(frames), await anext(frames)]
    for event in await env.store.events_after(run_id, 0):
        env.bus.publish(event)  # duplicates of what the replay already sent

    await env.store.append(run_id, "usage.updated", {"tokens_in": 1, "tokens_out": 1})
    third = await anext(frames)

    assert [int(f["id"]) for f in replayed] == [1, 2]
    assert third["id"] == "3"
    await frames.aclose()


async def test_a_disconnected_client_ends_the_stream_and_unsubscribes(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = await env.run_with_usage(0)
    unsubscribed: list[uuid.UUID] = []
    original = env.bus.unsubscribe
    monkeypatch.setattr(
        env.bus, "unsubscribe", lambda rid, queue: (unsubscribed.append(rid), original(rid, queue))
    )
    request = FakeRequest()
    request.disconnected = True
    frames = stream.replay_then_tail(request, env.store, env.bus, run_id, 0)  # type: ignore[arg-type]

    sent = [frame async for frame in frames]

    assert [f["id"] for f in sent] == ["1", "2"]
    assert unsubscribed == [run_id]


async def test_closing_the_generator_unsubscribes(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = await env.run_with_usage(0)
    unsubscribed: list[uuid.UUID] = []
    original = env.bus.unsubscribe
    monkeypatch.setattr(
        env.bus, "unsubscribe", lambda rid, queue: (unsubscribed.append(rid), original(rid, queue))
    )
    frames = stream.replay_then_tail(FakeRequest(), env.store, env.bus, run_id, 0)  # type: ignore[arg-type]
    await anext(frames)

    await frames.aclose()

    assert unsubscribed == [run_id]
