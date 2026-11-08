"""Locked tests for P1-02 (ADR-0005): the model node's failure paths and usage. Key-like vendor
text never reaches run_events or a log line; an exception classify_error does not know fails the
run as internal; a cancel stops a stalled model within 1 s; the served model and cached tokens
of a recorded ChatOpenAI stream reach the usage ledger (counterpart of P0-11's served model).
P1-03: an answer streamed as content blocks (Anthropic's shape) is saved as plain text."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, UsageMetadata
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import LogCapture

from threadhaven_contracts.events import ErrorEvent, MessageDelta, StepDiscarded
from threadhaven_contracts.model_io import Finished, ProviderError, TextDelta, Usage
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import AgentLoop
from threadhaven_core.runs.store import RunStore
from threadhaven_db.models import UsageRecord
from threadhaven_db.scoping import scoped_session
from threadhaven_providers.chat_models import ChatModelSpec, build_chat_model
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]
type Answers = Callable[[uuid.UUID], Awaitable[list[str]]]

RECORDED = (
    Path(__file__).resolve().parents[3] / "providers" / "tests" / "fixtures" / "openai_compat"
)
CANCEL_DEADLINE_S = 1.0
WAIT = 5  # seconds: the upper bound of a handshake, never a sleep

KEYS = [
    ("Incorrect API key provided: {key}. See the dashboard.", "sk-live-abcdEFGH12345678"),
    ("invalid x-api-key {key}", "sk-ant-api03-Zz9_Yy8-Xx7Ww6Vv5"),
    ("upstream said: Authorization: Bearer {key} rejected", "eyJhbGciOi.payload-part.sig_123"),
    ("bad key {key}", "sk_test_0123456789abcdef"),
]  # fmt: skip


async def execute(loop: AgentLoop, scope: Scope, run_id: uuid.UUID) -> None:
    await loop.execute(scope[0], run_id, cancel=asyncio.Event())


@pytest.mark.parametrize(("template", "key"), KEYS)
async def test_key_like_text_never_reaches_the_error_event_or_a_log_line(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, template: str, key: str
) -> None:
    run_id = await new_run()
    denied = ProviderError(kind="auth", retryable=False, message=template.format(key=key))
    capture = LogCapture()
    structlog.configure(processors=[structlog.contextvars.merge_contextvars, capture])
    try:
        await execute(make_loop(ScriptedChatModel(turns=[[denied]])), scope, run_id)
    finally:
        structlog.reset_defaults()

    assert await store.get_state(run_id) is RunState.FAILED
    (error,) = [e for e in await store.events_after(run_id, 0) if isinstance(e, ErrorEvent)]
    assert (error.category, error.retryable) == ("provider", False)
    assert key not in error.message
    assert "***" in error.message
    assert template.split("{key}")[0] in error.message  # the rest of the message stays
    assert not any(key in str(value) for line in capture.entries for value in line.values())


async def test_an_unclassified_exception_fails_the_run_as_internal_without_its_text(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run()
    model = ScriptedChatModel(turns=[])  # the first call raises ScriptExhausted
    await execute(make_loop(model), scope, run_id)

    assert len(model.calls) == 1  # never retried
    assert await store.get_state(run_id) is RunState.FAILED
    events = await store.events_after(run_id, 0)
    (error,) = [e for e in events if isinstance(e, ErrorEvent)]
    assert (error.category, error.retryable) == ("internal", False)
    assert error.message == "model call failed: ScriptExhausted"
    discarded = [e for e in events if isinstance(e, StepDiscarded)]
    assert [e.reason for e in discarded] == ["interrupted"]
    assert await answers(run_id) == []


async def test_a_cancel_stops_a_stalled_model_within_one_second(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    stalled = asyncio.Event()
    sleeps = [0]

    async def stall_on_the_second_event(seconds: float) -> None:
        sleeps[0] += 1
        if sleeps[0] == 2:  # after the first delta: the model never sends another chunk
            stalled.set()
            await asyncio.Event().wait()

    run_id = await new_run()
    turn = [
        TextDelta(text="The "),
        TextDelta(text="renewal"),
        Usage(input_tokens=1, output_tokens=1),
    ]
    model = ScriptedChatModel(
        turns=[[*turn, Finished(reason="stop")]], sleep=stall_on_the_second_event
    )
    cancel = asyncio.Event()
    task = asyncio.create_task(make_loop(model).execute(scope[0], run_id, cancel=cancel))
    async with asyncio.timeout(WAIT):
        await stalled.wait()

    cancel.set()
    async with asyncio.timeout(CANCEL_DEADLINE_S):
        await task

    events = await store.events_after(run_id, 0)
    discarded = [e for e in events if isinstance(e, StepDiscarded)]
    assert [e.reason for e in discarded] == ["interrupted"]
    deltas = [e for e in events if isinstance(e, MessageDelta)]
    assert all(delta.step_id == discarded[0].step_id for delta in deltas)
    assert await answers(run_id) == []
    assert await store.get_state(run_id) is RunState.RUNNING  # the supervisor settles a cancel


async def test_a_recorded_chat_openai_stream_fills_served_model_and_cached_tokens(
    db: async_sessionmaker[AsyncSession],
    store: RunStore,
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
) -> None:
    body = (RECORDED / "text.sse").read_bytes()
    first = next(line for line in body.decode().splitlines() if line.startswith("data: {"))
    served = json.loads(first.removeprefix("data: "))["model"]

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    spec = ChatModelSpec(
        provider="openai_compat", model="m", api_key="local", base_url="http://fake.test/v1"
    )
    run_id = await new_run()
    await execute(make_loop(build_chat_model(spec, http_async_client=client)), scope, run_id)

    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS
    async with scoped_session(db, scope[0]) as session:
        (row,) = (await session.execute(select(UsageRecord))).scalars().all()
    assert row.served_model == served
    assert (row.input_tokens, row.cached_tokens, row.output_tokens) == (19, 18, 139)


class ContentBlocks(BaseChatModel):
    """Streams its answer as text content blocks, the way ChatAnthropic does."""

    @property
    def _llm_type(self) -> str:
        return "content-blocks"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: object,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return self.bind(tools=list(tools))

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        raise NotImplementedError

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> AsyncIterator[ChatGenerationChunk]:
        for text in ("It renews ", "on 1 March."):
            block = {"type": "text", "text": text, "index": 0}
            yield ChatGenerationChunk(message=AIMessageChunk(content=[block]))
        usage: UsageMetadata = {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}
        yield ChatGenerationChunk(message=AIMessageChunk(content=[], usage_metadata=usage))


async def test_an_answer_streamed_as_content_blocks_is_saved_as_plain_text(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop, answers: Answers
) -> None:
    run_id = await new_run()

    await execute(make_loop(ContentBlocks()), scope, run_id)

    assert await answers(run_id) == ["It renews on 1 March."]
    deltas = [e for e in await store.events_after(run_id, 0) if isinstance(e, MessageDelta)]
    assert "".join(delta.text for delta in deltas) == "It renews on 1 March."
    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS
