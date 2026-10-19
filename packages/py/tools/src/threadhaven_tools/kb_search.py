"""kb.search: keyword search over the Markdown and text files in one folder (SQLite FTS5)."""

import re
import sqlite3
from pathlib import Path
from typing import cast

from pydantic import BaseModel, Field

from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition
from threadhaven_core.interfaces.untrusted import wrap_untrusted
from threadhaven_tools.workspace import workspace_path

KB_SEARCH_NAME = "kb.search"
KB_SUFFIXES = (".md", ".txt")
MAX_FILE_BYTES = 1024 * 1024
SNIPPET_TOKENS = 20
_WORD = re.compile(r"\w+")


class KbHit(BaseModel):
    file: str  # path relative to the indexed folder
    snippet: str  # FTS5 snippet() with [ and ] around matches, max ~20 tokens
    score: float  # bm25 score, lower is better


def _read_text(folder: Path, path: Path) -> tuple[str, str] | None:
    """The (relative name, text) of a regular file proven to stay inside folder, else None."""
    relative = path.relative_to(folder).as_posix()
    try:
        resolved = workspace_path(folder, relative)
        if not resolved.is_file():
            return None
        with resolved.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES)
    except ValueError, OSError:
        return None
    if b"\x00" in raw:
        return None
    return relative, raw.decode("utf-8", errors="replace")


class KeywordIndex:
    def __init__(self, db_path: str = ":memory:") -> None:
        # Built once (possibly in a worker thread at start-up), then searched from the event
        # loop; callers never use it from two threads at once, so the thread check is off.
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._closed = False
        # The file name is stored but not searchable, so a query never matches "md" or a name.
        self._db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS kb USING fts5(file UNINDEXED, body)")

    def close(self) -> None:
        """Close the connection; later calls do nothing."""
        if not self._closed:
            self._closed = True
            self._db.close()

    def __del__(self) -> None:
        # Callers hold the index for the life of the process; close it so GC never warns.
        if hasattr(self, "_closed"):
            self.close()

    def index_folder(self, folder: Path) -> int:
        """Replace the index with the *.md and *.txt files under folder; return the file count."""
        root = folder.resolve(strict=True)
        documents = [
            document
            for path in sorted(root.rglob("*"))
            if path.suffix.lower() in KB_SUFFIXES and (document := _read_text(root, path))
        ]
        with self._db:
            self._db.execute("DELETE FROM kb")
            self._db.executemany("INSERT INTO kb (file, body) VALUES (?, ?)", documents)
        return len(documents)

    def search(self, query: str, k: int = 5) -> list[KbHit]:
        tokens = _WORD.findall(query)
        if not tokens:
            return []
        match = " OR ".join(f'"{token}"' for token in tokens)
        rows = self._db.execute(
            "SELECT file, snippet(kb, 1, '[', ']', '...', ?), bm25(kb) "
            "FROM kb WHERE kb MATCH ? ORDER BY bm25(kb) LIMIT ?",
            (SNIPPET_TOKENS, match, k),
        ).fetchall()
        return [KbHit(file=file, snippet=snippet, score=score) for file, snippet, score in rows]


class KbSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=200, description="Words to look for")
    k: int = Field(default=5, ge=1, le=10, description="Maximum number of hits")


def make_kb_search(index: KeywordIndex) -> ToolDefinition:
    async def handler(args: BaseModel, ctx: ToolContext) -> ToolResult:
        del ctx
        arguments = cast(KbSearchArgs, args)
        hits = index.search(arguments.query, arguments.k)
        lines = [
            f"{number}. {hit.file}: {' '.join(hit.snippet.split())}"
            for number, hit in enumerate(hits, start=1)
        ]
        return ToolResult(
            ok=True,
            content=wrap_untrusted(KB_SEARCH_NAME, "\n".join(lines)),
            data={"hits": [hit.model_dump() for hit in hits]},
        )

    return ToolDefinition(
        name=KB_SEARCH_NAME,
        version="1",
        description=(
            "Search the knowledge-base notes by keyword and return the best matching snippets "
            'with file names. Example: {"query": "lease renewal date", "k": 3}'
        ),
        args_model=KbSearchArgs,
        effect=EffectClass.READ_LOCAL,
        idempotent=True,
        timeout_s=5,
        handler=handler,
    )
