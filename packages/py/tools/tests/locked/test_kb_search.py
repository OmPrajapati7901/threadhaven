"""Locked tests for P0-17: kb.search keyword search over a folder of Markdown and text files."""

import re
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from threadhaven_contracts.tools import EffectClass
from threadhaven_core.interfaces.tools import ToolContext
from threadhaven_tools.kb_search import KbSearchArgs, KeywordIndex, make_kb_search

SAMPLE_KB = Path(__file__).resolve().parent.parent / "fixtures" / "sample_kb"
OPEN = '<untrusted source="kb.search">\n'
CLOSE = "\n</untrusted>"


@pytest.fixture
def index() -> KeywordIndex:
    keyword_index = KeywordIndex()
    keyword_index.index_folder(SAMPLE_KB)
    return keyword_index


def ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(run_id=uuid.uuid4(), tool_call_id="call-1", workspace_dir=tmp_path)


def test_index_folder_returns_the_file_count() -> None:
    assert KeywordIndex().index_folder(SAMPLE_KB) == 5


def test_lease_renewal_date_ranks_leases_first(index: KeywordIndex) -> None:
    hits = index.search("lease renewal date")
    assert hits[0].file == "leases.md"


def test_deductible_ranks_insurance_first(index: KeywordIndex) -> None:
    hits = index.search("deductible")
    assert hits[0].file == "insurance.md"


def test_snippets_contain_the_bracketed_term(index: KeywordIndex) -> None:
    deductible = index.search("deductible")[0]
    assert "[deductible]" in deductible.snippet
    lease = index.search("lease renewal date")[0]
    assert re.search(r"\[(lease|renewal|date)\]", lease.snippet)


def test_score_is_bm25_lower_is_better(index: KeywordIndex) -> None:
    scores = [hit.score for hit in index.search("lease renewal date", k=5)]
    assert scores == sorted(scores)


@pytest.mark.parametrize("query", ["", "   ", "!!!", "...", "-*\"'"])
def test_empty_or_punctuation_query_returns_nothing(index: KeywordIndex, query: str) -> None:
    assert index.search(query) == []


@pytest.mark.parametrize(
    "query",
    [
        '"lease"',
        "lease*",
        "-lease",
        "lease NEAR renewal",
        "NEAR(lease renewal)",
        'a "b',
        "AND OR NOT",
        "(lease",
    ],
)
def test_fts_syntax_in_a_query_does_not_raise(index: KeywordIndex, query: str) -> None:
    index.search(query)


def test_k_limits_results(index: KeywordIndex) -> None:
    query = "the lease deductible oil Lisbon soup"
    assert len(index.search(query, k=2)) == 2
    assert len(index.search(query, k=1)) == 1
    assert len(index.search(query, k=5)) == 5


def test_definition_matches_the_card() -> None:
    tool = make_kb_search(KeywordIndex())
    assert tool.name == "kb.search"
    assert tool.version == "1"
    assert tool.effect is EffectClass.READ_LOCAL
    assert tool.idempotent is True
    assert tool.timeout_s == 5
    assert tool.args_model is KbSearchArgs
    assert "workspace." not in tool.description


async def test_tool_output_is_untrusted_and_data_lists_file_names(
    index: KeywordIndex, tmp_path: Path
) -> None:
    tool = make_kb_search(index)
    result = await tool.handler(KbSearchArgs(query="deductible"), ctx(tmp_path))
    assert result.ok
    assert result.content.startswith(OPEN)
    assert result.content.endswith(CLOSE)
    assert "1. insurance.md: " in result.content
    assert result.data["hits"][0]["file"] == "insurance.md"
    assert set(result.data["hits"][0]) == {"file", "snippet", "score"}


async def test_tool_with_no_match_is_still_ok_and_wrapped(
    index: KeywordIndex, tmp_path: Path
) -> None:
    result = await make_kb_search(index).handler(KbSearchArgs(query="zzzzqqqq"), ctx(tmp_path))
    assert result.ok
    assert result.content.startswith(OPEN)
    assert result.data["hits"] == []


def test_args_are_bounded() -> None:
    with pytest.raises(ValidationError):
        KbSearchArgs(query="")
    with pytest.raises(ValidationError):
        KbSearchArgs(query="x" * 201)
    with pytest.raises(ValidationError):
        KbSearchArgs(query="x", k=0)
    with pytest.raises(ValidationError):
        KbSearchArgs(query="x", k=11)
    assert KbSearchArgs(query="x").k == 5
