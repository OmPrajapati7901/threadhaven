"""Composition root: builds the chat model from settings; the key comes from .env (ADR-0006)."""

from typing import assert_never

from langchain_core.language_models import BaseChatModel

from threadhaven_core.settings import Settings
from threadhaven_providers import chat_models
from threadhaven_providers.scripted_chat import ScriptedChatModel

LOCAL_KEY = "local"
UNPINNED_MODEL_NAMES = frozenset({"", "auto"})


def resolve_key(settings: Settings) -> str:
    """The model key from settings, else "local" for an endpoint that needs none."""
    if settings.model_api_key is None or not settings.model_api_key.get_secret_value():
        return LOCAL_KEY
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
