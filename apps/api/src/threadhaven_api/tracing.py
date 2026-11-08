"""Optional Langfuse callbacks built explicitly from Keychain refs at the composition root."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, override

import structlog
from langchain_core.callbacks import BaseCallbackHandler
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from opentelemetry.sdk.trace import TracerProvider

from threadhaven_api import wiring
from threadhaven_core.loop.redact import redact_keys
from threadhaven_core.settings import Settings

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Tracing:
    callbacks: list[BaseCallbackHandler]
    flush: Callable[[], None]


def mask_keys(*, data: Any, **kwargs: Any) -> Any:  # noqa: ANN401 (Langfuse MaskFunction)
    """Mask key-like strings while keeping full content and container shapes."""
    if isinstance(data, str):
        return redact_keys(data)
    if isinstance(data, dict):
        return {mask_keys(data=key): mask_keys(data=value) for key, value in data.items()}
    if isinstance(data, list):
        return [mask_keys(data=value) for value in data]
    if isinstance(data, tuple):
        return tuple(mask_keys(data=value) for value in data)
    return data


class MaskedErrorsHandler(CallbackHandler):
    """Langfuse's handler with key-like text redacted from error messages. Langfuse's mask
    covers input, output and metadata only; the status message (str(error), which a vendor
    error can fill with part of a rejected key) also becomes the OTel span status, which
    export-stage masking cannot change."""

    @override
    def _get_error_level_and_status_message(
        self, error: BaseException
    ) -> tuple[Literal["DEFAULT", "ERROR"], str]:
        level, message = super()._get_error_level_and_status_message(error)
        return level, redact_keys(message)


def _key(ref: str | None, setting: str, read_key: Callable[[str | None], str]) -> str:
    if not ref:
        raise ValueError(f"{setting} is required for langfuse")
    try:
        key = read_key(ref)
    except ValueError as error:
        raise ValueError(f"Keychain lookup failed for {setting}") from error
    if not key or key == wiring.LOCAL_KEY:
        raise ValueError(f"{setting} is required for langfuse")
    return key


def build_tracing(
    settings: Settings, *, read_key: Callable[[str | None], str] = wiring.read_key
) -> Tracing:
    """Build the configured observer; misconfiguration fails startup, export never fails a run."""
    if not settings.trace_backends:
        return Tracing(callbacks=[], flush=lambda: None)
    public_key = _key(settings.langfuse_public_key_ref, "langfuse_public_key_ref", read_key)
    secret_key = _key(settings.langfuse_secret_key_ref, "langfuse_secret_key_ref", read_key)
    try:
        client = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=settings.langfuse_base_url,
            tracer_provider=TracerProvider(),
            mask=mask_keys,
        )
        handler = MaskedErrorsHandler(public_key=public_key)
    except Exception as error:
        raise RuntimeError("failed to initialize langfuse tracing") from error

    def flush() -> None:
        try:
            client.flush()
        except Exception:
            log.warning("langfuse.flush_failed")

    return Tracing(callbacks=[handler], flush=flush)
