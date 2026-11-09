"""Locked tests for P1-04 (AGENTS.md "observers never break a run"): the lifespan passes
build_tracing's callbacks to the agent loop, a callback that raises does not stop a run, flush
runs once at shutdown, and a listed backend without its key refs fails start-up."""

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage

from threadhaven_api import main
from threadhaven_api.tracing import Tracing
from threadhaven_core.settings import Settings
from threadhaven_db.engine import database_url

DB_PACKAGE = Path(__file__).resolve().parents[4] / "packages" / "py" / "db"
BASE = "/api/v1"
TIMEOUT = 10  # a guard against a hung wait, not something a passing test waits on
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


class Raiser(BaseCallbackHandler):
    """Raises from every chat-model start, after counting it."""

    run_inline = True

    def __init__(self) -> None:
        self.calls = 0

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        **kwargs: object,
    ) -> None:
        self.calls += 1
        raise RuntimeError("tracer broke")


@pytest.fixture
def configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A migrated data dir, a notes folder and the scripted model; tracing off unless a test
    lists a backend (real environment variables win over a developer's .env)."""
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
        "TRACE_BACKENDS": "[]",
        "LANGFUSE_PUBLIC_KEY_REF": "",
        "LANGFUSE_SECRET_KEY_REF": "",
    }.items():
        monkeypatch.setenv(f"THREADHAVEN_{name}", value)
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    command.upgrade(config, "head")
    return tmp_path


async def test_a_raising_callback_from_build_tracing_does_not_stop_the_run_and_flush_runs_once(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raiser = Raiser()
    flushed: list[bool] = []

    def fake_tracing(settings: Settings) -> Tracing:
        return Tracing(callbacks=[raiser], flush=lambda: flushed.append(True))

    monkeypatch.setattr(main, "build_tracing", fake_tracing)
    app = main.create_app()
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        setup = {"display_name": "Owner", "password": "correct horse"}
        await client.post(f"{BASE}/auth/setup", json=setup)
        conversation_id = (await client.post(f"{BASE}/conversations", json={})).json()["id"]
        started = await client.post(
            f"{BASE}/conversations/{conversation_id}/runs", json={"message": "When?"}
        )
        run_id = started.json()["run_id"]
        async with asyncio.timeout(TIMEOUT):
            while (await client.get(f"{BASE}/runs/{run_id}")).json()["state"] != "completed":  # noqa: ASYNC110 (polls a state over HTTP)
                await asyncio.sleep(0.01)
        messages = (await client.get(f"{BASE}/conversations/{conversation_id}/messages")).json()
        assert flushed == []

    assert raiser.calls == 2  # raised on both model calls
    assert [m["text"] for m in messages if m["role"] == "assistant"] == [ANSWER]
    assert flushed == [True]


async def test_langfuse_listed_without_key_refs_fails_start_up_naming_the_setting(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("THREADHAVEN_TRACE_BACKENDS", '["langfuse"]')
    app = main.create_app()

    with pytest.raises(ValueError, match="langfuse_public_key_ref"):
        async with app.router.lifespan_context(app):
            pass

    assert (app.state.executor, app.state.supervisor) == (None, None)
