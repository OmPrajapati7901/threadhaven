"""GET /runs/{run_id}/events: replay a run's stored events, then tail the bus until it completes."""

import uuid
from collections.abc import AsyncGenerator
from typing import Any, Final

from fastapi import APIRouter, Depends, HTTPException, Request
from sse_starlette import EventSourceResponse

from threadhaven_api.auth.deps import AuthContext, current_user
from threadhaven_contracts.events import RunEvent
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunNotFound, RunStore

PAGE_SIZE: Final = 500
PING_SECONDS: Final = 15
COMPLETED: Final = "run.completed"
EVENT_SCHEMA_REF: Final = "#/components/schemas/RunEvent"

router = APIRouter(prefix="/api/v1")


def frame(event: RunEvent) -> dict[str, Any]:
    return {"id": str(event.seq), "event": event.type, "data": event.model_dump_json()}


def start_seq(request: Request, after_seq: int | None) -> int:
    """Last-Event-ID wins over ?after_seq=, which wins over 0."""
    header = request.headers.get("last-event-id")
    if header is None:
        return max(after_seq or 0, 0)
    try:
        return max(int(header), 0)
    except ValueError:
        raise HTTPException(status_code=400, detail="Last-Event-ID must be an integer") from None


async def replay_then_tail(
    request: Request, store: RunStore, bus: EventBus, run_id: uuid.UUID, start: int
) -> AsyncGenerator[dict[str, Any]]:
    """Subscribe first, replay from the store, then drain the queue, skipping seen sequences."""
    queue = bus.subscribe(run_id)
    try:
        last = start
        while True:
            page = await store.events_after(run_id, last, PAGE_SIZE)
            for event in page:
                last = event.seq
                yield frame(event)
                if event.type == COMPLETED:
                    return
            if len(page) < PAGE_SIZE:
                break
        while not await request.is_disconnected():
            item = await queue.get()
            if item is None:  # the bus dropped this subscriber; the client replays on reconnect
                return
            if item.seq <= last:
                continue
            last = item.seq
            yield frame(item)
            if item.type == COMPLETED:
                return
    finally:
        bus.unsubscribe(run_id, queue)


@router.get(
    "/runs/{run_id}/events",
    operation_id="streamRunEvents",
    response_class=EventSourceResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"$ref": EVENT_SCHEMA_REF}}}}},
)
async def stream_run_events(
    run_id: uuid.UUID,
    request: Request,
    after_seq: int | None = None,
    auth: AuthContext = Depends(current_user),  # noqa: B008
) -> EventSourceResponse:
    """Stream a run's events as SSE: replay after Last-Event-ID, then follow live events."""
    bus: EventBus = request.app.state.event_bus
    store = RunStore(request.app.state.sessionmaker, auth.workspace_id, bus)
    start = start_seq(request, after_seq)
    try:
        await store.get_state(run_id)
    except RunNotFound:
        raise HTTPException(status_code=404, detail="Run not found") from None
    return EventSourceResponse(
        replay_then_tail(request, store, bus, run_id, start), ping=PING_SECONDS
    )
