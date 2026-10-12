"""Fail when a source file exceeds 300 lines or a Python function exceeds 50 (AGENTS.md)."""

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

MAX_FILE_LINES = 300
MAX_FUNCTION_LINES = 50
ROOTS = (Path("apps"), Path("packages"), Path("scripts"))
SUFFIXES = frozenset({".py", ".ts", ".tsx"})
# Generated code (the API client, Alembic revisions) does not count (docs/playbook.md section 4).
SKIPPED_DIRS = frozenset({".venv", "__pycache__", "dist", "gen", "node_modules", "versions"})


def source_files() -> Iterator[Path]:
    for root in ROOTS:
        for directory, subdirs, files in root.walk():
            subdirs[:] = sorted(name for name in subdirs if name not in SKIPPED_DIRS)
            for name in sorted(files):
                path = directory / name
                if path.suffix in SUFFIXES:
                    yield path


def long_functions(path: Path, source: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        length = (node.end_lineno or node.lineno) - node.lineno + 1
        if length > MAX_FUNCTION_LINES:
            limit = f"(max {MAX_FUNCTION_LINES})"
            yield f"{path}:{node.lineno}: {node.name}() is {length} lines {limit}"


def violations() -> Iterator[str]:
    for path in source_files():
        source = path.read_text(encoding="utf-8")
        line_count = len(source.splitlines())
        if line_count > MAX_FILE_LINES:
            yield f"{path}: {line_count} lines (max {MAX_FILE_LINES})"
        if path.suffix == ".py":
            yield from long_functions(path, source)


def main() -> int:
    found = list(violations())
    for message in found:
        print(message)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
