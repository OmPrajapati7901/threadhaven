"""Delta coalescing: at most one message.delta event per interval (plan section 8)."""

import time
from collections.abc import Awaitable, Callable
from typing import Final

# Float clocks drift (0.15 - 0.10 < 0.05); a due time this close counts as reached.
_TOLERANCE_S: Final = 1e-9


class DeltaCoalescer:
    """Buffers text and flushes at most every interval_s, plus a final flush."""

    def __init__(
        self,
        flush: Callable[[str], Awaitable[None]],
        *,
        interval_s: float = 0.05,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._flush = flush
        self._interval_s = interval_s
        self._clock = clock
        self._last = clock()
        self._buffer: list[str] = []

    async def add(self, text: str) -> None:
        self._buffer.append(text)
        now = self._clock()
        if now - self._last >= self._interval_s - _TOLERANCE_S:
            self._last = now
            await self._drain()

    async def close(self) -> None:
        """The final flush; does nothing when nothing is buffered."""
        await self._drain()

    async def _drain(self) -> None:
        text = "".join(self._buffer)
        self._buffer.clear()
        if text:
            await self._flush(text)
