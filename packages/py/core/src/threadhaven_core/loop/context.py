"""What the nodes share for one run (the LangGraph run context), and the files tool results
pointed at, which the answer may cite. The messages themselves live in the graph state."""

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

from langchain_core.language_models import BaseChatModel

from threadhaven_contracts.budget import ConnectionLabel
from threadhaven_contracts.events import FileCitation
from threadhaven_contracts.model_io import ToolSchema
from threadhaven_core.budget.guard import BudgetGuard
from threadhaven_core.interfaces.model import ClassifyError
from threadhaven_core.runs.store import RunStore
from threadhaven_core.tools.registry import ToolRegistry


@dataclass(frozen=True)
class RunContext:
    """Passed to every node as `runtime.context`; never stored in a checkpoint."""

    run_id: uuid.UUID
    guard: BudgetGuard
    connection_label: ConnectionLabel
    store: RunStore
    cancel: asyncio.Event
    chat_model: BaseChatModel
    classify_error: ClassifyError
    registry: ToolRegistry
    model: str
    tools: list[ToolSchema]
    max_output_tokens: int
    max_steps: int
    provider_retries: int
    workspace_dir: Path
    clock: Callable[[], float]
    sleep: Callable[[float], Awaitable[None]]


def sources_of(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Citation candidates (FileCitation dumps) from a tool result's `hits`, e.g. kb.search."""
    hits = data.get("hits")
    if not isinstance(hits, list):
        return []
    found: list[dict[str, Any]] = []
    for hit in cast(list[object], hits):
        if not isinstance(hit, dict):
            continue
        entry = cast(dict[str, object], hit)
        file = entry.get("file")
        if isinstance(file, str):
            source = FileCitation(file=file, snippet=str(entry.get("snippet", "")))
            found.append(source.model_dump(mode="json"))
    return found


def citations(sources: Sequence[Mapping[str, Any]], answer: str) -> list[FileCitation]:
    """The source files whose path or name appears in the answer as a whole name (so "a.md"
    does not match "data.md"), first snippet each."""
    cited: dict[str, FileCitation] = {}
    for item in sources:
        source = FileCitation.model_validate(item)
        names = {source.file, PurePosixPath(source.file).name}
        if source.file not in cited and any(_mentions(answer, name) for name in names):
            cited[source.file] = source
    return list(cited.values())


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text) is not None
