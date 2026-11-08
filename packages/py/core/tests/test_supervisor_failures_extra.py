"""Branch tests for the P1-03 review fix: a run the supervisor fails gets an error event, written
in the same fenced write as the failed state and before run.completed, so clients see a cause."""

import asyncio
import uuid

import pytest

from packages.py.core.tests.test_supervisor_extra import Behaviour, Env
from packages.py.core.tests.test_supervisor_extra import env as env
from threadhaven_contracts.events import ErrorEvent
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.states import FAILURE_MESSAGES, failure_error
from threadhaven_core.runs.store import RunStore


async def explode(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
    raise RuntimeError("a bug inside the executor, with sk-secret-detail")


async def give_up(store: RunStore, run_id: uuid.UUID, cancel: asyncio.Event) -> None:
    return  # leaves the run running: the supervisor fails it as executor_incomplete


@pytest.mark.parametrize(
    ("behaviour", "reason"), [(explode, "executor_error"), (give_up, "executor_incomplete")]
)
async def test_a_supervisor_failure_writes_an_error_event_before_run_completed(
    env: Env, behaviour: Behaviour, reason: str
) -> None:
    supervisor, _ = env.supervisor(behaviour)
    run_id = await env.run()

    await supervisor.submit(env.workspace, run_id)
    await env.until_released(run_id)

    assert await env.store().get_state(run_id) is RunState.FAILED
    events = await env.store().events_after(run_id, 0)
    (error,) = [e for e in events if isinstance(e, ErrorEvent)]
    assert (error.category, error.message, error.retryable) == (
        "internal",
        FAILURE_MESSAGES[reason],
        False,
    )
    assert "sk-secret" not in error.message  # exception text never reaches the event
    kinds = [e.type for e in events]
    assert kinds.index("error") < kinds.index("run.completed")


def test_an_unknown_reason_still_gets_a_message() -> None:
    assert failure_error("something_new")["message"] == "the run failed (something_new)"
