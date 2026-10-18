"""Local structured logs and optional OTLP tracing, independent of web frameworks."""

import sys
from collections.abc import Callable
from contextlib import suppress

import structlog
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from structlog.typing import EventDict

from threadhaven_core.settings import Settings


def _add_trace_context(logger: object, method_name: str, event: EventDict) -> EventDict:
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event["trace_id"] = format(context.trace_id, "032x")
        event["span_id"] = format(context.span_id, "016x")
    return event


def _redact(logger: object, method_name: str, event: EventDict) -> EventDict:
    return {
        key: "***" if key in {"secret", "password", "token", "api_key", "authorization"} else value
        for key, value in event.items()
    }


def configure_logging(settings: Settings) -> Callable[[], None]:
    """Append flushed JSON lines and render the same redacted events to the console."""
    wrapper_class = structlog.make_filtering_bound_logger(settings.log_level.lower())
    directory = settings.data_dir / "logs"
    directory.mkdir(parents=True, exist_ok=True)
    log_file = (directory / "threadhaven.jsonl").open("a", encoding="utf-8")
    console = structlog.WriteLogger(file=sys.stderr)
    file_logger = structlog.WriteLogger(file=log_file)
    console_renderer = structlog.dev.ConsoleRenderer(colors=False)
    json_renderer = structlog.processors.JSONRenderer()

    def render_logs(logger: object, method_name: str, event: EventDict) -> EventDict:
        # A failed observer must neither fail a request nor prevent the other sink's write.
        with suppress(OSError, ValueError):
            file_logger.info(str(json_renderer(logger, method_name, event)))
        with suppress(OSError, ValueError):
            console.info(console_renderer(logger, method_name, dict(event)))
        raise structlog.DropEvent

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_trace_context,
            _redact,
            render_logs,
        ],
        wrapper_class=wrapper_class,
        logger_factory=structlog.ReturnLoggerFactory(),
        cache_logger_on_first_use=False,
    )

    def close() -> None:
        structlog.reset_defaults()
        log_file.close()

    return close


def configure_tracing(settings: Settings) -> TracerProvider | None:
    """Install the OTLP exporter only when a local endpoint is configured."""
    if settings.otlp_endpoint is None:
        return None
    provider = TracerProvider()
    exporter = OTLPSpanExporter(endpoint=f"{settings.otlp_endpoint}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return provider
