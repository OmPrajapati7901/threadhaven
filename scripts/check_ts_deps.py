"""Fail when a package.json lists an LLM or MCP SDK (AGENTS.md: clients hold no agent logic)."""

import json
import sys
from collections.abc import Iterator
from pathlib import Path

BANNED_NAMES = frozenset(
    {"ai", "cohere-ai", "groq-sdk", "langchain", "llamaindex", "ollama", "openai"}
)
BANNED_SCOPES = (
    "@ai-sdk/",
    "@anthropic-ai/",
    "@google/genai",
    "@google/generative-ai",
    "@langchain/",
    "@mistralai/",
    "@modelcontextprotocol/",
    "@openai/",
)
# The root manifest plus the workspace packages; .data/ and agent folders are not packages.
ROOTS = (Path("apps"), Path("packages"))
DEPENDENCY_SECTIONS = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
)
SKIPPED_DIRS = frozenset({".git", ".turbo", ".venv", "__pycache__", "dist", "node_modules"})


def package_files(root: Path) -> Iterator[Path]:
    if (root / "package.json").is_file():
        yield root / "package.json"
    for workspace in ROOTS:
        for directory, subdirs, files in (root / workspace).walk():
            subdirs[:] = sorted(name for name in subdirs if name not in SKIPPED_DIRS)
            if "package.json" in files:
                yield directory / "package.json"


def is_banned(name: str) -> bool:
    return name in BANNED_NAMES or name.startswith(BANNED_SCOPES)


def manifest_violations(label: Path, manifest: object) -> Iterator[str]:
    if not isinstance(manifest, dict):
        yield f"{label}: not a JSON object"
        return
    for section in DEPENDENCY_SECTIONS:
        dependencies = manifest.get(section, {})
        if not isinstance(dependencies, dict):
            yield f"{label}: {section} is not an object"
            continue
        for name in sorted(dependencies):
            if is_banned(name):
                yield f"{label}: {section} lists {name}; TypeScript packages hold no LLM or MCP SDK"


def violations(root: Path) -> Iterator[str]:
    for path in package_files(root):
        label = path.relative_to(root)
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            yield f"{label}: cannot read ({error})"
            continue
        yield from manifest_violations(label, manifest)


def main() -> int:
    found = list(violations(Path()))
    for message in found:
        print(message)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
