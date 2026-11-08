"""Branch tests for the composition root: key parsing, Keychain failures and the fake script."""

from pathlib import Path
from unittest.mock import patch

import pytest
from keyring.errors import KeyringError

from threadhaven_api.wiring import build_chat_model, read_key
from threadhaven_core.settings import Settings


@pytest.mark.parametrize("ref", ["omniroute", "/me", "omniroute/"])
def test_read_key_rejects_a_ref_that_is_not_service_slash_username(ref: str) -> None:
    with pytest.raises(ValueError, match="service/username"):
        read_key(ref)


def test_read_key_wraps_a_keychain_failure_naming_the_ref() -> None:
    with (
        patch("keyring.get_password", side_effect=KeyringError("locked")),
        pytest.raises(ValueError, match="omniroute/me"),
    ):
        read_key("omniroute/me")


def test_read_key_splits_only_on_the_first_slash() -> None:
    with patch("keyring.get_password", return_value="k") as get_password:
        read_key("svc/user/name")

    get_password.assert_called_once_with("svc", "user/name")


def test_fake_provider_without_a_script_is_refused() -> None:
    with pytest.raises(ValueError, match="fake_script"):
        build_chat_model(Settings(model_provider="fake"))


def test_the_key_comes_from_the_keychain_for_a_configured_ref() -> None:
    settings = Settings(model_name="m", model_key_ref="omniroute/me")

    with patch("keyring.get_password", return_value="k") as get_password:
        build_chat_model(settings)

    get_password.assert_called_once_with("omniroute", "me")


def test_fake_provider_forwards_the_configured_delay() -> None:
    settings = Settings(model_provider="fake", fake_script=Path("script.json"), fake_delay_s=0.25)

    with patch("threadhaven_api.wiring.ScriptedChatModel.from_json") as from_json:
        model = build_chat_model(settings)

    from_json.assert_called_once_with(settings.fake_script, delay_s=0.25)
    assert model is from_json.return_value


def test_anthropic_ignores_the_openai_compatible_base_url() -> None:
    settings = Settings(model_provider="anthropic", model_name="claude-x")

    with patch("threadhaven_api.wiring.chat_models.build_chat_model") as build:
        build_chat_model(settings)

    (spec,), _ = build.call_args
    assert (spec.provider, spec.model, spec.base_url) == ("anthropic", "claude-x", None)


def test_openai_compat_passes_the_configured_base_url() -> None:
    settings = Settings(model_name="m", model_base_url="http://localhost:20128/v1")

    with patch("threadhaven_api.wiring.chat_models.build_chat_model") as build:
        build_chat_model(settings)

    (spec,), _ = build.call_args
    assert (spec.provider, spec.base_url) == ("openai_compat", "http://localhost:20128/v1")
