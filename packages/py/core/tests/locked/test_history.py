"""Locked tests for P0-18: message history validation and the calls still waiting for a result.
P1-03 (ADR-0005): the same rules on LangChain messages; an unanswered call is a ToolTask, and an
invalid call (raw arguments) waits for its result like any other."""

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.tool import invalid_tool_call, tool_call

from threadhaven_core.loop.history import InvalidHistory, unanswered_calls, validate_history


def system() -> AnyMessage:
    return SystemMessage(content="Answer from the notes.")


def user(text: str = "When does my lease renew?") -> AnyMessage:
    return HumanMessage(content=text)


def assistant(*call_ids: str, text: str = "") -> AnyMessage:
    calls = [tool_call(name="kb.search", args={}, id=i) for i in call_ids]
    return AIMessage(content=text, tool_calls=calls)


def tool(call_id: str) -> AnyMessage:
    return ToolMessage(content="result", tool_call_id=call_id)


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

    assert [c["id"] for c in unanswered_calls(messages)] == ["a", "c"]


def test_unanswered_calls_looks_only_at_the_last_assistant_message() -> None:
    messages = [user(), assistant("a"), tool("a"), assistant("b")]

    assert [c["id"] for c in unanswered_calls(messages)] == ["b"]
    assert unanswered_calls([*messages, tool("b")]) == []
    assert unanswered_calls([system(), user()]) == []


def test_an_unanswered_call_carries_its_name_and_arguments_as_json_text() -> None:
    calls = [tool_call(name="kb.search", args={"query": "lease"}, id="a")]
    messages = [user(), AIMessage(content="", tool_calls=calls)]

    assert unanswered_calls(messages) == [
        {"id": "a", "name": "kb.search", "arguments_json": '{"query": "lease"}'}
    ]


def test_an_invalid_call_keeps_its_raw_arguments_and_comes_after_the_valid_ones() -> None:
    raw = '{"query": "lea'
    bad = invalid_tool_call(name="kb.search", args=raw, id="x", error=None)
    good = tool_call(name="kb.search", args={}, id="y")
    messages = [user(), AIMessage(content="", tool_calls=[good], invalid_tool_calls=[bad])]

    assert unanswered_calls(messages) == [
        {"id": "y", "name": "kb.search", "arguments_json": "{}"},
        {"id": "x", "name": "kb.search", "arguments_json": raw},
    ]
    validate_history([*messages, tool("y"), tool("x")])  # an invalid call is answered by id too
