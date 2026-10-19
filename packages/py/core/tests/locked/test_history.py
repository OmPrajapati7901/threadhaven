"""Locked tests for P0-18: message history validation and the calls still waiting for a result."""

import pytest

from threadhaven_contracts.model_io import ChatMessage, ToolCall
from threadhaven_core.loop.history import InvalidHistory, unanswered_calls, validate_history


def call(call_id: str) -> ToolCall:
    return ToolCall(id=call_id, name="kb.search", arguments_json="{}")


def system() -> ChatMessage:
    return ChatMessage(role="system", content="Answer from the notes.")


def user(text: str = "When does my lease renew?") -> ChatMessage:
    return ChatMessage(role="user", content=text)


def assistant(*call_ids: str, text: str = "") -> ChatMessage:
    return ChatMessage(role="assistant", content=text, tool_calls=[call(i) for i in call_ids])


def tool(call_id: str) -> ChatMessage:
    return ChatMessage(role="tool", content="result", tool_call_id=call_id)


def test_a_valid_history_passes() -> None:
    validate_history(
        [
            system(),
            user(),
            assistant(text="An earlier answer."),
            user(),
            assistant("a", "b"),
            tool("b"),
            tool("a"),
            assistant(text="It renews on 1 March."),
        ]
    )


def test_a_history_ending_with_unanswered_calls_is_valid() -> None:
    validate_history([system(), user(), assistant("a", "b"), tool("a")])


def test_a_tool_result_matching_no_call_of_the_preceding_assistant_names_its_index() -> None:
    with pytest.raises(InvalidHistory, match=r"\b3\b"):
        validate_history([system(), user(), assistant("a"), tool("zzz")])


def test_a_tool_result_without_a_preceding_assistant_names_its_index() -> None:
    with pytest.raises(InvalidHistory, match=r"\b2\b"):
        validate_history([system(), user(), tool("a")])


def test_a_message_before_every_call_has_a_result_names_its_index() -> None:
    with pytest.raises(InvalidHistory, match=r"\b4\b"):
        validate_history([system(), user(), assistant("a", "b"), tool("a"), user("And?")])


def test_two_adjacent_assistant_messages_name_the_second_index() -> None:
    with pytest.raises(InvalidHistory, match=r"\b3\b"):
        validate_history([system(), user(), assistant(text="One."), assistant(text="Two.")])


def test_unanswered_calls_returns_only_the_calls_without_results_in_call_order() -> None:
    messages = [system(), user(), assistant("a", "b", "c"), tool("b")]

    assert [c.id for c in unanswered_calls(messages)] == ["a", "c"]


def test_unanswered_calls_looks_only_at_the_last_assistant_message() -> None:
    messages = [user(), assistant("a"), tool("a"), assistant("b")]

    assert [c.id for c in unanswered_calls(messages)] == ["b"]
    assert unanswered_calls([*messages, tool("b")]) == []
    assert unanswered_calls([system(), user()]) == []
