"""Reject DNS-rebinding and cross-origin writes: a pure ASGI guard on Host and Origin.

A browser page on another site can send a cookie-bearing request to localhost. The session cookie
is SameSite=Strict, but this guard is a second layer: unknown Host headers get 400 and unsafe
methods carrying a foreign Origin get 403. Requests without Origin (CLI, tests) pass.
"""

from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import Any, Final
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

UNSAFE_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOCAL_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "[::1]"})


def host_without_port(value: str) -> str:
    """Return the lowercase host of a Host header value, keeping IPv6 brackets."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[: value.find("]") + 1] if "]" in value else value
    return value.split(":", 1)[0]


def origin_is_local(origin: str) -> bool:
    """True for http://localhost, http://127.0.0.1 and http://[::1] on any port."""
    try:
        parts = urlsplit(origin)
        host = f"[{parts.hostname}]" if parts.hostname and ":" in parts.hostname else parts.hostname
    except ValueError:
        return False
    return parts.scheme == "http" and host in LOCAL_HOSTS


class OriginGuardMiddleware:
    def __init__(self, app: ASGIApp, allowed_hosts: Iterable[str]) -> None:
        self.app = app
        self.allowed_hosts = frozenset(host.lower() for host in allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {
            key.decode("latin-1"): value.decode("latin-1") for key, value in scope["headers"]
        }
        if host_without_port(headers.get("host", "")) not in self.allowed_hosts:
            await self._reject(400, "Host not allowed", scope, receive, send)
            return
        origin = headers.get("origin")
        if origin is not None and scope["method"] in UNSAFE_METHODS and not origin_is_local(origin):
            await self._reject(403, "Origin not allowed", scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(status: int, detail: str, scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)
