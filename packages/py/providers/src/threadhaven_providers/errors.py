"""Keep vendor exception types behind the providers boundary."""

import anthropic
import httpx
import openai

from threadhaven_contracts.model_io import ProviderError
from threadhaven_providers.scripted_chat import ScriptedProviderError

MESSAGE_LIMIT = 500
SERVER_ERROR_STATUS = 500


def classify_error(exc: BaseException) -> ProviderError | None:
    """Translate known provider failures; leave internal failures and cancellation unclassified."""
    match exc:
        case ScriptedProviderError():
            return exc.error
        case openai.RateLimitError() | anthropic.RateLimitError():
            kind, retryable = "rate_limit", True
        case openai.APITimeoutError() | anthropic.APITimeoutError() | httpx.TimeoutException():
            kind, retryable = "timeout", True
        case openai.APIConnectionError() | anthropic.APIConnectionError() | httpx.HTTPError():
            kind, retryable = "connection", True
        case (
            openai.AuthenticationError()
            | openai.PermissionDeniedError()
            | anthropic.AuthenticationError()
            | anthropic.PermissionDeniedError()
        ):
            kind, retryable = "auth", False
        case anthropic.OverloadedError():
            kind, retryable = "server", True
        case openai.APIStatusError() | anthropic.APIStatusError() if (
            exc.status_code >= SERVER_ERROR_STATUS
        ):
            kind, retryable = "server", True
        case openai.APIStatusError() | anthropic.APIStatusError():
            kind, retryable = "invalid_request", False
        case openai.APIError() | anthropic.APIError():  # e.g. an error event inside the stream (P0)
            kind, retryable = "server", True
        case _:
            return None
    return ProviderError(
        kind=kind, retryable=retryable, message=(str(exc) or type(exc).__name__)[:MESSAGE_LIMIT]
    )
