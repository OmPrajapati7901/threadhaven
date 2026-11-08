"""What the phase modules share for one run: its dependencies and its growing transcript."""

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, cast

from langchain_core.language_models import BaseChatModel

from threadhaven_contracts.budget import ConnectionLabel
from threadhaven_contracts.events import FileCitation
from threadhaven_contracts.model_io import ChatMessage, ToolCall, ToolSchema
from threadhaven_contracts.tools import ToolResult
from threadhaven_core.budget.guard import BudgetGuard
from threadhaven_core.interfaces.model import ClassifyError
from threadhaven_core.runs.store import RunStore
from threadhaven_core.tools.registry import ToolRegistry


@dataclass(frozen=True)
class RunContext:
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
    provider_retries: int
    workspace_dir: Path
    clock: Callable[[], float]
    sleep: Callable[[float], Awaitable[None]]


def _sources(data: Mapping[str, Any]) -> list[FileCitation]:
    """Citation candidates from a tool result's `hits` ({file, snippet, ...}), e.g. kb.search."""
    hits = data.get("hits")
    if not isinstance(hits, list):
        return []
    found: list[FileCitation] = []
    for hit in cast(list[object], hits):
        if not isinstance(hit, dict):
            continue
        entry = cast(dict[str, object], hit)
        file = entry.get("file")
        if isinstance(file, str):
            found.append(FileCitation(file=file, snippet=str(entry.get("snippet", ""))))
    return found


@dataclass
class Transcript:
    """The messages so far plus the files tool results pointed at; a step's checkpoint."""

    messages: list[ChatMessage]
    sources: list[FileCitation] = field(default_factory=list[FileCitation])

    @classmethod
    def from_checkpoint(cls, data: Mapping[str, Any]) -> Transcript:
        messages = [ChatMessage.model_validate(item) for item in data["messages"]]
        sources = [FileCitation.model_validate(item) for item in data.get("sources", [])]
        return cls(messages, sources)

    def checkpoint(self) -> dict[str, Any]:
        return {
            "messages": [message.model_dump(mode="json") for message in self.messages],
            "sources": [source.model_dump(mode="json") for source in self.sources],
        }

    def add_tool_result(self, call: ToolCall, result: ToolResult) -> None:
        self.messages.append(ChatMessage(role="tool", content=result.content, tool_call_id=call.id))
        self.sources.extend(_sources(result.data))

    def model_turns(self) -> int:
        """Model calls made by this run: assistant messages after the last user message."""
        turns = 0
        for message in reversed(self.messages):
            if message.role == "user":
                break
            turns += message.role == "assistant"
        return turns

    def citations(self, answer: str) -> list[FileCitation]:
        """The source files whose path or name appears in the answer as a whole name (so
        "a.md" does not match "data.md"), first snippet each."""
        cited: dict[str, FileCitation] = {}
        for source in self.sources:
            names = {source.file, PurePosixPath(source.file).name}
            if source.file not in cited and any(_mentions(answer, name) for name in names):
                cited[source.file] = source
        return list(cited.values())


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text) is not None
