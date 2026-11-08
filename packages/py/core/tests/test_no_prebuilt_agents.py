"""ADR-0005 decision 1: no core source uses LangGraph's or LangChain's prebuilt agents, which
would call tools without policy.decide() and the registry. import-linter sees external packages
only by their top-level name, so this scans the source tree itself."""

import ast
from pathlib import Path
from typing import Final

import pytest

CORE_SRC: Final = Path(__file__).resolve().parents[1] / "src" / "threadhaven_core"
BANNED_MODULES: Final = ("langgraph.prebuilt", "langchain.agents")
BANNED_NAMES: Final = frozenset({"create_react_agent", "create_agent", "ToolNode"})


def banned_uses(source: str) -> list[str]:
    """Each banned module imported and each banned name imported or referenced."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Import(names=aliases):
                found += [a.name for a in aliases if a.name.startswith(BANNED_MODULES)]
            case ast.ImportFrom(module=module, names=aliases):
                if module and module.startswith(BANNED_MODULES):
                    found.append(module)
                found += [a.name for a in aliases if a.name in BANNED_NAMES]
            case ast.Name(id=name) | ast.Attribute(attr=name) if name in BANNED_NAMES:
                found.append(name)
            case _:
                pass
    return found


def test_no_core_source_names_a_prebuilt_agent() -> None:
    sources = sorted(CORE_SRC.rglob("*.py"))
    assert sources, f"no sources under {CORE_SRC}"

    offenders = {
        str(path.relative_to(CORE_SRC)): uses
        for path in sources
        if (uses := banned_uses(path.read_text(encoding="utf-8")))
    }

    assert offenders == {}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from langgraph.prebuilt import ToolNode", ["langgraph.prebuilt", "ToolNode"]),
        (
            "import langgraph.prebuilt.chat_agent_executor",
            ["langgraph.prebuilt.chat_agent_executor"],
        ),
        ("from langgraph import prebuilt\nprebuilt.create_react_agent()", ["create_react_agent"]),
        ("from somewhere import create_agent", ["create_agent"]),
        ("from langchain.agents import x", ["langchain.agents"]),
        ("node = ToolNode([])", ["ToolNode"]),
        ("from langgraph.graph import StateGraph", []),
        ("tool_node = 1  # our own name", []),
    ],
)
def test_the_scan_finds_each_banned_form(source: str, expected: list[str]) -> None:
    assert banned_uses(source) == expected
