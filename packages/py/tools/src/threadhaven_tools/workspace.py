"""Workspace-scoped file tools. Every path is proven to stay inside the workspace."""

import asyncio
import os
import re
import stat
from pathlib import Path
from typing import cast

from pydantic import BaseModel, Field

from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition
from threadhaven_core.interfaces.untrusted import wrap_untrusted

MAX_READ_BYTES = 1024 * 1024
READ_FILE_NAME = "workspace.read_file"

WINDOWS_RESERVED_NAME = re.compile(
    r"(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(\..*)?",
    re.IGNORECASE,
)


class ReadFileArgs(BaseModel):
    path: str = Field(min_length=1, max_length=512, description="Workspace-relative file path")


def workspace_path(root: Path, requested: str) -> Path:
    """Resolve a workspace-relative path, or raise ValueError when it could leave the workspace."""
    # Treat both platform separators consistently before checking components.
    relative = Path(requested.replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("path must be workspace-relative")
    for part in relative.parts:
        if ":" in part or part.endswith((".", " ")) or WINDOWS_RESERVED_NAME.fullmatch(part):
            raise ValueError("path component is not portable")

    resolved_root = root.resolve(strict=True)
    candidate = (resolved_root / relative).resolve(strict=False)
    if not candidate.is_relative_to(resolved_root):
        raise ValueError("path escapes workspace")
    return candidate


def _read_bounded(path: Path) -> bytes:
    """Read at most one byte past the limit from a regular file; never block on a FIFO."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise IsADirectoryError(path.name)
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            return handle.read(MAX_READ_BYTES + 1)
    finally:
        os.close(descriptor)


def _failure(content: str) -> ToolResult:
    return ToolResult(ok=False, content=content)


async def _read_file(args: BaseModel, ctx: ToolContext) -> ToolResult:
    requested = cast(ReadFileArgs, args).path
    try:
        path = workspace_path(ctx.workspace_dir, requested)
        raw = await asyncio.to_thread(_read_bounded, path)
    except ValueError as error:
        return _failure(str(error))
    except FileNotFoundError:
        return _failure("file not found")
    except OSError:
        return _failure("not a readable regular file")
    truncated = len(raw) > MAX_READ_BYTES
    raw = raw[:MAX_READ_BYTES]
    if b"\x00" in raw:
        return _failure("binary file: not read")
    text = raw.decode("utf-8", errors="replace")
    return ToolResult(
        ok=True,
        content=wrap_untrusted(READ_FILE_NAME, text),
        truncated=truncated,
        data={"bytes": len(raw)},
    )


READ_FILE = ToolDefinition(
    name=READ_FILE_NAME,
    version="1",
    description='Read a text file from the workspace, up to 1 MB. Example: {"path": "src/main.py"}',
    args_model=ReadFileArgs,
    effect=EffectClass.READ_LOCAL,
    idempotent=True,
    timeout_s=5,
    handler=_read_file,
)
