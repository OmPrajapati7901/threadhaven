"""Locked tests for P1-04 (ADR-0005 decision 4, plan D29): build_tracing gives no callbacks by
default and one Langfuse CallbackHandler when listed; keys come only through read_key and never
reach an error or a log line; the client gets its own tracer provider and a key mask; flush never
raises. No test touches the network: a spy client records what it was built with and fakes flush,
and socket connects fail."""

import socket
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
import structlog
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from threadhaven_api import tracing
from threadhaven_api.tracing import build_tracing
from threadhaven_core.settings import Settings

PUBLIC_REF = "langfuse/public"
SECRET_REF = "langfuse/secret"  # noqa: S105 (a Keychain ref, not a key)
SECRET_KEY = "sk-lf-0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"  # noqa: S105 (a test credential)
BASE_URL = "https://langfuse.example.test"


@dataclass
class Spy:
    """What the spy Langfuse class saw: constructor kwargs, built clients and flush calls."""

    built: list[dict[str, Any]] = field(default_factory=lambda: [])
    clients: list[Langfuse] = field(default_factory=lambda: [])
    flushes: int = 0
    flush_error: Exception | None = None


@pytest.fixture
def public_key() -> str:
    """Langfuse keeps one client per public key for the process, so each test has its own."""
    return f"pk-lf-{uuid.uuid4()}"


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> Iterator[Spy]:
    seen = Spy()

    class SpyLangfuse(Langfuse):
        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 (Langfuse's own kwargs)
            seen.built.append(kwargs)
            super().__init__(**kwargs)
            seen.clients.append(self)

        def flush(self) -> None:
            seen.flushes += 1
            if seen.flush_error is not None:
                raise seen.flush_error

    def no_network(self: socket.socket, address: object) -> None:
        raise OSError(f"tests must not connect to {address!r}")

    monkeypatch.setattr(tracing, "Langfuse", SpyLangfuse)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    yield seen
    for client in seen.clients:
        Langfuse.shutdown(client)


def keychain(public_key: str) -> Callable[[str | None], str]:
    """A read_key over two Keychain refs; any other ref is unset, so it reads "local"."""
    entries = {PUBLIC_REF: public_key, SECRET_REF: SECRET_KEY}
    return lambda ref: entries.get(ref or "", "local")


def langfuse_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "trace_backends": ("langfuse",),
        "langfuse_public_key_ref": PUBLIC_REF,
        "langfuse_secret_key_ref": SECRET_REF,
        "langfuse_base_url": BASE_URL,
    }
    return Settings.model_validate(values | overrides)


def test_no_backend_gives_no_callbacks_reads_no_key_and_a_flush_that_does_nothing(
    spy: Spy,
) -> None:
    def no_keys(ref: str | None) -> str:
        raise AssertionError(f"read_key called for {ref!r}")

    built = build_tracing(Settings(), read_key=no_keys)

    assert built.callbacks == []
    built.flush()
    assert spy.built == []


def test_langfuse_gives_one_callback_handler_on_a_client_built_from_the_keychain(
    spy: Spy, public_key: str
) -> None:
    built = build_tracing(langfuse_settings(), read_key=keychain(public_key))

    [handler] = built.callbacks
    assert isinstance(handler, CallbackHandler)
    [kwargs] = spy.built
    assert kwargs["public_key"] == public_key
    assert kwargs["secret_key"] == SECRET_KEY
    assert kwargs["base_url"] == BASE_URL


def test_the_client_gets_its_own_tracer_provider_and_the_global_one_is_unchanged(
    spy: Spy, public_key: str
) -> None:
    before = trace.get_tracer_provider()

    build_tracing(langfuse_settings(), read_key=keychain(public_key))

    [kwargs] = spy.built
    assert isinstance(kwargs["tracer_provider"], TracerProvider)
    assert kwargs["tracer_provider"] is not before
    assert trace.get_tracer_provider() is before


