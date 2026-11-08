"""Locked tests for P1-02 (ADR-0005 decision 4, AGENTS.md "observers never break a run"):
callback handlers passed to the loop see every model call with the run's metadata, and a
handler that raises is logged by LangChain's callback manager while the run completes."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult

from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import AgentLoop
from threadhaven_core.runs.store import RunStore
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]
type Answers = Callable[[uuid.UUID], Awaitable[list[str]]]

USAGE = Usage(input_tokens=20, output_tokens=8)
ANSWER = "Your lease renews on 1 March, see leases.md."
SEARCH = ToolCall(id="c1", name="kb.search", arguments_json='{"query": "lease renewal"}')
TURNS: list[list[ModelEvent]] = [
    [ToolCallReady(call=SEARCH), USAGE, Finished(reason="tool_calls")],
    [TextDelta(text=ANSWER), USAGE, Finished(reason="stop")],
]
BROKEN = "observer broke"


class Recorder(BaseCallbackHandler):
    """Records the metadata of every chat-model start and counts the ends."""

    run_inline = True

    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []
        self.ended = 0

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: object,
    ) -> None:
        self.started.append(dict(metadata or {}))

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: object,
    ) -> None:
        self.ended += 1


class Raiser(Recorder):
    """Raises from every chat-model callback, after recording it."""

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: object,
    ) -> None:
        super().on_chat_model_start(
            serialized, messages, run_id=run_id, parent_run_id=parent_run_id, metadata=metadata
        )
        raise RuntimeError(BROKEN)

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: object,
    ) -> None:
        super().on_llm_end(response, run_id=run_id, parent_run_id=parent_run_id)
        raise RuntimeError(BROKEN)


async def test_a_handler_sees_every_model_call_with_the_run_metadata(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop
) -> None:
    run_id = await new_run()
    recorder = Recorder()
    loop = make_loop(ScriptedChatModel(turns=TURNS), callbacks=[recorder])

    await loop.execute(scope[0], run_id, resume=None, cancel=asyncio.Event())

    assert await store.get_state(run_id) is RunState.COMPLETED
    assert len(recorder.started) == 2
    assert recorder.ended == 2
    for metadata in recorder.started:
        assert metadata["run_id"] == str(run_id)
        assert metadata["workspace_id"] == str(scope[0])


async def test_a_handler_that_raises_is_logged_and_the_run_completes(
    store: RunStore,
    scope: Scope,
    new_run: NewRun,
    make_loop: MakeLoop,
    answers: Answers,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = await new_run()
    raiser = Raiser()
    loop = make_loop(ScriptedChatModel(turns=TURNS), callbacks=[raiser])

    with caplog.at_level(logging.WARNING):
        await loop.execute(scope[0], run_id, resume=None, cancel=asyncio.Event())

    assert len(raiser.started) == 2  # the handler was called, and raised, on both calls
    assert await store.get_state(run_id) is RunState.COMPLETED
    assert await answers(run_id) == [ANSWER]
    logged = [r for r in caplog.records if r.name.startswith("langchain_core.callbacks")]
    assert logged
    assert any(BROKEN in record.getMessage() for record in logged)
