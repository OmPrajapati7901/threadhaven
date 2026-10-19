"""A scripted model adapter that picks its turn from the request, so concurrent runs and
restarted workers each get the right turn (ScriptedAdapter hands turns out in call order)."""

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

type SleepFn = Callable[[float], Awaitable[None]]
_SCRIPT = TypeAdapter(list[list[ModelEvent]])


def turn_index(request: ModelRequest) -> int:
    """The turn a request asks for: how many assistant messages it already holds."""
    return sum(1 for message in request.messages if message.role == "assistant")


class RecoveryAdapter:
    """Plays turn N of the script for a request holding N assistant messages, sleeping
    `delay_s` before each event; implements the ModelAdapter stream rules."""

    def __init__(
        self,
        turns: list[list[ModelEvent]],
        *,
        delay_s: float = 0.0,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        self._turns = turns
        self._delay_s = delay_s
        self._sleep = sleep

    @classmethod
    def from_json(
        cls, path: Path, *, delay_s: float = 0.0, sleep: SleepFn = asyncio.sleep
    ) -> RecoveryAdapter:
        """Load ``{"turns": [[event, ...], ...]}``; events are validated as ``ModelEvent``."""
        document = json.loads(path.read_text(encoding="utf-8"))
        return cls(_SCRIPT.validate_python(document["turns"]), delay_s=delay_s, sleep=sleep)

    async def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]:
        index = turn_index(request)
        if index >= len(self._turns):
            message = f"the script has no turn {index} (it has {len(self._turns)})"
            yield ProviderError(kind="invalid_request", retryable=False, message=message)
            return
        usage_sent = False
        for event in self._turns[index]:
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
