"""Locked tests for P0-21: run budgets enforced by the agent loop and the usage ledger.
Scripted chat model (P1-02, ADR-0005), the shared locked fixtures (conftest.py), a fake clock;
no real waiting."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.events import (
    ErrorEvent,
    MessageCompleted,
    RunCompleted,
    RunEvent,
    ToolStarted,
    UsageUpdated,
)
from threadhaven_contracts.model_io import (
    Finished,
    ModelEvent,
    TextDelta,
    ToolCall,
    ToolCallReady,
    Usage,
)
from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.agent import BUDGET_TEXT, AgentLoop, LoopConfig
from threadhaven_core.runs.store import RunStore
from threadhaven_db.models import UsageRecord
from threadhaven_db.repositories.messages import MessageRepo
from threadhaven_db.scoping import scoped_session
from threadhaven_providers.scripted_chat import ScriptedChatModel

type Scope = tuple[uuid.UUID, uuid.UUID]
type Answers = Callable[[uuid.UUID], Awaitable[list[str]]]
type MakeLoop = Callable[..., AgentLoop]
type BudgetRun = Callable[..., Awaitable[uuid.UUID]]

MODEL = "scripted-model"  # the model conftest's make_loop configures
QUESTION = "When does my lease renew?"
SERVED = "served-model"
# 900 tokens per call and max_output_tokens=100 against max_total_tokens=2000: the first two
# calls fit (0 + prompt + 100, 900 + prompt + 100) and the third cannot (1800 + prompt + 100).
CALL_USAGE = Usage(input_tokens=800, output_tokens=100, served_model=SERVED)
CONFIG = LoopConfig(model=MODEL, max_output_tokens=100, connection_label="free-tier")
PARTIAL = "leases.md mentions the renewal; reading it to be sure."


def turn(text: str, *calls: tuple[str, str, str], usage: Usage = CALL_USAGE) -> list[ModelEvent]:
    ready = [ToolCallReady(call=ToolCall(id=i, name=n, arguments_json=a)) for i, n, a in calls]
    deltas = [TextDelta(text=text)] if text else []
    reason = "tool_calls" if calls else "stop"
    return [*deltas, *ready, usage, Finished(reason=reason)]


SEARCH = turn("", ("c1", "kb.search", '{"query": "lease renewal"}'))
READ = turn(PARTIAL, ("c2", "workspace.read_file", '{"path": "leases.md"}'))
NEVER = turn("Your lease renews on 1 March, see leases.md.")


@pytest.fixture
def budget_run(db: async_sessionmaker[AsyncSession], scope: Scope, store: RunStore) -> BudgetRun:
    """Save a user message the way the API does, then create a queued run with `budget`."""

    async def create(budget: dict[str, Any], question: str = QUESTION) -> uuid.UUID:
        workspace_id, conversation_id = scope
        async with scoped_session(db, workspace_id, write=True) as session:
            await MessageRepo(session).append(conversation_id, "user", question)
        return await store.create_run(conversation_id, budget)

    return create


@pytest.fixture
def usage_rows(
    db: async_sessionmaker[AsyncSession], scope: Scope
) -> Callable[[uuid.UUID], Awaitable[list[UsageRecord]]]:
    async def read(run_id: uuid.UUID) -> list[UsageRecord]:
        async with scoped_session(db, scope[0]) as session:
            statement = (
                select(UsageRecord).where(UsageRecord.run_id == run_id).order_by(UsageRecord.id)
            )
            return list((await session.execute(statement)).scalars())

    return read


async def execute(
    make_loop: MakeLoop, scope: Scope, run_id: uuid.UUID, model: ScriptedChatModel
) -> None:
    loop = make_loop(model, config=CONFIG)
    await loop.execute(scope[0], run_id, resume=None, cancel=asyncio.Event())


def of_type[T](events: Sequence[RunEvent], kind: type[T]) -> list[T]:
    return [event for event in events if isinstance(event, kind)]


def budget_error(events: Sequence[RunEvent]) -> ErrorEvent:
    (error,) = of_type(events, ErrorEvent)
    assert (error.category, error.retryable) == ("budget", False)
    return error


async def test_the_token_budget_stops_the_run_before_the_call_that_would_pass_it(
    store: RunStore,
    scope: Scope,
    budget_run: BudgetRun,
    make_loop: MakeLoop,
    answers: Answers,
) -> None:
    run_id = await budget_run({"max_total_tokens": 2_000})
    model = ScriptedChatModel(turns=[SEARCH, READ, NEVER])
    await execute(make_loop, scope, run_id, model)

    assert len(model.calls) == 2
    assert await store.get_state(run_id) is RunState.FAILED
    events = await store.events_after(run_id, 0)
    assert "tokens" in budget_error(events).message
    assert len(of_type(events, ToolStarted)) == 2  # both tool calls ran before the stop
    assert await answers(run_id) == [PARTIAL]  # the last assistant text is the partial answer
    (completed,) = of_type(events, MessageCompleted)
    assert completed.text == PARTIAL
    assert [done.outcome for done in of_type(events, RunCompleted)] == ["failed"]
    kinds = [event.type for event in events]
    assert kinds.index("error") < kinds.index("message.completed")


async def test_every_model_call_writes_one_usage_record_and_one_usage_event(
    store: RunStore,
    scope: Scope,
    budget_run: BudgetRun,
    make_loop: MakeLoop,
    usage_rows: Callable[[uuid.UUID], Awaitable[list[UsageRecord]]],
) -> None:
    run_id = await budget_run({"max_total_tokens": 2_000})
    await execute(make_loop, scope, run_id, ScriptedChatModel(turns=[SEARCH, READ, NEVER]))

    rows = await usage_rows(run_id)
    assert len(rows) == 2
    for row in rows:
        assert row.workspace_id == scope[0]
        assert (row.model_name, row.served_model, row.connection_label) == (
            MODEL,
            SERVED,
            "free-tier",
        )
        assert (row.input_tokens, row.output_tokens, row.cached_tokens) == (800, 100, 0)
        assert row.cost_usd == 0
        assert row.latency_ms >= 0
    assert all(row.step_id is not None for row in rows)
    assert len({row.step_id for row in rows}) == 2  # one record per model step
    updates = of_type(await store.events_after(run_id, 0), UsageUpdated)
    assert [(u.tokens_in, u.tokens_out) for u in updates] == [(800, 100), (800, 100)]
    assert [u.tokens_remaining for u in updates] == [1_100, 200]  # decreasing
    assert [u.step_id for u in updates] == [row.step_id for row in rows]


async def test_max_steps_stops_the_run_before_the_second_call(
    store: RunStore,
    scope: Scope,
    budget_run: BudgetRun,
    make_loop: MakeLoop,
    answers: Answers,
    usage_rows: Callable[[uuid.UUID], Awaitable[list[UsageRecord]]],
) -> None:
    run_id = await budget_run({"max_steps": 1})
    model = ScriptedChatModel(turns=[SEARCH, NEVER])
    await execute(make_loop, scope, run_id, model)

    assert len(model.calls) == 1
    assert await store.get_state(run_id) is RunState.FAILED
    events = await store.events_after(run_id, 0)
    assert "steps" in budget_error(events).message
    assert await answers(run_id) == [BUDGET_TEXT]  # the model only called tools: a fixed note
    assert len(await usage_rows(run_id)) == 1


async def test_a_prompt_larger_than_the_budget_stops_the_run_before_any_call(
    store: RunStore,
    scope: Scope,
    budget_run: BudgetRun,
    make_loop: MakeLoop,
    answers: Answers,
    usage_rows: Callable[[uuid.UUID], Awaitable[list[UsageRecord]]],
) -> None:
    run_id = await budget_run({"max_total_tokens": 2_000}, "x" * 8_000)  # >= 2001 tokens alone
    model = ScriptedChatModel(turns=[NEVER])
    await execute(make_loop, scope, run_id, model)

    assert model.calls == []
    assert await store.get_state(run_id) is RunState.FAILED
    events = await store.events_after(run_id, 0)
    assert "tokens" in budget_error(events).message
    assert of_type(events, UsageUpdated) == []
    assert await answers(run_id) == [BUDGET_TEXT]
    assert await usage_rows(run_id) == []


async def test_usage_recorded_before_a_restart_counts_against_the_budget(
    store: RunStore,
    scope: Scope,
    budget_run: BudgetRun,
    make_loop: MakeLoop,
    usage_rows: Callable[[uuid.UUID], Awaitable[list[UsageRecord]]],
) -> None:
    run_id = await budget_run({"max_total_tokens": 2_000})
    spent = Usage(input_tokens=1_900, output_tokens=50)
    await store.record_usage(
        run_id,
        None,
        spent,
        connection_label="local",
        model_name=MODEL,
        latency_ms=7,
        tokens_remaining=50,
    )
    (recorded,) = of_type(await store.events_after(run_id, 0), UsageUpdated)
    assert (recorded.tokens_in, recorded.tokens_out, recorded.tokens_remaining) == (1_900, 50, 50)
    (row,) = await usage_rows(run_id)
    assert (row.step_id, row.served_model, row.latency_ms) == (None, None, 7)

    model = ScriptedChatModel(turns=[NEVER])
    await execute(make_loop, scope, run_id, model)  # a fresh guard, seeded from the ledger

    assert model.calls == []
    assert await store.get_state(run_id) is RunState.FAILED
    assert "tokens" in budget_error(await store.events_after(run_id, 0)).message
