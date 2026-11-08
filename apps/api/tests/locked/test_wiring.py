"""Locked tests for P0-11: the composition root builds the model from settings, refuses an
unpinned model and never leaks a secret when the Keychain entry is missing. P1-02 (ADR-0005):
build_chat_model replaces build_adapter and gives a LangChain chat model."""

from pathlib import Path
from unittest.mock import patch

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from threadhaven_api.wiring import build_chat_model, read_key
from threadhaven_core.settings import Settings
from threadhaven_providers.scripted_chat import ScriptedChatModel

FAKE_SCRIPT = (
    Path(__file__).resolve().parents[4]
    / "packages"
    / "py"
    / "providers"
    / "tests"
    / "fixtures"
    / "fake_script.json"
)
DEV_KEY = "sk-dev-fallback-0123456789"
KEYCHAIN_KEY = "sk-keychain-9876543210"


@pytest.mark.parametrize("provider", ["openai_compat", "anthropic"])
@pytest.mark.parametrize("name", ["", "auto"])
def test_build_chat_model_refuses_an_unpinned_model_name(provider: str, name: str) -> None:
    settings = Settings.model_validate({"model_provider": provider, "model_name": name})

    with pytest.raises(ValueError, match="model"):
        build_chat_model(settings)


def test_fake_provider_needs_no_model_name_and_builds_a_scripted_chat_model() -> None:
    settings = Settings(model_provider="fake", model_name="", fake_script=FAKE_SCRIPT)

    model = build_chat_model(settings)

    assert isinstance(model, ScriptedChatModel)


def test_fake_provider_without_a_script_is_refused() -> None:
    with pytest.raises(ValueError, match="fake_script"):
        build_chat_model(Settings(model_provider="fake"))


def test_openai_compat_builds_chat_openai_for_the_pinned_model_with_the_local_key() -> None:
    settings = Settings(model_provider="openai_compat", model_name="qwen3:4b")

    model = build_chat_model(settings)

    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "qwen3:4b"  # P0: request.model
    assert isinstance(model.openai_api_key, SecretStr)
    assert model.openai_api_key.get_secret_value() == "local"


def test_anthropic_builds_chat_anthropic_for_the_pinned_model() -> None:
    settings = Settings(
        model_provider="anthropic", model_name="claude-x", model_api_key=SecretStr(DEV_KEY)
    )

    model = build_chat_model(settings)

    assert isinstance(model, ChatAnthropic)
    assert model.model == "claude-x"


def test_a_keychain_ref_wins_over_the_development_key() -> None:
    settings = Settings(
        model_name="m", model_key_ref="omniroute/me", model_api_key=SecretStr(DEV_KEY)
    )

    with patch("keyring.get_password", return_value=KEYCHAIN_KEY) as get_password:
        model = build_chat_model(settings)

    get_password.assert_called_once_with("omniroute", "me")
    assert isinstance(model, ChatOpenAI)
    assert isinstance(model.openai_api_key, SecretStr)
    assert model.openai_api_key.get_secret_value() == KEYCHAIN_KEY


def test_the_key_is_never_in_an_error_or_the_model_repr() -> None:
    unpinned = Settings(model_name="auto", model_api_key=SecretStr(DEV_KEY))
    with pytest.raises(ValueError, match="model") as raised:
        build_chat_model(unpinned)
    assert DEV_KEY not in str(raised.value)

    model = build_chat_model(Settings(model_name="m", model_api_key=SecretStr(DEV_KEY)))

    assert DEV_KEY not in repr(model)
    assert DEV_KEY not in str(model)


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
