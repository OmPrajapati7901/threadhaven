"""Locked tests for scripts/sync_agents.py (card P0-25). Do not edit; see AGENTS.md."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "sync_agents.py"
REPO_ROOT = Path(__file__).resolve().parents[3]

BEGIN = "# BEGIN GENERATED AGENTS: edit .agents/agents/ and run `just sync-agents`"
END = "# END GENERATED AGENTS"

DEMO = """+++
name = "demo-reviewer"
description = "Reviews demo code. Use for demo changes."
claude_tools = ["Read", "Grep", "Glob", "Bash"]
claude_model = "sonnet"
can_edit = false
codex = true
+++
> Overrides.

## Body
"""

HELPER = """+++
name = "demo-helper"
description = "Fixes demo builds."
claude_tools = ["Read", "Write", "Edit", "Bash"]
claude_model = "sonnet"
can_edit = true
codex = false
+++
Helper body.
"""

CLAUDE = (
    "---\nname: demo-reviewer\ndescription: Reviews demo code. Use for demo changes.\n"
    "tools: Read, Grep, Glob, Bash\nmodel: sonnet\n---\n\n> Overrides.\n\n## Body\n"
)

OPENCODE_PERMISSIONS = (
    "  webfetch: deny\n  bash:\n"
    '    "*": ask\n    "just *": allow\n    "git diff*": allow\n'
    '    "git status*": allow\n    "git log*": allow\n---\n'
)

OPENCODE = (
    '---\ndescription: "Reviews demo code. Use for demo changes."\nmode: subagent\n'
    "permission:\n  edit: deny\n" + OPENCODE_PERMISSIONS + "> Overrides.\n\n## Body\n"
)

CODEX = (
    "sandbox_mode = \"read-only\"\n\ndeveloper_instructions = '''\n> Overrides.\n\n## Body\n'''\n"
)

CONFIG_BEFORE = (
    f"[features]\nmulti_agent = true\n\n{BEGIN}\nstale = true\n{END}\n\n[tail]\nkeep = 1\n"
)

CONFIG_AFTER = (
    f"[features]\nmulti_agent = true\n\n{BEGIN}\n\n"
    '[agents.demo_reviewer]\ndescription = "Reviews demo code. Use for demo changes."\n'
    'config_file = "agents/demo-reviewer.toml"\n\n'
    f"{END}\n\n[tail]\nkeep = 1\n"
)


@pytest.fixture(scope="module")
def sync() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sync_agents", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_agents"] = module
    spec.loader.exec_module(module)
    return module


def make_root(tmp_path: Path, sources: dict[str, str]) -> Path:
    (tmp_path / ".agents" / "agents").mkdir(parents=True)
    for name, text in sources.items():
        (tmp_path / ".agents" / "agents" / f"{name}.md").write_text(text, encoding="utf-8")
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text(CONFIG_BEFORE, encoding="utf-8")
    return tmp_path


def parse(sync: ModuleType, tmp_path: Path, name: str, text: str) -> object:
    path = tmp_path / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    return sync.parse_agent(path)


def test_render_claude_matches_layout(sync: ModuleType, tmp_path: Path) -> None:
    assert sync.render_claude(parse(sync, tmp_path, "demo-reviewer", DEMO)) == CLAUDE


def test_render_opencode_denies_edit_for_read_only_agent(sync: ModuleType, tmp_path: Path) -> None:
    assert sync.render_opencode(parse(sync, tmp_path, "demo-reviewer", DEMO)) == OPENCODE


def test_render_opencode_allows_edit_for_editing_agent(sync: ModuleType, tmp_path: Path) -> None:
    rendered = sync.render_opencode(parse(sync, tmp_path, "demo-helper", HELPER))
    assert rendered == (
        '---\ndescription: "Fixes demo builds."\nmode: subagent\n'
        "permission:\n  edit: allow\n" + OPENCODE_PERMISSIONS + "Helper body.\n"
    )


def test_render_codex_wraps_body_in_literal_string(sync: ModuleType, tmp_path: Path) -> None:
    assert sync.render_codex(parse(sync, tmp_path, "demo-reviewer", DEMO)) == CODEX


def test_codex_config_replaces_only_the_marked_block(sync: ModuleType, tmp_path: Path) -> None:
    specs = [
        parse(sync, tmp_path, "demo-reviewer", DEMO),
        parse(sync, tmp_path, "demo-helper", HELPER),
    ]
    assert sync.render_codex_config(CONFIG_BEFORE, specs) == CONFIG_AFTER


def test_write_then_check_is_clean(sync: ModuleType, tmp_path: Path) -> None:
    root = make_root(tmp_path, {"demo-reviewer": DEMO, "demo-helper": HELPER})

    assert sync.main(["--root", str(root)]) == 0

    assert (root / ".claude/agents/demo-reviewer.md").read_text(encoding="utf-8") == CLAUDE
    assert (root / ".opencode/agents/demo-reviewer.md").read_text(encoding="utf-8") == OPENCODE
    assert (root / ".codex/agents/demo-reviewer.toml").read_text(encoding="utf-8") == CODEX
    assert (root / ".codex/config.toml").read_text(encoding="utf-8") == CONFIG_AFTER
    assert (root / ".claude/agents/demo-helper.md").is_file()
    assert (root / ".opencode/agents/demo-helper.md").is_file()
    assert not (root / ".codex/agents/demo-helper.toml").exists()
    assert sync.main(["--check", "--root", str(root)]) == 0


def test_check_reports_a_hand_edited_file_without_fixing_it(
    sync: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_root(tmp_path, {"demo-reviewer": DEMO})
    assert sync.main(["--root", str(root)]) == 0
    edited = root / ".opencode/agents/demo-reviewer.md"
    edited.write_text("hand edit\n", encoding="utf-8")
    capsys.readouterr()

    assert sync.main(["--check", "--root", str(root)]) == 1

    assert ".opencode/agents/demo-reviewer.md" in capsys.readouterr().err
    assert edited.read_text(encoding="utf-8") == "hand edit\n"


def test_stale_output_is_reported_then_removed(
    sync: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_root(tmp_path, {"demo-reviewer": DEMO})
    assert sync.main(["--root", str(root)]) == 0
    stale = root / ".claude/agents/retired.md"
    stale.write_text("old\n", encoding="utf-8")
    capsys.readouterr()

    assert sync.main(["--check", "--root", str(root)]) == 1
    assert ".claude/agents/retired.md" in capsys.readouterr().err
    assert stale.exists()

    assert sync.main(["--root", str(root)]) == 0
    assert not stale.exists()


INVALID_SOURCES = {
    "name differs from file name": DEMO.replace('name = "demo-reviewer"', 'name = "other"'),
    "unknown key": DEMO.replace("codex = true", "codex = true\ncolor = 1"),
    "missing front matter": "> Body only.\n",
    "triple quote in a codex body": DEMO.replace("## Body", "## Body '''"),
    "codex agent that can edit": DEMO.replace("can_edit = false", "can_edit = true"),
    "description unsafe as plain YAML": DEMO.replace("demo code.", "demo: code."),
}


@pytest.mark.parametrize("text", INVALID_SOURCES.values(), ids=INVALID_SOURCES.keys())
def test_invalid_source_writes_nothing(sync: ModuleType, tmp_path: Path, text: str) -> None:
    root = make_root(tmp_path, {"demo-reviewer": text})

    assert sync.main(["--root", str(root)]) == 2

    assert not (root / ".claude").exists()
    assert not (root / ".opencode").exists()
    assert (root / ".codex/config.toml").read_text(encoding="utf-8") == CONFIG_BEFORE


def test_missing_markers_are_invalid(sync: ModuleType, tmp_path: Path) -> None:
    root = make_root(tmp_path, {"demo-reviewer": DEMO})
    (root / ".codex/config.toml").write_text("[features]\n", encoding="utf-8")

    assert sync.main(["--root", str(root)]) == 2
    assert not (root / ".claude").exists()


def test_empty_source_directory_is_invalid(sync: ModuleType, tmp_path: Path) -> None:
    root = make_root(tmp_path, {})
    assert sync.main(["--root", str(root)]) == 2


def test_repository_agents_are_defined_once_and_in_sync(sync: ModuleType) -> None:
    sources = REPO_ROOT / ".agents" / "agents"
    names = {path.stem for path in sources.glob("*.md")}
    codex_names = {path.stem for path in (REPO_ROOT / ".codex" / "agents").glob("*.toml")}

    assert names == {
        "build-error-resolver",
        "code-reviewer",
        "fastapi-reviewer",
        "python-reviewer",
        "rag-pipeline-reviewer",
        "react-reviewer",
        "security-reviewer",
        "silent-failure-hunter",
        "tdd-guide",
        "type-design-analyzer",
        "typescript-reviewer",
    }
    assert codex_names == names - {"build-error-resolver", "tdd-guide"}
    assert sync.main(["--check", "--root", str(REPO_ROOT)]) == 0
