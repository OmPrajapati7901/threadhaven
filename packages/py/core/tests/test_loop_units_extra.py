"""Extra tests for P0-18 helpers: argument previews, summaries, sources, citations, backoff.
P1-03: sources are FileCitation dumps in the graph state, merged by the add_sources reducer."""

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.tool import tool_call

from threadhaven_contracts.events import FileCitation
from threadhaven_contracts.tools import ToolResult
from threadhaven_core.loop.context import citations, sources_of
from threadhaven_core.loop.graph import add_sources, model_turns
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
    hits = [{"file": "home/leases.md", "snippet": "renewal"}, {"file": 3}, "junk"]
    leases = {"file": "home/leases.md", "snippet": "renewal"}

    assert sources_of({"hits": hits}) == [leases]
    assert sources_of({"hits": "none"}) == []
    assert sources_of({}) == []
    cited = [FileCitation(file="home/leases.md", snippet="renewal")]
    assert citations([leases, leases], "See leases.md.") == cited
    assert citations([leases], "See home/leases.md.") == cited
    assert citations([leases], "No file named.") == []


def test_add_sources_keeps_each_file_once_with_its_first_snippet() -> None:
    first = {"file": "a.md", "snippet": "first"}
    later = {"file": "a.md", "snippet": "later"}
    other = {"file": "b.md", "snippet": "b"}

    assert add_sources([first], [later, other, other]) == [first, other]
    assert add_sources([], []) == []


def test_model_turns_count_assistant_messages_after_the_last_user_message() -> None:
    messages = [
        HumanMessage(content="first"),
        AIMessage(content="old answer"),
        HumanMessage(content="second"),
        AIMessage(content="", tool_calls=[tool_call(name="t", args={}, id="a")]),
        ToolMessage(content="r", tool_call_id="a"),
        AIMessage(content="new answer"),
    ]
    validate_history(messages)

    assert model_turns(messages) == 2


def test_backoff_doubles_with_at_most_half_again_of_jitter() -> None:
    for attempt, base in enumerate((1.0, 2.0, 4.0)):
        assert base <= backoff_s(attempt) < base * 1.5


def test_allowed_tools_carry_a_reason_too() -> None:
    assert decide(READ_FILE) == PolicyResult(Decision.ALLOW, "workspace.read_file reads local data")


def test_a_file_name_is_cited_only_as_a_whole_name() -> None:
    sources = sources_of({"hits": [{"file": "a.md", "snippet": "s"}]})

    assert citations(sources, "See data.md and b.a.md.") == []
    assert citations(sources, "See a.md-old.") == []
    assert [c.file for c in citations(sources, "See (a.md).")] == ["a.md"]
    assert [c.file for c in citations(sources, "a.md: renewal")] == ["a.md"]
