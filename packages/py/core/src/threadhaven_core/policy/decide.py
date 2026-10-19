"""P0 policy: only read_local tools run. M3 replaces the body with the plan section 9 table and
widens the signature (grants, taint); the loop's tool step is the only caller."""

from dataclasses import dataclass
from enum import StrEnum

from threadhaven_contracts.tools import EffectClass
from threadhaven_core.interfaces.tools import ToolDefinition


class Decision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"  # ASK arrives with approvals in M3


@dataclass(frozen=True)
class PolicyResult:
    decision: Decision
    reason: str  # sent to the model as the tool result when not allowed


def decide(tool: ToolDefinition) -> PolicyResult:
    if tool.effect is EffectClass.READ_LOCAL:
        return PolicyResult(Decision.ALLOW, f"{tool.name} reads local data")
    reason = (
        f"{tool.name} is not available to this agent. Do not call it again; "
        "answer with the tools you have."
    )
    return PolicyResult(Decision.DENY, reason)
