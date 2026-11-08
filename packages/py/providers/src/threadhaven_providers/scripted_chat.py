"""Replay the existing JSON scripts through LangChain's chat-model interface."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.language_models.chat_models import agenerate_from_stream
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, UsageMetadata
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field, PrivateAttr, TypeAdapter

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    ProviderError,
    TextDelta,
    ToolCallReady,
    Usage,
)

_SCRIPT = TypeAdapter(list[list[ModelEvent]])


class ScriptExhausted(Exception):
    """Every scripted turn has already been consumed."""


class ScriptedProviderError(RuntimeError):
    """A scripted provider failure, retaining the original contract event."""

    def __init__(self, error: ProviderError) -> None:
        self.error = error
        super().__init__(error.message)


class ScriptedChatModel(BaseChatModel):
    """Plays one scripted turn per call, in order, and records what each call received."""

    turns: list[list[ModelEvent]]
    delay_s: float = 0.0
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    calls: list[list[BaseMessage]] = Field(default_factory=list[list[BaseMessage]])
    bound_tools: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    _next_turn: int = PrivateAttr(default=0)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    @classmethod
    def from_json(cls, path: Path, *, delay_s: float = 0.0) -> ScriptedChatModel:
        """Load and validate the P0 script format without changing its event shapes."""
        document = json.loads(path.read_text(encoding="utf-8"))
        return cls(turns=_SCRIPT.validate_python(document["turns"]), delay_s=delay_s)

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: object,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        """Record normalized OpenAI tool schemas and return a binding of this model."""
        self.bound_tools = [convert_to_openai_tool(tool) for tool in tools]
        return self.bind(tools=self.bound_tools, tool_choice=tool_choice, **kwargs)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        raise NotImplementedError("ScriptedChatModel supports asynchronous calls only")

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        return await agenerate_from_stream(
            self._astream(messages, stop=stop, run_manager=run_manager, **kwargs)
        )

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> AsyncIterator[ChatGenerationChunk]:
        self.calls.append(list(messages))
        if self._next_turn >= len(self.turns):
            raise ScriptExhausted("every scripted turn has been used")
        turn = self.turns[self._next_turn]
        self._next_turn += 1
        if not turn:
            raise ValueError("empty scripted turn")
        tool_index = 0
        for event in turn:
            await self.sleep(self.delay_s)
            yield ChatGenerationChunk(message=_chunk(event, tool_index))
            if isinstance(event, ToolCallReady):
                tool_index += 1


def _chunk(event: ModelEvent, tool_index: int) -> AIMessageChunk:
    match event:
        case TextDelta():
            return AIMessageChunk(content=event.text)
        case ToolCallReady(call=call):
            return AIMessageChunk(
                content="",
                tool_call_chunks=[
                    {
                        "id": call.id,
                        "name": call.name,
                        "args": call.arguments_json,
                        "index": tool_index,
                    }
                ],
            )
        case Usage():
            return _usage_chunk(event)
        case Finished():
            return AIMessageChunk(
                content="", response_metadata={"finish_reason": event.reason}, chunk_position="last"
            )
        case ProviderError():
            raise ScriptedProviderError(event)


def _usage_chunk(event: Usage) -> AIMessageChunk:
    """Token counts, plus the served model and cached tokens where real providers report them:
    ``response_metadata["model_name"]`` and ``input_token_details["cache_read"]``."""
    usage: UsageMetadata = {
        "input_tokens": event.input_tokens,
        "output_tokens": event.output_tokens,
        "total_tokens": event.input_tokens + event.output_tokens,
    }
    if event.cached_input_tokens:
        usage["input_token_details"] = {"cache_read": event.cached_input_tokens}
    metadata = {"model_name": event.served_model} if event.served_model else {}
    return AIMessageChunk(content="", usage_metadata=usage, response_metadata=metadata)
