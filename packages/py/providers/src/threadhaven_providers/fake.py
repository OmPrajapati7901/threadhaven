"""Scripted fake model adapter: replays prepared turns so runtime paths test without a model."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

from pydantic import TypeAdapter

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ModelRequest,
    ProviderError,
    Usage,
)

SleepFn = Callable[[float], Awaitable[None]]
_SCRIPT = TypeAdapter(list[list[ModelEvent]])


class ScriptExhausted(Exception):
    """Raised when stream() is called after every scripted turn has been used."""


class ScriptedAdapter:
    """Replays one scripted turn per ``stream()`` call and records every request it receives.

    ``sleep`` is injected so tests can drive a fake clock instead of waiting on real time.
    """

    requests: list[ModelRequest]

    def __init__(
        self,
        turns: list[list[ModelEvent]],
        *,
        delay_s: float = 0.0,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        self._turns = iter(turns)
        self._delay_s = delay_s
        self._sleep = sleep
        self.requests = []

    @classmethod
    def from_json(
        cls, path: Path, *, delay_s: float = 0.0, sleep: SleepFn = asyncio.sleep
    ) -> ScriptedAdapter:
        """Load ``{"turns": [[event, ...], ...]}``; events are validated as ``ModelEvent``."""
        document = json.loads(path.read_text(encoding="utf-8"))
        turns = _SCRIPT.validate_python(document["turns"])
        return cls(turns, delay_s=delay_s, sleep=sleep)

    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        self.requests.append(request)
        turn = next(self._turns, None)
        if turn is None:
            raise ScriptExhausted("every scripted turn has been used")
        usage_sent = False
        for event in turn:
            if cancel is not None and cancel.is_set():
                if not usage_sent:  # rule 1: exactly one Usage right before Finished
                    yield Usage(input_tokens=0, output_tokens=0)
                yield Finished(reason="cancelled")
                return
            await self._sleep(self._delay_s)
            usage_sent = usage_sent or isinstance(event, Usage)
            yield event
            if isinstance(event, ProviderError):
                return
