"""Locked tests for P0-23: JSON log lines with run context and trace IDs; tracing off by default."""

import gc
import json
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import structlog
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from threadhaven_core.observability import configure_logging, configure_tracing
from threadhaven_core.settings import Settings


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    for name in ("THREADHAVEN_DATA_DIR", "THREADHAVEN_OTLP_ENDPOINT", "THREADHAVEN_LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    yield Settings(data_dir=tmp_path, otlp_endpoint=None)
    structlog.contextvars.clear_contextvars()
    structlog.reset_defaults()


@pytest.fixture
def logging_on(settings: Settings) -> Iterator[None]:
    close = configure_logging(settings)
    yield
    close()


def log_lines(settings: Settings) -> list[dict[str, Any]]:
    path = settings.data_dir / "logs" / "threadhaven.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def lines_for(settings: Settings, event: str) -> list[dict[str, Any]]:
    return [line for line in log_lines(settings) if line.get("event") == event]


@pytest.mark.usefixtures("logging_on")
def test_a_log_call_writes_one_json_line(settings: Settings) -> None:

    structlog.get_logger().info("locked.hello")

    [line] = lines_for(settings, "locked.hello")
    assert line["level"] == "info"
    assert line["timestamp"]


@pytest.mark.usefixtures("logging_on")
def test_a_line_inside_a_span_carries_its_trace_and_span_ids(settings: Settings) -> None:
    tracer = TracerProvider().get_tracer("locked")

    with tracer.start_as_current_span("locked.span") as span:
        structlog.get_logger().info("locked.in_span")
    context = span.get_span_context()

    [line] = lines_for(settings, "locked.in_span")
    assert line["trace_id"] == format(context.trace_id, "032x")
    assert line["span_id"] == format(context.span_id, "016x")


@pytest.mark.usefixtures("logging_on")
def test_a_line_outside_a_span_has_no_trace_ids(settings: Settings) -> None:

    structlog.get_logger().info("locked.no_span")

    [line] = lines_for(settings, "locked.no_span")
    assert "trace_id" not in line
    assert "span_id" not in line


@pytest.mark.usefixtures("logging_on")
def test_bound_run_context_appears_on_the_line(settings: Settings) -> None:

    with structlog.contextvars.bound_contextvars(run_id="run-1", step_id="step-1"):
        structlog.get_logger().info("locked.bound")

    [line] = lines_for(settings, "locked.bound")
    assert line["run_id"] == "run-1"
    assert line["step_id"] == "step-1"


@pytest.mark.parametrize("key", ["secret", "password", "token", "api_key", "authorization"])
@pytest.mark.usefixtures("logging_on")
def test_secret_values_are_redacted(settings: Settings, key: str) -> None:
    structlog.get_logger().info("locked.redact", **{key: "hunter2-value"})

    [line] = lines_for(settings, "locked.redact")
    assert line[key] == "***"
    path = settings.data_dir / "logs" / "threadhaven.jsonl"
    assert "hunter2-value" not in path.read_text(encoding="utf-8")


def test_close_releases_the_file_and_reconfiguring_appends(settings: Settings) -> None:
    close: Callable[[], None] = configure_logging(settings)
    structlog.get_logger().info("locked.first")

    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)
        close()
        gc.collect()
    close = configure_logging(settings)
    structlog.get_logger().info("locked.second")
    close()

    events = [line["event"] for line in log_lines(settings)]
    assert events.index("locked.first") < events.index("locked.second")


def test_tracing_is_off_without_an_endpoint(settings: Settings) -> None:
    before = trace.get_tracer_provider()

    provider = configure_tracing(settings)

    assert provider is None
    assert trace.get_tracer_provider() is before
