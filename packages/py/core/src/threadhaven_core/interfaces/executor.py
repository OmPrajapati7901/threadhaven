"""The protocol the run supervisor drives; the agent runtime (P0-18) implements it."""

import asyncio
import uuid
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from threadhaven_core.runs.store import Checkpoint


class RunExecutor(Protocol):
    async def execute(
        self,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        *,
        resume: Checkpoint | None,
        cancel: asyncio.Event,
    ) -> None:
        """Drive the run to a terminal state through RunStore. Must be safe to call again
        with the last checkpoint after a crash at any await point: the executor discards the
        run's unfinished steps first (P0-12) and commits the final message and the terminal
        state together (P0-18)."""
        ...
