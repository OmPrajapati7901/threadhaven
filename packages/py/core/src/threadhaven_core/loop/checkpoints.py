"""LangGraph's checkpointer on a SQLite file of its own (ADR-0005 decision 2).

The file is separate from the app database, so the saver's writes never contend with the app's
`BEGIN IMMEDIATE` writers (spike S4 saw `setup()` fail on a shared file). The serializer runs in
strict mode: the graph state holds only LangChain messages and plain values, so any other type
in a stored checkpoint is refused instead of being rebuilt.
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph ships no type information; ADR-0005)

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

# The composition roots (apps/api, the recovery worker) name the saver through this alias:
# only core imports langgraph (.importlinter, ADR-0005).
type Checkpointer = BaseCheckpointSaver[Any]


@asynccontextmanager
async def open_checkpointer(path: Path) -> AsyncGenerator[Checkpointer]:
    """Open (creating the folder, the file and its tables) and close the run checkpointer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        saver.serde = JsonPlusSerializer(allowed_msgpack_modules=None)
        await saver.setup()
        yield saver
