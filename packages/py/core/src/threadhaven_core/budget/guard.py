"""Budget enforcement independent of persistence and provider calls."""

import json
from collections.abc import Callable, Sequence
from typing import Any, Final

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from pydantic_core import to_json

from threadhaven_contracts.budget import BudgetLimit, RunBudget
from threadhaven_contracts.model_io import ToolSchema, Usage

_ROLES: Final = {"human": "user", "ai": "assistant"}  # LangChain message type -> P0 role


class BudgetExceeded(Exception):
    def __init__(self, limit: BudgetLimit, message: str) -> None:
        super().__init__(message)
        self.limit: BudgetLimit = limit


def estimate_tokens(text: str) -> int:
    """Approximate tokens as len(text) // 4 + 1; always positive and monotonic in length."""
    return len(text) // 4 + 1


class BudgetGuard:
    def __init__(
        self,
        budget: RunBudget,
        *,
        clock: Callable[[], float],
        started_at: float,
        tokens_used: int = 0,
    ) -> None:
        self._budget, self._tokens_used = budget, tokens_used
        self._clock, self._started_at = clock, started_at

    def check_before_call(
        self, *, prompt_tokens: int, max_output_tokens: int, steps_used: int
    ) -> None:
        budget = self._budget
        if steps_used + 1 > budget.max_steps:
            message = f"steps budget ({budget.max_steps}) reached: {steps_used} model calls made"
            raise BudgetExceeded("steps", message)
        if self._tokens_used + prompt_tokens + max_output_tokens > budget.max_total_tokens:
            message = (
                f"tokens budget ({budget.max_total_tokens}) would be exceeded: "
                f"{self._tokens_used} used + {prompt_tokens} prompt + {max_output_tokens} output"
            )
            raise BudgetExceeded("tokens", message)
        elapsed = self._clock() - self._started_at
        if elapsed > budget.max_wall_seconds:
            message = f"wall_seconds budget ({budget.max_wall_seconds}) passed: {elapsed:.1f}s"
            raise BudgetExceeded("wall_seconds", message)

    def record(self, usage: Usage) -> None:
        self._tokens_used += usage.input_tokens + usage.output_tokens

    @property
    def tokens_used(self) -> int:
        return self._tokens_used

    @property
    def tokens_remaining(self) -> int:
        return max(0, self._budget.max_total_tokens - self._tokens_used)


def prompt_json(messages: Sequence[BaseMessage], tools: Sequence[ToolSchema]) -> str:
    """The text the prompt estimate measures: byte for byte the JSON P0 and P1-02 measured
    (``ModelRequest(...).model_dump_json(include={"messages", "tools"})``), rebuilt from
    LangChain messages so the budget's behaviour does not move (owner decision, P1-03)."""
    document = {
        "messages": [_message_fields(message) for message in messages],
        "tools": [tool.model_dump(mode="json") for tool in tools],
    }
    return to_json(document).decode()


def _message_fields(message: BaseMessage) -> dict[str, Any]:
    tool_calls: list[dict[str, str]] = []
    if isinstance(message, AIMessage):
        tool_calls = [
            {"id": c["id"] or "", "name": c["name"], "arguments_json": json.dumps(c["args"])}
            for c in message.tool_calls
        ]
        tool_calls += [
            {"id": c["id"] or "", "name": c["name"] or "", "arguments_json": c["args"] or ""}
            for c in message.invalid_tool_calls
        ]
    return {
        "role": _ROLES.get(message.type, message.type),
        "content": message.text,
        "tool_call_id": message.tool_call_id if isinstance(message, ToolMessage) else None,
        "tool_calls": tool_calls,
    }
