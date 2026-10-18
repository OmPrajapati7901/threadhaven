"""The types a tool imports from core: its call context and its definition."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from threadhaven_contracts.tools import EffectClass, ToolResult


@dataclass(frozen=True)
class ToolContext:
    run_id: uuid.UUID
    tool_call_id: str  # stable when a call is re-run after a crash; idempotency keys use it
    workspace_dir: Path


Handler = Callable[[BaseModel, ToolContext], Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolDefinition:
    name: str  # dotted, e.g. "workspace.read_file"
    version: str  # bump when behaviour changes
    description: str  # one sentence plus one example call; never names another tool
    args_model: type[BaseModel]
    effect: EffectClass
    idempotent: bool
    timeout_s: float
    handler: Handler
