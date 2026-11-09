"""Checks on the message list sent to the model, and the tool calls still waiting for results."""

import json
from collections.abc import Sequence
from typing import TypedDict

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage


class InvalidHistory(ValueError):
    """The message list breaks the assistant/tool pairing rules; a bug, not a model error."""


class ToolTask(TypedDict):
    """One call for the tool node (the payload of a Send). Plain strings, so the checkpointer
    stores it without a registered type; invalid calls keep their raw arguments text."""

    id: str
    name: str
    arguments_json: str


def _call_ids(message: AIMessage) -> list[str]:
    ids = [call["id"] or "" for call in message.tool_calls]
    return ids + [call["id"] or "" for call in message.invalid_tool_calls]


def validate_history(messages: Sequence[AnyMessage]) -> None:
    """Raise InvalidHistory naming the index of the first message that breaks a rule."""
    open_calls: set[str] = set()  # calls of the nearest preceding assistant without a result
    known_calls: set[str] = set()  # every call of the nearest preceding assistant
    previous: AnyMessage | None = None
    for index, message in enumerate(messages):
        if isinstance(message, ToolMessage):
            if message.tool_call_id not in known_calls:
                raise InvalidHistory(
                    f"message {index}: tool result matches no call of the preceding assistant"
                )
            open_calls.discard(message.tool_call_id)
        elif open_calls:
            raise InvalidHistory(f"message {index}: follows an assistant before all its results")
        elif isinstance(message, AIMessage) and isinstance(previous, AIMessage):
            raise InvalidHistory(f"message {index}: two adjacent assistant messages")
        if isinstance(message, AIMessage):
            known_calls = set(_call_ids(message))
            open_calls = set(known_calls)
        previous = message


def unanswered_calls(messages: Sequence[AnyMessage]) -> list[ToolTask]:
    """The calls of the last AI message without a result: valid calls (arguments as JSON text)
    then invalid ones (raw text), each in call order."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AIMessage):
            later = messages[index + 1 :]
            answered = {m.tool_call_id for m in later if isinstance(m, ToolMessage)}
            tasks = [
                ToolTask(id=c["id"] or "", name=c["name"], arguments_json=json.dumps(c["args"]))
                for c in message.tool_calls
            ]
            tasks += [
                ToolTask(id=c["id"] or "", name=c["name"] or "", arguments_json=c["args"] or "")
                for c in message.invalid_tool_calls
            ]
            return [task for task in tasks if task["id"] not in answered]
    return []
