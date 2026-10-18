"""Locked tests for P0-11: the composition root builds the adapter from settings, refuses an
unpinned model and never leaks a secret when the Keychain entry is missing."""

from pathlib import Path
from unittest.mock import patch

import pytest

from threadhaven_api.wiring import build_adapter, read_key
from threadhaven_core.settings import Settings
from threadhaven_providers.fake import ScriptedAdapter
from threadhaven_providers.openai_compat import OpenAICompatAdapter

FAKE_SCRIPT = (
    Path(__file__).resolve().parents[4]
    / "packages"
    / "py"
    / "providers"
    / "tests"
    / "fixtures"
    / "fake_script.json"
)


@pytest.mark.parametrize("name", ["", "auto"])
def test_build_adapter_refuses_an_unpinned_model_name(name: str) -> None:
    settings = Settings(model_provider="openai_compat", model_name=name)

    with pytest.raises(ValueError, match="model"):
        build_adapter(settings)


def test_fake_provider_needs_no_model_name_and_builds_a_scripted_adapter() -> None:
    settings = Settings(model_provider="fake", model_name="", fake_script=FAKE_SCRIPT)

    adapter = build_adapter(settings)

    assert isinstance(adapter, ScriptedAdapter)


def test_openai_compat_builds_the_adapter_with_the_local_key_when_no_ref_is_set() -> None:
    settings = Settings(model_provider="openai_compat", model_name="qwen3:4b")

    assert isinstance(build_adapter(settings), OpenAICompatAdapter)


def test_read_key_returns_local_without_a_ref() -> None:
    assert read_key(None) == "local"


def test_read_key_reads_the_service_and_username_from_the_keychain() -> None:
    with patch("keyring.get_password", return_value="s3cret") as get_password:
        assert read_key("omniroute/me") == "s3cret"

    get_password.assert_called_once_with("omniroute", "me")


def test_a_missing_keychain_entry_names_the_ref_and_no_secret() -> None:
    with (
        patch("keyring.get_password", return_value=None),
        pytest.raises(ValueError, match="omniroute/me") as raised,
    ):
        read_key("omniroute/me")

    assert "None" not in str(raised.value)
