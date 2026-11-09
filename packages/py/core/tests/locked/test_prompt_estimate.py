"""Locked tests for P1-03 (owner decision 2026-11-08): the budget's prompt estimate stays
byte-identical after ChatMessage and ModelRequest leave contracts. The fixture holds the JSON the
P1-02 code produced (ModelRequest.model_dump_json(include={"messages", "tools"})) for
representative histories and the P0 tool schemas; prompt_json must reproduce it exactly."""

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import messages_from_dict

from threadhaven_contracts.model_io import ToolSchema
from threadhaven_core.budget.guard import estimate_tokens, prompt_json

FIXTURE = Path(__file__).parent / "fixtures" / "prompt_estimate.json"
DOCUMENT: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
TOOLS = [ToolSchema.model_validate(tool) for tool in DOCUMENT["tools"]]
CASES: dict[str, dict[str, Any]] = DOCUMENT["cases"]


def test_the_fixture_covers_every_message_shape() -> None:
    assert set(CASES) >= {
        "text_only",
        "unicode_and_quotes",
        "one_tool_round",
        "parallel_calls_with_text",
        "invalid_arguments",
        "multi_turn_history",
    }
    assert [tool.name for tool in TOOLS] == ["kb.search", "workspace.read_file"]


@pytest.mark.parametrize("name", sorted(CASES))
def test_prompt_json_reproduces_the_p1_02_request_json_byte_for_byte(name: str) -> None:
    case = CASES[name]
    messages = messages_from_dict(case["messages"])

    produced = prompt_json(messages, TOOLS)

    assert produced == case["expected_json"]
    assert estimate_tokens(produced) == estimate_tokens(case["expected_json"])
