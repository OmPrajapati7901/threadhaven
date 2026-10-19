"""Runs under /api/v1: read a run and cancel it."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_api.auth.deps import AuthContext, current_user
from threadhaven_api.db import get_db
from threadhaven_contracts.conversations import RunSummary
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.states import TERMINAL, InvalidTransition
from threadhaven_core.runs.store import RunNotFound, RunStore
from threadhaven_core.runs.supervisor import RunSupervisor
from threadhaven_db.models import Run

router = APIRouter(prefix="/api/v1", tags=["runs"])


def run_summary(run: Run) -> RunSummary:
    return RunSummary(
        id=run.id, conversation_id=run.conversation_id, state=run.state, created_at=run.created_at
    )


@router.get("/runs/{run_id}", operation_id="getRun")
async def get_run(
    run_id: uuid.UUID,
    _: AuthContext = Depends(current_user),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> RunSummary:
    """Read a run's state."""
    run = await db.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run_summary(run)


async def cancel_without_task(store: RunStore, run_id: uuid.UUID) -> None:
    """Cancel a run no task is live for here (never started, or its owner is gone).

    A queued run goes straight to cancelled. Any other unfinished run goes to cancelling, which
    RunSupervisor.recover() settles as cancelled when it next picks the run up. Raises
    HTTPException 409 when the run has already finished.
    """
    state = await store.get_state(run_id)
    if state in TERMINAL:
        raise HTTPException(status_code=409, detail="The run has already finished")
    if state is RunState.CANCELLING:
        return
    target = RunState.CANCELLED if state is RunState.QUEUED else RunState.CANCELLING
    try:
        await store.transition(run_id, target, "cancel requested")
    except InvalidTransition:  # the run finished or moved on since we read it
        raise HTTPException(status_code=409, detail="The run has already finished") from None


@router.post("/runs/{run_id}/cancel", status_code=202, operation_id="cancelRun")
async def cancel_run(
    run_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(current_user),  # noqa: B008
) -> Response:
    """Ask a run to stop; it ends as cancelled."""
    supervisor: RunSupervisor | None = request.app.state.supervisor
    store = RunStore(request.app.state.sessionmaker, auth.workspace_id, request.app.state.event_bus)
    try:
        if supervisor is None or not await supervisor.cancel(auth.workspace_id, run_id):
            await cancel_without_task(store, run_id)
    except RunNotFound:
        raise HTTPException(status_code=404, detail="Run not found") from None
    return Response(status_code=202)
