"""Tool effect classes and the result every tool returns to the model."""

from enum import StrEnum
from typing import Any

from pydantic import Field

from threadhaven_contracts.common import Contract


class EffectClass(StrEnum):
    READ_LOCAL = "read_local"
    READ_EXTERNAL = "read_external"
    WRITE_SANDBOX = "write_sandbox"
    NETWORK_EGRESS = "network_egress"
    WRITE_EXTERNAL = "write_external"
    IRREVERSIBLE = "irreversible"
    LEARNING = "learning"


class ToolResult(Contract):
    ok: bool
    content: str  # what the model sees (already wrapped if untrusted)
    truncated: bool = False
    data: dict[str, Any] = Field(
        default_factory=dict[str, Any]
    )  # structured extras, e.g. citations
