"""Branch tests for the composition root: the key from settings and the fake script."""

from pathlib import Path
from unittest.mock import patch

import pytest

from threadhaven_api.wiring import build_chat_model
from threadhaven_core.settings import Settings


def test_fake_provider_without_a_script_is_refused() -> None:
    with pytest.raises(ValueError, match="fake_script"):
        build_chat_model(Settings(model_provider="fake"))


def test_the_key_from_settings_is_passed_to_the_provider_factory() -> None:
    settings = Settings(model_name="m", model_api_key="sk-from-env")  # pyright: ignore[reportArgumentType]

    with patch("threadhaven_api.wiring.chat_models.build_chat_model") as build:
        build_chat_model(settings)

    (spec,), _ = build.call_args
    assert spec.api_key == "sk-from-env"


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
