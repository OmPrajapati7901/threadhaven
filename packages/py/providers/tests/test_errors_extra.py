"""Every vendor classification branch, including subclass precedence and message bounds."""

import asyncio
from types import ModuleType
from typing import Any, cast

import anthropic
import httpx
import openai
import pytest

from threadhaven_contracts.model_io import ProviderError
from threadhaven_providers.errors import classify_error
from threadhaven_providers.scripted_chat import ScriptedProviderError


@pytest.mark.parametrize("vendor", [openai, anthropic], ids=["openai", "anthropic"])
@pytest.mark.parametrize(
    ("name", "status", "kind", "retryable"),
    [
        ("RateLimitError", 429, "rate_limit", True),
        ("AuthenticationError", 401, "auth", False),
        ("PermissionDeniedError", 403, "auth", False),
        ("APIStatusError", 499, "invalid_request", False),
        ("APIStatusError", 500, "server", True),
    ],
)
def test_vendor_status_errors(
    vendor: ModuleType, name: str, status: int, kind: str, retryable: bool
) -> None:
    request = httpx.Request("POST", "https://fake.test/messages")
    response = httpx.Response(status, request=request)
    error = getattr(vendor, name)("failure", response=response, body=None)

    classified = classify_error(error)

    assert classified is not None
    assert (classified.kind, classified.retryable, classified.message) == (
        kind,
        retryable,
        "failure",
    )


def test_anthropic_overloaded_is_a_server_error() -> None:
    # Anthropic 2.x types its transport as httpx2; these HTTP message fields are compatible.
    response = httpx.Response(529, request=httpx.Request("POST", "https://fake.test/messages"))
    error = anthropic.OverloadedError("busy", response=cast("Any", response), body=None)

    assert classify_error(error) == ProviderError(kind="server", retryable=True, message="busy")


@pytest.mark.parametrize("vendor", [openai, anthropic], ids=["openai", "anthropic"])
@pytest.mark.parametrize(
    ("name", "kind"), [("APITimeoutError", "timeout"), ("APIConnectionError", "connection")]
)
def test_vendor_transport_errors(vendor: ModuleType, name: str, kind: str) -> None:
    error = getattr(vendor, name)(request=httpx.Request("POST", "https://fake.test/messages"))

    classified = classify_error(error)

    assert classified is not None
    assert (classified.kind, classified.retryable) == (kind, True)


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("offline"), "connection"),
        (httpx.HTTPError("http failure"), "connection"),
    ],
)
def test_direct_httpx_errors(error: httpx.HTTPError, kind: str) -> None:
    classified = classify_error(error)

    assert classified is not None
    assert (classified.kind, classified.retryable, classified.message) == (kind, True, str(error))


def test_scripted_error_preserves_the_event_identity() -> None:
    event = ProviderError(kind="auth", retryable=False, message="denied")

    assert classify_error(ScriptedProviderError(event)) is event


@pytest.mark.parametrize(("message", "expected"), [("", "HTTPError"), ("x" * 501, "x" * 500)])
def test_error_description_fallback_and_limit(message: str, expected: str) -> None:
    error = classify_error(httpx.HTTPError(message))

    assert error is not None
    assert error.message == expected


STREAM_REQUEST = httpx.Request("POST", "http://fake.test/v1/chat/completions")


@pytest.mark.parametrize(
    "api_error",
    [
        openai.APIError("error event in the stream", STREAM_REQUEST, body=None),
        anthropic.APIError("error event in the stream", cast("Any", STREAM_REQUEST), body=None),
    ],
)
def test_a_bare_vendor_api_error_is_a_retryable_server_error(api_error: Exception) -> None:
    error = classify_error(api_error)

    assert error is not None
    assert (error.kind, error.retryable) == ("server", True)


@pytest.mark.parametrize(
    "error", [ValueError("bug"), asyncio.CancelledError(), KeyboardInterrupt()]
)
def test_internal_errors_and_cancellation_are_unclassified(error: BaseException) -> None:
    assert classify_error(error) is None
