"""The agent loop: a LangGraph StateGraph of model and tool steps until an answer, a failure or a
cancel (ADR-0005).

It opens no session itself; every write goes through RunStore. The graph is compiled once, with
LangGraph's checkpointer, and each run is a thread (its run id). A start, fresh or resumed, first
discards unfinished steps, so text from an interrupted step is dropped by clients; a run with a
stored graph state continues from it, otherwise it starts from the conversation's history. The
answer, message.completed and the terminal state commit together (RunStore.complete_run).
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
#   (langgraph's compiled graph ships no type information; ADR-0005)

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

import structlog
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver

from threadhaven_contracts.budget import ConnectionLabel
from threadhaven_contracts.runs import RunState
from threadhaven_core.budget.guard import BudgetGuard
from threadhaven_core.interfaces.executor import UnsupportedCheckpoint
from threadhaven_core.interfaces.model import ClassifyError
from threadhaven_core.loop import terminals
from threadhaven_core.loop.context import RunContext
from threadhaven_core.loop.graph import (
    GRAPH_STATE_VERSION,
    LoopState,
    Nodes,
    build_graph,
    initial_state,
)
from threadhaven_core.loop.model_step import model_node
from threadhaven_core.loop.prompts import SYSTEM_PROMPT
from threadhaven_core.loop.terminals import BUDGET_TEXT as BUDGET_TEXT
from threadhaven_core.loop.terminals import MAX_STEPS_TEXT as MAX_STEPS_TEXT
from threadhaven_core.loop.tool_step import tool_node
from threadhaven_core.runs.store import RunStore
from threadhaven_core.tools.registry import ToolRegistry

log = structlog.get_logger(__name__)

# Graph steps per model turn the recursion limit allows: the model, the tool step (every
# parallel call of the turn shares it), the join, and one spare. RemainingSteps stops the run
# before the limit; max_steps bounds the turns.
GRAPH_STEPS_PER_TURN: Final = 4

NODES: Final = Nodes(
    model=model_node,
    tool=tool_node,
    finish=terminals.finish,
    stop_max_steps=terminals.stop_max_steps,
    stop_budget=terminals.stop_budget,
    stop_step_limit=terminals.stop_step_limit,
    fail=terminals.fail,
)


@dataclass(frozen=True)
class LoopConfig:
    model: str  # the configured model name, for the usage ledger and log lines
    tool_names: tuple[str, ...] = ("kb.search", "workspace.read_file")
    max_steps: int = 8  # model calls per run
    max_output_tokens: int = 1024
    connection_label: ConnectionLabel = "local"
    provider_retries: int = 3  # jittered backoff 1 s, 2 s, 4 s on retryable ProviderError


class AgentLoop:  # implements RunExecutor; coordinates the phase modules, opens no session itself
    def __init__(
        self,
        *,
        chat_model: BaseChatModel,
        classify_error: ClassifyError,
        registry: ToolRegistry,
        store_for: Callable[[uuid.UUID], RunStore],
        config: LoopConfig,
        workspace_dir: Path,
        checkpointer: BaseCheckpointSaver[Any],
        callbacks: Sequence[BaseCallbackHandler] = (),
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._chat_model = chat_model
        self._classify_error = classify_error
        self._registry = registry
        self._store_for = store_for
        self._config = config
        self._workspace_dir = workspace_dir
        self._callbacks = list(callbacks)
        self._clock = clock
        self._sleep = sleep
        graph = build_graph(NODES, max_steps=config.max_steps)
        self._graph = graph.compile(checkpointer=checkpointer)

    async def execute(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, *, cancel: asyncio.Event
    ) -> None:
        store = self._store_for(workspace_id)
        with structlog.contextvars.bound_contextvars(run_id=str(run_id)):
            await store.discard_unfinished_steps(run_id)
            if not await self._start(store, run_id):
                return
            budget = await store.load_budget(run_id)
            used = await store.tokens_used(run_id)
            guard = BudgetGuard(
                budget, clock=self._clock, started_at=self._clock(), tokens_used=used
            )
            conversation_id = await store.conversation_id(run_id)
            config = self._run_config(workspace_id, run_id, conversation_id)
            start = await self._start_state(store, run_id, config)
            ctx = self._context(store, run_id, cancel, guard)
            await self._graph.ainvoke(start, config, context=ctx, durability="sync")

    async def _start(self, store: RunStore, run_id: uuid.UUID) -> bool:
        """Move a queued run to running; a running run (resumed after a crash) continues."""
        state = await store.get_state(run_id)
        if state is RunState.QUEUED:
            await store.transition(run_id, RunState.RUNNING)
            return True
        if state is RunState.RUNNING:
            return True
        log.info("loop.not_started", state=state.value)
        return False

    async def _start_state(
        self, store: RunStore, run_id: uuid.UUID, config: RunnableConfig
    ) -> LoopState | None:
        """None resumes the stored graph state; a run without one starts from its history."""
        snapshot = await self._graph.aget_state(config)
        if snapshot.created_at is None:  # no checkpoint for this run yet (not "an empty one")
            history = await store.load_history(run_id)
            return initial_state([SystemMessage(content=SYSTEM_PROMPT), *history])
        version: object = snapshot.values.get("v")
        if version != GRAPH_STATE_VERSION:
            raise UnsupportedCheckpoint(f"graph state v{version!r} is not v{GRAPH_STATE_VERSION}")
        if not restored(snapshot.values):
            raise UnsupportedCheckpoint("the stored graph state holds types this app cannot read")
        log.info("loop.resumed", next=list(snapshot.next))
        return None

    def _run_config(
        self, workspace_id: uuid.UUID, run_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> RunnableConfig:
        return {
            "configurable": {"thread_id": str(run_id)},
            "callbacks": self._callbacks,
            "metadata": {
                "run_id": str(run_id),
                "workspace_id": str(workspace_id),
                "conversation_id": str(conversation_id),
                "langfuse_session_id": str(conversation_id),
            },
            "recursion_limit": GRAPH_STEPS_PER_TURN * self._config.max_steps + 8,
        }

    def _context(
        self, store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event, guard: BudgetGuard
    ) -> RunContext:
        return RunContext(
            run_id=run_id,
            guard=guard,
            connection_label=self._config.connection_label,
            store=store,
            cancel=cancel,
            chat_model=self._chat_model,
            classify_error=self._classify_error,
            registry=self._registry,
            model=self._config.model,
            tools=self._registry.schemas(self._config.tool_names),
            max_output_tokens=self._config.max_output_tokens,
            max_steps=self._config.max_steps,
            provider_retries=self._config.provider_retries,
            workspace_dir=self._workspace_dir,
            clock=self._clock,
            sleep=self._sleep,
        )


def restored(values: Mapping[str, Any]) -> bool:
    """The strict serializer turns a type it may not load into a plain dict and only logs a
    warning (langgraph-checkpoint 4.3), so check the loaded state has the shapes we wrote."""
    messages: object = values.get("messages")
    sources: object = values.get("sources")
    if not isinstance(messages, list) or not isinstance(sources, list):
        return False
    return all(isinstance(m, BaseMessage) for m in cast(list[object], messages)) and all(
        isinstance(s, dict) and isinstance(cast(dict[str, object], s).get("file"), str)
        for s in cast(list[object], sources)
    )
