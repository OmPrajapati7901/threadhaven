"""Extra tests for P0-18 helpers: argument previews, summaries, sources, citations, backoff."""

import json

from threadhaven_contracts.events import FileCitation
from threadhaven_contracts.model_io import ChatMessage, ToolCall
from threadhaven_contracts.tools import ToolResult
from threadhaven_core.loop.context import Transcript
from threadhaven_core.loop.history import validate_history
from threadhaven_core.loop.model_step import backoff_s
from threadhaven_core.loop.tool_step import MAX_PREVIEW_CHARS, args_preview, summary
from threadhaven_core.policy.decide import Decision, PolicyResult, decide
from threadhaven_tools.workspace import READ_FILE


def test_args_preview_bounds_values_and_ignores_non_objects() -> None:
    long = "x" * (MAX_PREVIEW_CHARS + 50)
    preview = args_preview(json.dumps({"query": long, "k": 3, "deep": {"a": [1, 2]}}))

    assert preview == {"query": "x" * MAX_PREVIEW_CHARS, "k": "3", "deep": '{"a": [1, 2]}'}
    assert args_preview("not json") == {}
    assert args_preview("[1, 2]") == {}


def test_summary_names_the_reason_the_hit_count_or_the_size() -> None:
    assert summary(ToolResult(ok=False, content="file not found")) == "file not found"
    assert summary(ToolResult(ok=True, content="...", data={"hits": [{}, {}]})) == "2 hits"
    assert summary(ToolResult(ok=True, content="abcd")) == "4 characters"


def test_sources_skip_malformed_hits_and_citations_match_paths_or_names() -> None:
    transcript = Transcript([])
    call = ToolCall(id="c1", name="kb.search", arguments_json="{}")
    hits = [{"file": "home/leases.md", "snippet": "renewal"}, {"file": 3}, "junk"]
    transcript.add_tool_result(call, ToolResult(ok=True, content="r", data={"hits": hits}))
    transcript.add_tool_result(call, ToolResult(ok=True, content="r", data={"hits": "none"}))
    transcript.add_tool_result(call, ToolResult(ok=True, content="r", data={"hits": hits[:1]}))

    assert transcript.sources == [FileCitation(file="home/leases.md", snippet="renewal")] * 2
    cited = [FileCitation(file="home/leases.md", snippet="renewal")]
    assert transcript.citations("See leases.md.") == cited
    assert transcript.citations("See home/leases.md.") == cited
    assert transcript.citations("No file named.") == []


def test_a_checkpoint_round_trips_and_older_ones_without_sources_load() -> None:
    transcript = Transcript([ChatMessage(role="user", content="q")])
    transcript.sources.append(FileCitation(file="a.md", snippet="s"))

    assert Transcript.from_checkpoint(transcript.checkpoint()) == transcript
    bare = Transcript.from_checkpoint({"messages": [{"role": "user", "content": "q"}]})
    assert bare.sources == []


def test_model_turns_count_assistant_messages_after_the_last_user_message() -> None:
    messages = [
        ChatMessage(role="user", content="first"),
        ChatMessage(role="assistant", content="old answer"),
        ChatMessage(role="user", content="second"),
        ChatMessage(role="assistant", tool_calls=[ToolCall(id="a", name="t", arguments_json="")]),
        ChatMessage(role="tool", content="r", tool_call_id="a"),
        ChatMessage(role="assistant", content="new answer"),
    ]
    validate_history(messages)

    assert Transcript(messages).model_turns() == 2


def test_backoff_doubles_with_at_most_half_again_of_jitter() -> None:
    for attempt, base in enumerate((1.0, 2.0, 4.0)):
        assert base <= backoff_s(attempt) < base * 1.5


def test_allowed_tools_carry_a_reason_too() -> None:
    assert decide(READ_FILE) == PolicyResult(Decision.ALLOW, "workspace.read_file reads local data")


def test_a_file_name_is_cited_only_as_a_whole_name() -> None:
    transcript = Transcript([])
    call = ToolCall(id="c1", name="kb.search", arguments_json="{}")
    hits = [{"file": "a.md", "snippet": "s"}]
    transcript.add_tool_result(call, ToolResult(ok=True, content="r", data={"hits": hits}))

    assert transcript.citations("See data.md and b.a.md.") == []
    assert transcript.citations("See a.md-old.") == []
    assert [c.file for c in transcript.citations("See (a.md).")] == ["a.md"]
    assert [c.file for c in transcript.citations("a.md: renewal")] == ["a.md"]
