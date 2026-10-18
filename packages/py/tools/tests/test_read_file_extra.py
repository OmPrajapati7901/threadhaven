"""Extra branch tests for workspace.read_file: hard links and the post-open descriptor check."""

import os
import uuid
from pathlib import Path

import pytest

from threadhaven_contracts.tools import ToolResult
from threadhaven_core.interfaces.tools import ToolContext
from threadhaven_tools import workspace
from threadhaven_tools.workspace import READ_FILE, ReadFileArgs


@pytest.fixture
def work(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    (root / "ok.txt").write_text("fine", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside secret", encoding="utf-8")
    return root


async def read(root: Path, path: str) -> ToolResult:
    ctx = ToolContext(run_id=uuid.uuid4(), tool_call_id="c", workspace_dir=root)
    return await READ_FILE.handler(ReadFileArgs(path=path), ctx)


async def test_a_hard_link_to_a_file_outside_is_refused(work: Path) -> None:
    os.link(work.parent / "outside.txt", work / "linked.txt")
    result = await read(work, "linked.txt")
    assert not result.ok
    assert result.content == "file has several hard links: not read"
    assert "secret" not in result.content


async def test_the_descriptor_path_is_checked_after_open(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def outside(descriptor: int) -> Path:
        return work.parent / "outside.txt"

    monkeypatch.setattr(workspace, "_fd_path", outside)
    result = await read(work, "ok.txt")
    assert not result.ok
    assert result.content == "path escapes workspace"


async def test_an_unknown_descriptor_path_fails_closed(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unknown(descriptor: int) -> None:
        return None

    monkeypatch.setattr(workspace, "_fd_path", unknown)
    result = await read(work, "ok.txt")
    assert not result.ok
    assert result.content == "path escapes workspace"


async def test_the_real_descriptor_path_lies_inside_a_symlinked_workspace(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "alias").symlink_to(real)
    result = await read(tmp_path / "alias", "a.txt")
    assert result.ok
    assert "hello" in result.content
