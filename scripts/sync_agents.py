"""Generate the Claude Code, OpenCode and Codex agent files from .agents/agents/ (AGENTS.md)."""

import argparse
import json
import re
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_INVALID = 2
SOURCE_DIR = Path(".agents/agents")


class AgentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    description: str = Field(min_length=1)
    claude_tools: tuple[str, ...] = Field(min_length=1)
    claude_model: str = Field(min_length=1)
    can_edit: bool
    codex: bool
    body: str = Field(min_length=1)


def parse_agent(path: Path) -> AgentSpec:
    source = path.read_text(encoding="utf-8", newline="")
    if not source.startswith("+++\n"):
        raise ValueError(f"{path}: expected opening +++ line")
    header, separator, body = source[4:].partition("\n+++\n")
    if not separator:
        raise ValueError(f"{path}: expected closing +++ line")
    metadata = tomllib.loads(header)
    if "body" in metadata:
        raise ValueError(f"{path}: body must follow the front matter")
    spec = AgentSpec.model_validate(metadata | {"body": body})
    if spec.name != path.stem:
        raise ValueError(f"{path}: name must match the file stem")
    if re.search(r""": | #|[\r\n]|^["'\[\]{}&*!|>%@`]""", spec.description):
        raise ValueError(f"{path}: description is unsafe as plain YAML")
    if spec.codex and spec.can_edit:
        raise ValueError(f"{path}: Codex agents must be read-only")
    if spec.codex and "'''" in spec.body:
        raise ValueError(f"{path}: Codex body cannot contain triple single quotes")
    if not spec.body.endswith("\n"):
        raise ValueError(f"{path}: body must end with a newline")
    return spec


def render_claude(spec: AgentSpec) -> str:
    return (
        f"---\nname: {spec.name}\ndescription: {spec.description}\n"
        f"tools: {', '.join(spec.claude_tools)}\nmodel: {spec.claude_model}\n---\n\n"
        f"{spec.body}"
    )


def render_opencode(spec: AgentSpec) -> str:
    permission = "allow" if spec.can_edit else "deny"
    return (
        f"---\ndescription: {json.dumps(spec.description, ensure_ascii=False)}\n"
        f"mode: subagent\npermission:\n  edit: {permission}\n"
        "  webfetch: deny\n  bash:\n"
        '    "*": ask\n    "just *": allow\n    "git diff*": allow\n'
        '    "git status*": allow\n    "git log*": allow\n---\n'
        f"{spec.body}"
    )


def render_codex(spec: AgentSpec) -> str:
    return (
        f'name = "{spec.name.replace("-", "_")}"\n'
        f"description = {json.dumps(spec.description, ensure_ascii=False)}\n"
        'sandbox_mode = "read-only"\n'
        f"developer_instructions = '''\n{spec.body}'''\n"
    )


def expected_files(root: Path) -> dict[Path, str]:
    sources = sorted((root / SOURCE_DIR).glob("*.md"))
    if not sources:
        raise ValueError(f"no agent sources found in {SOURCE_DIR.as_posix()}")
    expected: dict[Path, str] = {}
    for source in sources:
        spec = parse_agent(source)
        expected[Path(".claude/agents") / f"{spec.name}.md"] = render_claude(spec)
        expected[Path(".opencode/agents") / f"{spec.name}.md"] = render_opencode(spec)
        if spec.codex:
            expected[Path(".codex/agents") / f"{spec.name}.toml"] = render_codex(spec)
    return expected


def stale_files(root: Path, expected: dict[Path, str]) -> list[Path]:
    patterns = (
        (".claude/agents", "*.md"),
        (".opencode/agents", "*.md"),
        (".codex/agents", "*.toml"),
    )
    return sorted(
        path.relative_to(root)
        for directory, pattern in patterns
        for path in (root / directory).glob(pattern)
        if path.relative_to(root) not in expected
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report drift without writing")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    root: Path = args.root
    try:
        expected = expected_files(root)
    except ValueError as error:
        print(f"sync-agents: {error}", file=sys.stderr)
        return EXIT_INVALID
    changed = sorted(
        path
        for path, content in expected.items()
        if not (root / path).is_file() or (root / path).read_bytes() != content.encode("utf-8")
    )
    stale = stale_files(root, expected)
    if args.check:
        for path in changed:
            print(f"sync-agents: out of date: {path.as_posix()}", file=sys.stderr)
        for path in stale:
            print(f"sync-agents: stale: {path.as_posix()}", file=sys.stderr)
        return EXIT_DRIFT if changed or stale else EXIT_OK
    for path in changed:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(expected[path], encoding="utf-8", newline="\n")
    for path in stale:
        (root / path).unlink()
    print(f"sync-agents: wrote {len(changed)} files, removed {len(stale)} stale files")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
