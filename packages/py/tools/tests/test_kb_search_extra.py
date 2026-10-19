"""Branch tests for kb.search: what gets indexed, and what must stay out of the index."""

import asyncio
from pathlib import Path

from threadhaven_tools.kb_search import KeywordIndex


def build(tmp_path: Path) -> Path:
    folder = tmp_path / "kb"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.md").write_text("alpha topic\n", encoding="utf-8")
    (folder / "sub" / "b.txt").write_text("beta topic\n", encoding="utf-8")
    (folder / "ignored.pdf").write_text("gamma topic\n", encoding="utf-8")
    return folder


def test_only_md_and_txt_files_are_indexed_with_relative_names(tmp_path: Path) -> None:
    index = KeywordIndex()
    assert index.index_folder(build(tmp_path)) == 2
    assert {hit.file for hit in index.search("topic")} == {"a.md", "sub/b.txt"}
    assert index.search("gamma") == []


def test_file_names_are_not_searchable(tmp_path: Path) -> None:
    index = KeywordIndex()
    index.index_folder(build(tmp_path))
    assert index.search("md") == []


def test_symlink_pointing_outside_the_folder_is_skipped(tmp_path: Path) -> None:
    folder = build(tmp_path)
    (tmp_path / "secret.md").write_text("outside secret\n", encoding="utf-8")
    (folder / "link.md").symlink_to(tmp_path / "secret.md")
    index = KeywordIndex()
    assert index.index_folder(folder) == 2
    assert index.search("secret") == []


def test_binary_and_directory_entries_are_skipped(tmp_path: Path) -> None:
    folder = build(tmp_path)
    (folder / "bin.md").write_bytes(b"binary\x00data")
    (folder / "dir.md").mkdir()
    assert KeywordIndex().index_folder(folder) == 2


def test_reindexing_replaces_the_previous_contents(tmp_path: Path) -> None:
    folder = build(tmp_path)
    index = KeywordIndex()
    index.index_folder(folder)
    (folder / "a.md").unlink()
    assert index.index_folder(folder) == 1
    assert index.search("alpha") == []


async def test_close_is_idempotent_and_works_from_another_thread(tmp_path: Path) -> None:
    index = KeywordIndex()
    await asyncio.to_thread(index.index_folder, build(tmp_path))  # built off the loop thread
    assert {hit.file for hit in index.search("alpha")} == {"a.md"}

    await asyncio.to_thread(index.close)
    index.close()
    index.__del__()  # what the garbage collector calls: no second close, no error
