"""Checks on the message list sent to the model, and the tool calls still waiting for results."""

from collections.abc import Sequence

from threadhaven_contracts.model_io import ChatMessage, ToolCall


class InvalidHistory(ValueError):
    """The message list breaks the assistant/tool pairing rules; a bug, not a model error."""


def validate_history(messages: Sequence[ChatMessage]) -> None:
    """Raise InvalidHistory naming the index of the first message that breaks a rule."""
    open_calls: set[str] = set()  # calls of the nearest preceding assistant without a result
    known_calls: set[str] = set()  # every call of the nearest preceding assistant
    previous: ChatMessage | None = None
    for index, message in enumerate(messages):
        if message.role == "tool":
            if message.tool_call_id not in known_calls:
                raise InvalidHistory(
                    f"message {index}: tool result matches no call of the preceding assistant"
                )
            open_calls.discard(message.tool_call_id)
        elif open_calls:
            raise InvalidHistory(f"message {index}: follows an assistant before all its results")
        elif message.role == "assistant" and previous is not None and previous.role == "assistant":
            raise InvalidHistory(f"message {index}: two adjacent assistant messages")
        if message.role == "assistant":
            known_calls = {call.id for call in message.tool_calls}
            open_calls = set(known_calls)
        previous = message


def unanswered_calls(messages: Sequence[ChatMessage]) -> list[ToolCall]:
    """The calls of the last assistant message that have no tool result yet, in call order."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].role == "assistant":
            answered = {m.tool_call_id for m in messages[index + 1 :] if m.role == "tool"}
            return [call for call in messages[index].tool_calls if call.id not in answered]
    return []
