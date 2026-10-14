"""Additional validation and file-safety checks for the P0-25 generator."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SOURCE = """+++
name = "demo-reviewer"
description = "Reviews demo changes."
claude_tools = ["Read", "Bash"]
claude_model = "sonnet"
can_edit = false
codex = true
+++
Reviewer body.
"""


@pytest.fixture(scope="module")
def sync() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "sync_agents.py"
    spec = importlib.util.spec_from_file_location("sync_agents_extra", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_source(root: Path, text: str = SOURCE, name: str = "demo-reviewer") -> Path:
    path = root / ".agents" / "agents" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (SOURCE.replace("\n+++\n", "\n"), "expected closing"),
        (SOURCE.rstrip("\n"), "body must end with a newline"),
        (SOURCE.replace("Reviewer body.\n", ""), "at least 1 character"),
        (
            SOURCE.replace("codex = true", 'codex = true\nbody = "hidden body"'),
            "body must follow the front matter",
        ),
        (SOURCE.replace('name = "demo-reviewer"', 'name = "../escape"'), "should match pattern"),
        (SOURCE.replace('name = "demo-reviewer"', 'name = "broken'), "Illegal character"),
        (SOURCE.replace("+++\n", "+++\r\n", 1), "expected opening"),
    ],
    ids=["unclosed", "no-newline", "empty-body", "body-key", "unsafe-name", "toml", "crlf"],
)
def test_other_invalid_sources_are_rejected(
    sync: ModuleType, tmp_path: Path, text: str, message: str
) -> None:
    path = write_source(tmp_path, text)
    with pytest.raises(ValueError, match=message):
        sync.parse_agent(path)


@pytest.mark.parametrize(
    "key", ["name", "description", "claude_tools", "claude_model", "can_edit", "codex"]
)
def test_every_metadata_key_is_required(sync: ModuleType, tmp_path: Path, key: str) -> None:
    text = "\n".join(line for line in SOURCE.splitlines() if not line.startswith(f"{key} ="))
    path = write_source(tmp_path, text + "\n")
    with pytest.raises(ValueError, match=rf"{key}\n\s+Field required"):
        sync.parse_agent(path)


@pytest.mark.parametrize(
    "description",
    [f"{char}Reviews demo" for char in "\"'[]{}&*!|>%@`"]
    + ["Reviews: demo", "Reviews #demo", "Reviews\ndemo", "Reviews\rdemo"],
)
def test_yaml_unsafe_descriptions_are_rejected(
    sync: ModuleType, tmp_path: Path, description: str
) -> None:
    text = SOURCE.replace('"Reviews demo changes."', json.dumps(description))
    path = write_source(tmp_path, text)
    with pytest.raises(ValueError, match="description is unsafe as plain YAML"):
        sync.parse_agent(path)


def test_non_codex_body_can_contain_triple_quotes(sync: ModuleType, tmp_path: Path) -> None:
    text = SOURCE.replace("codex = true", "codex = false").replace("Reviewer body.", "Body '''.")
    path = write_source(tmp_path, text)
    assert sync.parse_agent(path).body == "Body '''.\n"


def test_missing_source_directory_is_invalid(
    sync: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert sync.main(["--root", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("sync-agents: ")
    assert list(tmp_path.iterdir()) == []


def test_later_invalid_source_preserves_existing_outputs(sync: ModuleType, tmp_path: Path) -> None:
    source = write_source(tmp_path)
    assert sync.main(["--root", str(tmp_path)]) == 0
    outputs = [tmp_path / path for path in sync.expected_files(tmp_path)]
    stale = tmp_path / ".claude/agents/retired.md"
    stale.write_text("keep until validation succeeds\n", encoding="utf-8")
    before = {path: path.read_bytes() for path in [*outputs, stale]}
    source.write_text(SOURCE.replace("demo changes", "updated changes"), encoding="utf-8")
    write_source(tmp_path, "invalid source\n", "z-invalid")

    assert sync.main(["--root", str(tmp_path)]) == 2

    assert {path: path.read_bytes() for path in before} == before


def test_unchanged_outputs_and_unrelated_files_are_preserved(
    sync: ModuleType, tmp_path: Path
) -> None:
    write_source(tmp_path)
    assert sync.main(["--root", str(tmp_path)]) == 0
    expected = sync.expected_files(tmp_path)
    assert all(not path.is_absolute() for path in expected)
    before = {path: (tmp_path / path).stat().st_mtime_ns for path in expected}
    config = tmp_path / ".codex/config.toml"
    config.write_text("unrelated configuration\n", encoding="utf-8")
    unrelated = tmp_path / ".claude/agents/notes.txt"
    unrelated.write_text("keep notes\n", encoding="utf-8")

    assert sync.main(["--root", str(tmp_path)]) == 0

    assert {path: (tmp_path / path).stat().st_mtime_ns for path in expected} == before
    assert config.read_text(encoding="utf-8") == "unrelated configuration\n"
    assert unrelated.read_text(encoding="utf-8") == "keep notes\n"


def test_check_detects_byte_drift_and_leaves_it_unchanged(
    sync: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_source(tmp_path)
    assert sync.main(["--root", str(tmp_path)]) == 0
    edited = tmp_path / ".claude/agents/demo-reviewer.md"
    drift = edited.read_bytes().replace(b"\n", b"\r\n")
    edited.write_bytes(drift)
    capsys.readouterr()

    assert sync.main(["--check", "--root", str(tmp_path)]) == 1

    assert capsys.readouterr().err == "sync-agents: out of date: .claude/agents/demo-reviewer.md\n"
    assert edited.read_bytes() == drift
    assert sync.main(["--root", str(tmp_path)]) == 0
    assert b"\r" not in edited.read_bytes()
