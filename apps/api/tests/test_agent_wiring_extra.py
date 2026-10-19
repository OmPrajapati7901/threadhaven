"""Extra P0-18 test: the lifespan wires the agent loop with assemble() when a model is
configured, and a started run answers from the notes folder with a citation."""

import asyncio
import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient

from threadhaven_api.main import create_app
from threadhaven_core.loop.agent import AgentLoop
from threadhaven_db.engine import database_url

DB_PACKAGE = Path(__file__).resolve().parents[3] / "packages" / "py" / "db"
BASE = "/api/v1"
TIMEOUT = 10
ANSWER = "Your lease renews on 1 March (leases.md)."
SCRIPT = {
    "turns": [
        [
            {
                "type": "tool_call",
                "call": {"id": "c1", "name": "kb.search", "arguments_json": '{"query": "renewal"}'},
            },
            {"type": "usage", "input_tokens": 10, "output_tokens": 4},
            {"type": "finished", "reason": "tool_calls"},
        ],
        [
            {"type": "text_delta", "text": ANSWER},
            {"type": "usage", "input_tokens": 30, "output_tokens": 9},
            {"type": "finished", "reason": "stop"},
        ],
    ]
}


@pytest.fixture
def configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "leases.md").write_text("The lease renewal date is 1 March.\n", encoding="utf-8")
    script = tmp_path / "script.json"
    script.write_text(json.dumps(SCRIPT), encoding="utf-8")
    for name, value in {
        "DATA_DIR": str(tmp_path),
        "KB_DIR": str(notes),
        "MODEL_PROVIDER": "fake",
        "FAKE_SCRIPT": str(script),
        "MODEL_NAME": "scripted",
    }.items():
        monkeypatch.setenv(f"THREADHAVEN_{name}", value)
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    command.upgrade(config, "head")


async def test_a_started_run_completes_through_the_agent_loop_with_a_citation(
    configured: None,
) -> None:
    app = create_app()
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        assert isinstance(app.state.executor, AgentLoop)
        assert app.state.supervisor is not None
        setup = {"display_name": "Owner", "password": "correct horse"}
        await client.post(f"{BASE}/auth/setup", json=setup)
        conversation_id = (await client.post(f"{BASE}/conversations", json={})).json()["id"]
        started = await client.post(
            f"{BASE}/conversations/{conversation_id}/runs",
            json={"message": "When does my lease renew?"},
        )
        run_id = started.json()["run_id"]
        async with asyncio.timeout(TIMEOUT):
            while (await client.get(f"{BASE}/runs/{run_id}")).json()["state"] != "completed":  # noqa: ASYNC110 (polls a state over HTTP)
                await asyncio.sleep(0.01)
        messages = (await client.get(f"{BASE}/conversations/{conversation_id}/messages")).json()

    assert [(m["role"], m["text"]) for m in messages] == [
        ("user", "When does my lease renew?"),
        ("assistant", ANSWER),
    ]
