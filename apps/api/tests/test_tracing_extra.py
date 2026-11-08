"""P1-04 branches beyond the locked tracing tests; all clients and keys are fake."""

import asyncio
import socket
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from langchain_core.runnables import RunnableLambda
from langfuse import get_client
from langfuse._client.span_exporter import LangfuseTransformingSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

from threadhaven_api import main, tracing
from threadhaven_core.loop.redact import redact_keys
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunNotFound, RunStore
from threadhaven_core.settings import Settings
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, User, Workspace
from threadhaven_db.scoping import begin_write, scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[3] / "packages" / "py" / "db"
PUBLIC_REF = "lf/public"
SECRET_REF = "lf/secret"  # noqa: S105 (a Keychain ref)
LEAKED = "sk-proj-AbCdEf1234567890"


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(self: socket.socket, address: object) -> None:
        raise AssertionError("tracing tests must not connect")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setenv("THREADHAVEN_TRACE_BACKENDS", "[]")


def test_trace_backends_parse_a_json_environment_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADHAVEN_TRACE_BACKENDS", '["langfuse"]')
    assert Settings().trace_backends == ("langfuse",)


@pytest.mark.parametrize("backend", ["langsmith", "unknown"])
def test_unknown_backend_is_rejected(backend: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADHAVEN_TRACE_BACKENDS", f'["{backend}"]')
    with pytest.raises(ValidationError, match="trace_backends"):
        Settings()


def test_mask_walks_tuples_and_preserves_original_payload_and_other_objects() -> None:
    sentinel = object()
    payload = {"items": (["sk-proj-test123", {"text": "Bearer abc123"}], sentinel, 1.5)}
    masked = tracing.mask_keys(data=payload, unused=True)
    assert masked == {"items": (["***", {"text": "Bearer ***"}], sentinel, 1.5)}
    assert payload["items"][0] == ["sk-proj-test123", {"text": "Bearer abc123"}]
    assert tracing.mask_keys(data=sentinel) is sentinel


def test_mask_redacts_string_dictionary_keys_and_preserves_non_string_keys() -> None:
    payload = {"sk-proj-test123": "document text", 42: "ordinary text"}
    assert tracing.mask_keys(data=payload) == {"***": "document text", 42: "ordinary text"}
    assert "sk-proj-test123" in payload


@pytest.mark.parametrize("setting", ["langfuse_public_key_ref", "langfuse_secret_key_ref"])
@pytest.mark.parametrize("value", ["local", ""])
def test_unresolved_key_is_missing(
    setting: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        trace_backends=("langfuse",),
        langfuse_public_key_ref=PUBLIC_REF,
        langfuse_secret_key_ref=SECRET_REF,
    )
    client = Mock()
    monkeypatch.setattr(tracing, "Langfuse", client)
    ref = getattr(settings, setting)
    with pytest.raises(ValueError, match=setting):
        tracing.build_tracing(settings, read_key=lambda name: value if name == ref else "fake")
    client.assert_not_called()


def test_callback_failure_is_chained_without_key_text(monkeypatch: pytest.MonkeyPatch) -> None:
    error = RuntimeError("fake credential echoed by vendor")
    client = Mock()
    monkeypatch.setattr(tracing, "Langfuse", Mock(return_value=client))
    monkeypatch.setattr(tracing, "MaskedErrorsHandler", Mock(side_effect=error))
    settings = Settings(
        trace_backends=("langfuse",),
        langfuse_public_key_ref=PUBLIC_REF,
        langfuse_secret_key_ref=SECRET_REF,
    )
    with pytest.raises(RuntimeError, match="langfuse") as raised:
        tracing.build_tracing(settings, read_key=lambda ref: "fake credential")
    assert raised.value.__cause__ is error
    assert "fake credential" not in str(raised.value)


def test_successful_flush_calls_the_configured_client(monkeypatch: pytest.MonkeyPatch) -> None:
    client, handler = Mock(), Mock()
    monkeypatch.setattr(tracing, "Langfuse", Mock(return_value=client))
    monkeypatch.setattr(tracing, "MaskedErrorsHandler", Mock(return_value=handler))
    built = tracing.build_tracing(
        Settings(
            trace_backends=("langfuse",),
            langfuse_public_key_ref=PUBLIC_REF,
            langfuse_secret_key_ref=SECRET_REF,
        ),
        read_key=lambda ref: "fake credential",
    )
    built.flush()
    assert built.callbacks == [handler]
    client.flush.assert_called_once_with()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bearer abc123", "Bearer ***"),
        ("bearer abc-def", "bearer ***"),
        ("Bearer alphabetic", "Bearer alphabetic"),
        ("credential_sk-proj-test123", "credential_***"),
        ("xAKIAIOSFODNN7EXAMPLE", "xAKIAIOSFODNN7EXAMPLE"),
        ("AKIAIOSFODNN7EXAMPLEZ", "AKIAIOSFODNN7EXAMPLEZ"),
        ("xghp_" + "A" * 36, "xghp_" + "A" * 36),
    ],
)
def test_redaction_token_boundaries(text: str, expected: str) -> None:
    assert redact_keys(text) == expected


