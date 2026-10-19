"""The development .env option: settings from a file, and the key fallback order."""

from pathlib import Path
from unittest.mock import patch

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


def test_the_dev_key_is_used_when_no_keychain_ref_is_set() -> None:
    assert resolve_key(Settings(model_api_key="sk-dev")) == "sk-dev"  # pyright: ignore[reportArgumentType]


def test_the_keychain_ref_wins_over_the_dev_key() -> None:
    settings = Settings(model_key_ref="omniroute/me", model_api_key="sk-dev")  # pyright: ignore[reportArgumentType]

    with patch("keyring.get_password", return_value="from-keychain") as get_password:
        assert resolve_key(settings) == "from-keychain"

    get_password.assert_called_once_with("omniroute", "me")


def test_no_ref_and_no_dev_key_means_a_local_endpoint() -> None:
    assert resolve_key(Settings()) == LOCAL_KEY
