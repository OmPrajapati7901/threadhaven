"""Construct chat models from explicit composition-root settings."""

from dataclasses import dataclass, field
from typing import Literal, assert_never

import httpx
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

type ProviderName = Literal["openai_compat", "anthropic"]


@dataclass(frozen=True)
class ChatModelSpec:
    """Settings for a pinned model; credentials are excluded from its representation."""

    provider: ProviderName
    model: str
    api_key: str = field(repr=False)
    base_url: str | None = None
    timeout_s: float = 60.0


def build_chat_model(
    spec: ChatModelSpec, *, http_async_client: httpx.AsyncClient | None = None
) -> BaseChatModel:
    """Build a vendor model with runtime-owned retries and streaming token usage."""
    match spec.provider:
        case "openai_compat":
            if not spec.base_url:
                raise ValueError("openai_compat needs base_url")
            return ChatOpenAI(
                model=spec.model,
                base_url=spec.base_url,
                api_key=SecretStr(spec.api_key),
                timeout=spec.timeout_s,
                max_retries=0,
                stream_usage=True,
                http_async_client=http_async_client,
            )
        case "anthropic":
            return ChatAnthropic(
                model_name=spec.model,
                api_key=SecretStr(spec.api_key),
                base_url=spec.base_url,
                timeout=spec.timeout_s,
                max_retries=0,
                stream_usage=True,
                stop=None,
            )
        case _:
            assert_never(spec.provider)
