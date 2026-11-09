"""Locked tests for P1-04 (plan D29): every callback of a run sees the run's conversation, as
conversation_id and as langfuse_session_id, so Langfuse groups a conversation's runs into one
session. The root chain carries it, since Langfuse reads trace attributes from there."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage

from threadhaven_contracts.model_io import Finished, ModelEvent, TextDelta, Usage
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import AgentLoop
from threadhaven_core.runs.store import RunStore
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type NewRun = Callable[..., Awaitable[uuid.UUID]]
type MakeLoop = Callable[..., AgentLoop]

ANSWER = "An answer with no tool call, so it cites nothing."
TURNS: list[list[ModelEvent]] = [
    [TextDelta(text=ANSWER), Usage(input_tokens=5, output_tokens=2), Finished(reason="stop")]
]


class Recorder(BaseCallbackHandler):
    """Records the metadata of the root chain start and of every chat-model start."""

    run_inline = True

    def __init__(self) -> None:
        self.roots: list[dict[str, Any]] = []
        self.models: list[dict[str, Any]] = []

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: dict[str, Any] | object,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: object,
    ) -> None:
        if parent_run_id is None:
            self.roots.append(dict(metadata or {}))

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
        self.models.append(dict(metadata or {}))


async def test_the_root_chain_and_every_model_call_carry_the_conversation(
    store: RunStore, scope: Scope, new_run: NewRun, make_loop: MakeLoop
) -> None:
    workspace_id, conversation_id = scope
    run_id = await new_run()
    recorder = Recorder()
    loop = make_loop(ScriptedChatModel(turns=TURNS), callbacks=[recorder])

    await loop.execute(workspace_id, run_id, cancel=asyncio.Event())

    assert await store.get_state(run_id) is RunState.COMPLETED_WITH_WARNINGS  # cites nothing
    assert len(recorder.roots) == 1
    assert len(recorder.models) == 1
    for metadata in [*recorder.roots, *recorder.models]:
        assert metadata["run_id"] == str(run_id)
        assert metadata["workspace_id"] == str(workspace_id)
        assert metadata["conversation_id"] == str(conversation_id)
        assert metadata["langfuse_session_id"] == str(conversation_id)


async def test_the_store_answers_a_runs_conversation(
    store: RunStore, scope: Scope, new_run: NewRun
) -> None:
    run_id = await new_run()

    assert await store.conversation_id(run_id) == scope[1]
