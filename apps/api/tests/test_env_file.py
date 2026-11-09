"""The .env file (ADR-0006): settings and keys from a file, and the key fallback."""

from pathlib import Path

import pytest

from threadhaven_api.wiring import LOCAL_KEY, resolve_key
from threadhaven_core.settings import Settings


def test_settings_read_the_env_file_and_mask_the_key(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("THREADHAVEN_MODEL_NAME=m1\nTHREADHAVEN_MODEL_API_KEY=sk-test\n")

    settings = Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]

    assert settings.model_name == "m1"
    assert settings.model_api_key is not None
    assert settings.model_api_key.get_secret_value() == "sk-test"
    assert "sk-test" not in repr(settings)


def test_a_real_environment_variable_beats_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("THREADHAVEN_MODEL_NAME=from-file\n")
    monkeypatch.setenv("THREADHAVEN_MODEL_NAME", "from-env")

    settings = Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]

    assert settings.model_name == "from-env"


def test_the_key_in_settings_is_used() -> None:
    assert resolve_key(Settings(model_api_key="sk-dev")) == "sk-dev"  # pyright: ignore[reportArgumentType]


def test_no_key_means_a_local_endpoint() -> None:
    assert resolve_key(Settings()) == LOCAL_KEY


def test_an_empty_key_line_in_the_env_file_means_a_local_endpoint(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("THREADHAVEN_MODEL_API_KEY=\n")

    settings = Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]

    assert resolve_key(settings) == LOCAL_KEY


def test_the_env_file_holds_the_langfuse_keys_masked(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "THREADHAVEN_LANGFUSE_PUBLIC_KEY=pk-lf-file\nTHREADHAVEN_LANGFUSE_SECRET_KEY=sk-lf-file\n"
    )

    settings = Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]

    assert settings.langfuse_public_key is not None
    assert settings.langfuse_secret_key is not None
    assert settings.langfuse_public_key.get_secret_value() == "pk-lf-file"
    assert settings.langfuse_secret_key.get_secret_value() == "sk-lf-file"
    assert "sk-lf-file" not in repr(settings)
