"""The protocol the run supervisor drives; the agent runtime (P0-18) implements it."""

import asyncio
import uuid
from typing import Protocol


class UnsupportedCheckpoint(Exception):
    """The run's stored state has a version this executor does not read; the supervisor fails
    the run with reason "unsupported_checkpoint" instead of resuming it."""


class RunExecutor(Protocol):
    async def execute(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, *, cancel: asyncio.Event
    ) -> None:
        """Drive the run to a terminal state through RunStore. Must be safe to call again after
        a crash at any await point: the executor discards the run's unfinished steps first
        (P0-12), resumes from its own stored state (P1-03, LangGraph's checkpointer) and commits
        the final message and the terminal state together (P0-18)."""
        ...
