"""A scripted chat model that picks its turn from the messages it is given, so concurrent runs
and restarted workers each get the right turn (ScriptedChatModel hands turns out in call order).
"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGenerationChunk
from pydantic import TypeAdapter

from threadhaven_contracts.model_io import ModelEvent, ProviderError
from threadhaven_providers.scripted_chat import ScriptedChatModel, ScriptedProviderError

type SleepFn = Callable[[float], Awaitable[None]]
_SCRIPT = TypeAdapter(list[list[ModelEvent]])


def turn_index(messages: Sequence[BaseMessage]) -> int:
    """The turn a call asks for: how many assistant messages it already holds."""
    return sum(1 for message in messages if isinstance(message, AIMessage))


class RecoveryChatModel(ScriptedChatModel):
    """Plays turn N of the script for messages holding N assistant messages, sleeping `delay_s`
    before each event. A turn past the end fails as a non-retryable invalid_request."""

    @property
    def _llm_type(self) -> str:
        return "recovery-scripted"

    @classmethod
    def from_json(
        cls, path: Path, *, delay_s: float = 0.0, sleep: SleepFn = asyncio.sleep
    ) -> RecoveryChatModel:
        """Load ``{"turns": [[event, ...], ...]}``; events are validated as ``ModelEvent``."""
        document = json.loads(path.read_text(encoding="utf-8"))
        turns = _SCRIPT.validate_python(document["turns"])
        return cls(turns=turns, delay_s=delay_s, sleep=sleep)

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> AsyncIterator[ChatGenerationChunk]:
        index = turn_index(messages)
        if index >= len(self.turns):
            message = f"the script has no turn {index} (it has {len(self.turns)})"
            error = ProviderError(kind="invalid_request", retryable=False, message=message)
            raise ScriptedProviderError(error)
        self.calls.append(list(messages))
        one_turn = ScriptedChatModel(
            turns=[self.turns[index]], delay_s=self.delay_s, sleep=self.sleep
        )
        async for chunk in one_turn._astream(messages, stop=stop):
            yield chunk
