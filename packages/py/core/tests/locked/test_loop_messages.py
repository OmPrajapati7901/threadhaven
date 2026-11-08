"""Locked tests for P1-02 (ADR-0005): ChatMessage <-> LangChain messages. The checkpoint keeps
ChatMessage, the graph state keeps LangChain messages, so a resume depends on this round trip."""

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from threadhaven_contracts.model_io import ChatMessage, ToolCall
from threadhaven_core.loop.messages import from_langchain, to_langchain

SEARCH = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "lease renewal"}')
READ = ToolCall(id="c2", name="workspace.read_file", arguments_json='{"path": "leases.md"}')
EMPTY = ToolCall(id="c3", name="notes.find", arguments_json="{}")
BROKEN = ToolCall(id="c4", name="kb.search", arguments_json='{"query": "lea')
NOT_OBJECT = ToolCall(id="c5", name="kb.search", arguments_json="[1, 2]")

HISTORY = [
    ChatMessage(role="system", content="You answer from notes."),
    ChatMessage(role="user", content="When does my lease renew?"),
    ChatMessage(role="assistant", content="Searching.", tool_calls=[SEARCH, READ]),
    ChatMessage(role="tool", content="1. leases.md", tool_call_id="c1"),
    ChatMessage(role="tool", content="The renewal date is 1 March.", tool_call_id="c2"),
    ChatMessage(role="assistant", content="", tool_calls=[EMPTY, BROKEN, NOT_OBJECT]),
    ChatMessage(role="tool", content="ok", tool_call_id="c3"),
    ChatMessage(role="tool", content="bad arguments", tool_call_id="c4"),
    ChatMessage(role="tool", content="bad arguments", tool_call_id="c5"),
    ChatMessage(role="assistant", content="It renews on 1 March, see leases.md."),
    ChatMessage(role="user", content="Thanks."),
]


def test_the_round_trip_is_identity_for_the_p0_history() -> None:
    assert from_langchain(to_langchain(HISTORY)) == HISTORY


def test_each_role_becomes_its_langchain_message_type() -> None:
    converted = to_langchain(HISTORY[:4])

    assert [type(m) for m in converted] == [SystemMessage, HumanMessage, AIMessage, ToolMessage]
    assistant, tool = converted[2], converted[3]
    assert isinstance(assistant, AIMessage)
    assert [(c["id"], c["name"], c["args"]) for c in assistant.tool_calls] == [
        ("c1", "kb.search", {"query": "lease renewal"}),
        ("c2", "workspace.read_file", {"path": "leases.md"}),
    ]
    assert isinstance(tool, ToolMessage)
    assert tool.tool_call_id == "c1"


def test_arguments_that_are_not_an_object_stay_raw_invalid_calls() -> None:
    (assistant,) = to_langchain([HISTORY[5]])

    assert isinstance(assistant, AIMessage)
    assert [c["id"] for c in assistant.tool_calls] == ["c3"]
    raw = [(c["id"], c["args"]) for c in assistant.invalid_tool_calls]
    assert raw == [("c4", '{"query": "lea'), ("c5", "[1, 2]")]


def test_other_spacing_comes_back_normalised() -> None:
    compact = ChatMessage(
        role="assistant",
        tool_calls=[ToolCall(id="c1", name="kb.search", arguments_json='{"query":"lease"}')],
    )

    (back,) = from_langchain(to_langchain([compact]))

    assert back.tool_calls[0].arguments_json == '{"query": "lease"}'


def test_valid_calls_come_before_invalid_ones() -> None:
    mixed = ChatMessage(role="assistant", tool_calls=[BROKEN, SEARCH])

    (back,) = from_langchain(to_langchain([mixed]))

    assert [call.id for call in back.tool_calls] == ["c1", "c4"]


def test_content_blocks_are_read_as_plain_text() -> None:
    blocks = AIMessage(
        content=[
            {"type": "text", "text": "It renews "},
            {"type": "text", "text": "on 1 March."},
        ],
        tool_calls=[{"name": "kb.search", "args": {"query": "lease"}, "id": "c9"}],
    )

    (message,) = from_langchain([blocks])

    assert message == ChatMessage(
        role="assistant",
        content="It renews on 1 March.",
        tool_calls=[ToolCall(id="c9", name="kb.search", arguments_json='{"query": "lease"}')],
    )
