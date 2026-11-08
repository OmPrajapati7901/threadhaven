"""Composition root: builds the chat model from settings and the Keychain (or a dev key)."""

from typing import assert_never

import keyring
from keyring.errors import KeyringError
from langchain_core.language_models import BaseChatModel

from threadhaven_core.settings import Settings
from threadhaven_providers import chat_models
from threadhaven_providers.scripted_chat import ScriptedChatModel

LOCAL_KEY = "local"
UNPINNED_MODEL_NAMES = frozenset({"", "auto"})


def read_key(ref: str | None) -> str:
    """Read the API key for ``service/username`` from the Keychain; "local" when no ref is set.

    The error names the ref and never a value. The key is read once, when the model is built.
    """
    if not ref:
        return LOCAL_KEY
    service, separator, username = ref.partition("/")
    if not separator or not service or not username:
        raise ValueError(f"model_key_ref {ref!r} must look like 'service/username'")
    try:
        key = keyring.get_password(service, username)
    except KeyringError as exc:
        raise ValueError(f"Keychain lookup failed for model_key_ref {ref!r}") from exc
    if key is None:
        raise ValueError(f"no Keychain entry for model_key_ref {ref!r}")
    return key


def resolve_key(settings: Settings) -> str:
    """The Keychain ref when set, else the development key from settings, else "local"."""
    if settings.model_key_ref or settings.model_api_key is None:
        return read_key(settings.model_key_ref)
    return settings.model_api_key.get_secret_value()


def build_chat_model(settings: Settings) -> BaseChatModel:
    """fake plays the JSON script; openai_compat and anthropic need a pinned model id. Anthropic
    uses its own endpoint, so model_base_url (an OpenAI-compatible URL) applies only to
    openai_compat."""
    match settings.model_provider:
        case "fake":
            if settings.fake_script is None:
                raise ValueError("model_provider 'fake' needs fake_script")
            return ScriptedChatModel.from_json(settings.fake_script, delay_s=settings.fake_delay_s)
        case "openai_compat" | "anthropic" as provider:
            if settings.model_name in UNPINNED_MODEL_NAMES:
                raise ValueError("model_name must be pinned to a model id, not empty or 'auto'")
            spec = chat_models.ChatModelSpec(
                provider=provider,
                model=settings.model_name,
                api_key=resolve_key(settings),
                base_url=settings.model_base_url if provider == "openai_compat" else None,
            )
            return chat_models.build_chat_model(spec)
        case _:
            assert_never(settings.model_provider)
