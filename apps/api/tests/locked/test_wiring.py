"""Locked tests for P0-11: the composition root builds the model from settings, refuses an
unpinned model and never leaks a secret. P1-02 (ADR-0005): build_chat_model replaces build_adapter
and gives a LangChain chat model. P1-05 (ADR-0006): the key comes from settings (.env), never the
Keychain."""

from pathlib import Path

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from threadhaven_api import wiring
from threadhaven_api.wiring import build_chat_model, resolve_key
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


def test_the_key_from_settings_reaches_the_model() -> None:
    settings = Settings(model_name="m", model_api_key=SecretStr(DEV_KEY))

    model = build_chat_model(settings)

    assert isinstance(model, ChatOpenAI)
    assert isinstance(model.openai_api_key, SecretStr)
    assert model.openai_api_key.get_secret_value() == DEV_KEY


def test_the_key_is_never_in_an_error_or_the_model_repr() -> None:
    unpinned = Settings(model_name="auto", model_api_key=SecretStr(DEV_KEY))
    with pytest.raises(ValueError, match="model") as raised:
        build_chat_model(unpinned)
    assert DEV_KEY not in str(raised.value)

    model = build_chat_model(Settings(model_name="m", model_api_key=SecretStr(DEV_KEY)))

    assert DEV_KEY not in repr(model)
    assert DEV_KEY not in str(model)


def test_no_key_means_the_local_key() -> None:
    assert resolve_key(Settings()) == "local"


def test_the_keychain_is_gone() -> None:
    assert not hasattr(wiring, "read_key")
    assert "model_key_ref" not in Settings.model_fields
