import os
from pathlib import Path

import pytest

from threadhaven_core.settings import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep THREADHAVEN_* variables from the developer's shell out of every test."""
    for name in list(os.environ):
        if name.startswith("THREADHAVEN_"):
            monkeypatch.delenv(name)


def test_defaults_apply_without_environment() -> None:
    settings = Settings()

    assert settings.data_dir == Path(".data")
    assert settings.log_level == "INFO"


def test_prefixed_variables_override_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("THREADHAVEN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("THREADHAVEN_LOG_LEVEL", "DEBUG")

    settings = Settings()

    assert settings.data_dir == tmp_path
    assert settings.log_level == "DEBUG"


def test_unknown_prefixed_variable_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADHAVEN_NOT_A_SETTING", "surprise")

    settings = Settings()

    assert "not_a_setting" not in settings.model_dump()


def test_unprefixed_variable_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_DIR", "/elsewhere")

    assert Settings().data_dir == Path(".data")
