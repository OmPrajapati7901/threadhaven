"""Locked tests for P0-18: complete_run writes the answer, its event and the terminal state
together, or nothing at all."""

import uuid
from collections.abc import Awaitable, Callable

import pytest

from threadhaven_contracts.events import FileCitation
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.states import InvalidTransition
from threadhaven_core.runs.store import RunStore

type Answers = Callable[[uuid.UUID], Awaitable[list[str]]]
type NewRun = Callable[..., Awaitable[uuid.UUID]]

CITATION = FileCitation(file="leases.md", snippet="renewal date is 1 March")


async def test_complete_run_on_a_run_that_cannot_reach_the_outcome_writes_nothing(
    store: RunStore, new_run: NewRun, answers: Answers
) -> None:
    run_id = await new_run()  # queued: it cannot move straight to completed
    before = await store.events_after(run_id, 0)

    with pytest.raises(InvalidTransition):
        await store.complete_run(
            run_id, text="Too early.", citations=[CITATION], outcome="completed", step_id=None
        )

    assert await answers(run_id) == []
    assert await store.events_after(run_id, 0) == before
    assert await store.get_state(run_id) is RunState.QUEUED


async def test_complete_run_on_a_finished_run_writes_nothing(
    store: RunStore, new_run: NewRun, answers: Answers
) -> None:
    run_id = await new_run()
    await store.transition(run_id, RunState.RUNNING)
    await store.complete_run(
        run_id, text="Once.", citations=[CITATION], outcome="completed", step_id=None
    )
    before = await store.events_after(run_id, 0)

    with pytest.raises(InvalidTransition):
        await store.complete_run(
            run_id, text="Twice.", citations=[], outcome="failed", step_id=None
        )

    assert await answers(run_id) == ["Once."]
    assert await store.events_after(run_id, 0) == before
