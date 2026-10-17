"""Tests for the TypeScript LLM and MCP SDK ban (P0-26)."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def check() -> ModuleType:
    path = REPO_ROOT / "scripts" / "check_ts_deps.py"
    spec = importlib.util.spec_from_file_location("check_ts_deps", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_manifest(directory: Path, manifest: object) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "package.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def found(check: ModuleType, root: Path) -> list[str]:
    return list(check.violations(root))


def test_exact_banned_name_fails(check: ModuleType, tmp_path: Path) -> None:
    write_manifest(tmp_path / "apps" / "web", {"dependencies": {"openai": "^6.0.0"}})

    assert found(check, tmp_path) == [
        str(Path("apps/web/package.json"))
        + ": dependencies lists openai; TypeScript packages hold no LLM or MCP SDK"
    ]


def test_banned_scope_fails(check: ModuleType, tmp_path: Path) -> None:
    write_manifest(tmp_path, {"devDependencies": {"@langchain/core": "1.0.0"}})

    assert len(found(check, tmp_path)) == 1


@pytest.mark.parametrize(
    "section", ["dependencies", "devDependencies", "peerDependencies", "optionalDependencies"]
)
def test_every_dependency_section_is_read(check: ModuleType, tmp_path: Path, section: str) -> None:
    write_manifest(tmp_path, {section: {"@modelcontextprotocol/sdk": "1.0.0"}})

    assert section in found(check, tmp_path)[0]


def test_lookalike_names_pass(check: ModuleType, tmp_path: Path) -> None:
    write_manifest(
        tmp_path,
        {"dependencies": {"air": "1", "openai-compatible-mock": "1", "@aiven/client": "1"}},
    )

    assert found(check, tmp_path) == []


def test_node_modules_is_skipped(check: ModuleType, tmp_path: Path) -> None:
    write_manifest(tmp_path / "apps" / "node_modules" / "ai", {"dependencies": {"openai": "1"}})

    assert found(check, tmp_path) == []


def test_invalid_json_is_reported(check: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{not json", encoding="utf-8")

    messages = found(check, tmp_path)

    assert len(messages) == 1
    assert "cannot read" in messages[0]


def test_unreadable_file_is_reported(check: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / "package.json").symlink_to(tmp_path / "missing.json")

    messages = found(check, tmp_path)

    assert len(messages) == 1
    assert "cannot read" in messages[0]


def test_only_root_apps_and_packages_are_scanned(check: ModuleType, tmp_path: Path) -> None:
    write_manifest(tmp_path / ".data" / "kb", {"dependencies": {"openai": "1"}})
    write_manifest(tmp_path / "packages" / "ts" / "ui", {"dependencies": {"ollama": "1"}})

    messages = found(check, tmp_path)

    assert len(messages) == 1
    assert "ollama" in messages[0]


@pytest.mark.parametrize(
    ("manifest", "message"),
    [([], "not a JSON object"), ({"dependencies": ["openai"]}, "dependencies is not an object")],
    ids=["array-manifest", "array-section"],
)
def test_malformed_shapes_are_reported(
    check: ModuleType, tmp_path: Path, manifest: object, message: str
) -> None:
    write_manifest(tmp_path, manifest)

    assert message in found(check, tmp_path)[0]


def test_main_reports_and_exits_one(
    check: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_manifest(tmp_path, {"dependencies": {"ai": "5"}})
    monkeypatch.chdir(tmp_path)

    assert check.main() == 1
    assert "lists ai" in capsys.readouterr().out


def test_main_exits_zero_when_clean(
    check: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_manifest(tmp_path, {"dependencies": {"react": "19"}})
    monkeypatch.chdir(tmp_path)

    assert check.main() == 0


def test_repository_passes(check: ModuleType) -> None:
    assert found(check, REPO_ROOT) == []