async def test_unknown_and_foreign_runs_raise_run_not_found(tmp_path: Path) -> None:
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_engine(database_url(tmp_path))
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            await begin_write(session)
            user = User(display_name="Owner", password_hash="fake")  # noqa: S106
            session.add(user)
            await session.flush()
            workspace = Workspace(owner_user_id=user.id, name="owner")
            session.add(workspace)
            await session.commit()
        async with scoped_session(factory, workspace.id, write=True) as session:
            conversation = Conversation(workspace_id=workspace.id, title="test")
            session.add(conversation)
        store = RunStore(factory, workspace.id, EventBus())
        run_id = await store.create_run(conversation.id, {})
        foreign = RunStore(factory, uuid.uuid7(), EventBus())
        with pytest.raises(RunNotFound):
            await store.conversation_id(uuid.uuid7())
        with pytest.raises(RunNotFound):
            await foreign.conversation_id(run_id)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("failure", [None, "checkpoint", "registry", "assemble", "shutdown"])
async def test_startup_order_and_flush_after_shutdown_or_failed_startup(
    failure: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    settings = Settings(data_dir=tmp_path, model_name="scripted")
    app = main.create_app()
    app.state.sessionmaker = Mock()
    callback = Mock()

    def build_model(settings: Settings) -> Mock:
        seen.append("model")
        return Mock()

    def build_tracing(settings: Settings) -> tracing.Tracing:
        seen.append("tracing")
        return tracing.Tracing([callback], lambda: seen.append("flush"))

    async def shutdown() -> None:
        seen.append("shutdown")
        if failure == "shutdown":
            raise RuntimeError("shutdown")

    supervisor = SimpleNamespace(shutdown=shutdown)
    assemble = Mock(return_value=SimpleNamespace(loop=Mock(), supervisor=supervisor))
    registry = AsyncMock(return_value=Mock())
    if failure == "assemble":
        assemble.side_effect = RuntimeError("assemble")
    if failure == "registry":
        registry.side_effect = RuntimeError("registry")
    monkeypatch.setattr(main, "build_chat_model", build_model)
    monkeypatch.setattr(main, "build_tracing", build_tracing)
    monkeypatch.setattr(main, "open_checkpointer", checkpoint_for(seen, failure))
    monkeypatch.setattr(main, "build_registry", registry)
    monkeypatch.setattr(main, "assemble", assemble)
    if failure is None:
        await start_and_close(app, settings)
        assert seen == ["model", "tracing", "checkpoint", "shutdown", "close checkpoint", "flush"]
        assert assemble.call_args.kwargs["callbacks"] == [callback]
    else:
        with pytest.raises(RuntimeError, match=failure):
            await start_and_close(app, settings)
        assert seen[:3] == ["model", "tracing", "checkpoint"]
        assert seen[-1] == "flush"


def checkpoint_for(seen: list[str], failure: str | None) -> object:
    @asynccontextmanager
    async def checkpoint(path: Path) -> AsyncIterator[Mock]:
        seen.append("checkpoint")
        if failure == "checkpoint":
            raise RuntimeError("checkpoint")
        try:
            yield Mock()
        finally:
            seen.append("close checkpoint")

    return checkpoint


async def start_and_close(app: FastAPI, settings: Settings) -> None:
    async with AsyncExitStack() as cleanup:
        supervisor = await main.start_runtime(app, settings, Mock(), cleanup)
        assert supervisor is not None
        cleanup.push_async_callback(supervisor.shutdown)


@pytest.mark.parametrize(
    "text",
    ["Bearer Bob.", 'Bearer "abc"', "bearer token: x", "uses sk-learn here"],
)
def test_prose_near_key_prefixes_stays_whole(text: str) -> None:
    assert redact_keys(text) == text


def test_an_error_echoing_a_key_reaches_the_trace_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    exported = InMemorySpanExporter()

    def provider() -> TracerProvider:
        spans = TracerProvider()
        spans.add_span_processor(SimpleSpanProcessor(exported))
        return spans

    def failing(question: str) -> str:
        raise RuntimeError(f"Incorrect API key provided: {LEAKED}")

    monkeypatch.setattr(tracing, "TracerProvider", provider)
    # Langfuse's own exporter would retry the unreachable server at exit; spans are read above.
    monkeypatch.setattr(
        LangfuseTransformingSpanExporter, "export", lambda self, spans: SpanExportResult.SUCCESS
    )
    public_key = f"pk-lf-{uuid.uuid4()}"
    settings = Settings(
        trace_backends=("langfuse",),
        langfuse_public_key_ref=PUBLIC_REF,
        langfuse_secret_key_ref=SECRET_REF,
        langfuse_base_url="http://127.0.0.1:9",
    )
    keys = {PUBLIC_REF: public_key, SECRET_REF: "sk-lf-fake-secret-key"}
    built = tracing.build_tracing(settings, read_key=lambda ref: keys[ref or ""])
    with pytest.raises(RuntimeError):
        RunnableLambda(failing).invoke("q", {"callbacks": built.callbacks})

    [span] = exported.get_finished_spans()
    attributes = dict(span.attributes or {})
    assert span.status.description == "Incorrect API key provided: ***"
    assert attributes["langfuse.observation.status_message"] == span.status.description
    assert LEAKED not in repr(attributes)
    get_client(public_key=public_key).shutdown()  # while export is still patched