@pytest.mark.parametrize("setting", ["langfuse_public_key_ref", "langfuse_secret_key_ref"])
@pytest.mark.parametrize("unset", [None, ""])
def test_a_missing_key_ref_raises_naming_the_setting_and_no_key(
    spy: Spy, public_key: str, setting: str, unset: str | None
) -> None:
    settings = langfuse_settings(**{setting: unset})

    with pytest.raises(ValueError, match=setting) as raised:
        build_tracing(settings, read_key=keychain(public_key))

    assert public_key not in str(raised.value)
    assert SECRET_KEY not in str(raised.value)
    assert spy.built == []


@pytest.mark.parametrize("setting", ["langfuse_public_key_ref", "langfuse_secret_key_ref"])
def test_a_failed_keychain_read_raises_naming_the_setting(
    spy: Spy, public_key: str, setting: str
) -> None:
    broken_ref = "langfuse/gone"
    entries = {PUBLIC_REF: public_key, SECRET_REF: SECRET_KEY}

    def read_key(ref: str | None) -> str:
        if ref == broken_ref:
            raise ValueError(f"no Keychain entry for model_key_ref {ref!r}")
        return entries.get(ref or "", "local")

    with pytest.raises(ValueError, match=setting) as raised:
        build_tracing(langfuse_settings(**{setting: broken_ref}), read_key=read_key)

    assert isinstance(raised.value.__cause__, ValueError)
    assert spy.built == []


def test_no_log_line_or_error_carries_a_key(
    spy: Spy, public_key: str, caplog: pytest.LogCaptureFixture
) -> None:
    spy.flush_error = RuntimeError(f"export refused for {public_key} with {SECRET_KEY}")

    with structlog.testing.capture_logs() as logs, caplog.at_level("DEBUG"):
        built = build_tracing(langfuse_settings(), read_key=keychain(public_key))
        built.flush()
        with pytest.raises(ValueError, match="langfuse_secret_key_ref") as raised:
            build_tracing(
                langfuse_settings(langfuse_secret_key_ref=None), read_key=keychain(public_key)
            )

    written = " ".join([repr(logs), caplog.text, str(raised.value)])
    assert public_key not in written
    assert SECRET_KEY not in written


def test_flush_calls_the_client_once_and_logs_instead_of_raising(spy: Spy, public_key: str) -> None:
    spy.flush_error = RuntimeError("langfuse unreachable")
    built = build_tracing(langfuse_settings(), read_key=keychain(public_key))

    with structlog.testing.capture_logs() as logs:
        built.flush()

    assert spy.flushes == 1
    assert [entry for entry in logs if entry["log_level"] in {"warning", "error"}]


def test_a_client_that_fails_to_build_is_a_start_up_error_naming_the_backend(
    spy: Spy, public_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**kwargs: object) -> Langfuse:
        raise RuntimeError("bad base url")

    monkeypatch.setattr(tracing, "Langfuse", broken)

    with pytest.raises(RuntimeError, match="langfuse") as raised:
        build_tracing(langfuse_settings(), read_key=keychain(public_key))

    assert isinstance(raised.value.__cause__, RuntimeError)
    assert SECRET_KEY not in str(raised.value)


def test_the_client_masks_keys_in_nested_payloads_and_keeps_everything_else(
    spy: Spy, public_key: str
) -> None:
    build_tracing(langfuse_settings(), read_key=keychain(public_key))
    [kwargs] = spy.built
    payload = {
        "messages": [{"role": "tool", "content": "found sk-proj-AbC123xyz in config.md"}],
        "nested": {"deep": ["Bearer tok.123-x", "plain text"]},
        "tokens": 42,
        "ok": True,
        "missing": None,
    }

    masked = kwargs["mask"](data=payload)

    assert masked == {
        "messages": [{"role": "tool", "content": "found *** in config.md"}],
        "nested": {"deep": ["Bearer ***", "plain text"]},
        "tokens": 42,
        "ok": True,
        "missing": None,
    }
    assert kwargs["mask"](data="leases.md says 1 March") == "leases.md says 1 March"
