"""Locked tests for P0-18: P0 policy allows read_local tools and denies every other effect."""

import pytest
from pydantic import BaseModel

from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition
from threadhaven_core.policy.decide import Decision, decide


class NoArgs(BaseModel):
    pass


async def handler(args: BaseModel, ctx: ToolContext) -> ToolResult:
    return ToolResult(ok=True, content="")


def tool(name: str, effect: EffectClass) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        version="1",
        description="A tool. Example: {}",
        args_model=NoArgs,
        effect=effect,
        idempotent=True,
        timeout_s=5,
        handler=handler,
    )


def test_read_local_is_allowed() -> None:
    assert decide(tool("kb.search", EffectClass.READ_LOCAL)).decision is Decision.ALLOW


@pytest.mark.parametrize("effect", [e for e in EffectClass if e is not EffectClass.READ_LOCAL])
def test_every_other_effect_is_denied_with_a_reason_naming_the_tool(effect: EffectClass) -> None:
    result = decide(tool("mail.send", effect))

    assert result.decision is Decision.DENY
    assert result.reason == (
        "mail.send is not available to this agent. Do not call it again; "
        "answer with the tools you have."
    )
