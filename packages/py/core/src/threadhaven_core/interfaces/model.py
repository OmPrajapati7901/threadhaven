"""The protocol every model adapter implements; the loop depends on it, providers implement it.

Stream rules (``threadhaven_providers.testing.assert_adapter_contract`` enforces them):

1. Zero or more ``TextDelta`` and ``ToolCallReady`` events, then exactly one ``Usage``, then
   exactly one ``Finished``.
2. A failure yields exactly one ``ProviderError`` and nothing after it.
3. Each ``ToolCallReady.call.arguments_json`` is the complete text; adapters never emit partial
   calls.
4. When ``cancel`` is set, the stream yields ``Finished(reason="cancelled")`` within 1 s and stops.
5. Adapters never retry; the runtime owns retries and fallback.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Protocol

from threadhaven_contracts.model_io import ModelEvent, ModelRequest


class ModelAdapter(Protocol):
    def stream(
        self, request: ModelRequest, *, cancel: asyncio.Event | None = None
    ) -> AsyncIterator[ModelEvent]: ...
