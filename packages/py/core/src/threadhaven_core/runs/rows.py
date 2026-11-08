"""Mapping between stored rows (run events) and typed values, and the step checkpoint version."""

import uuid
from datetime import datetime
from typing import Any, Final

from pydantic import TypeAdapter

from threadhaven_contracts.events import RunEvent
from threadhaven_db.models import RunEvent as RunEventRow

CHECKPOINT_VERSION: Final = 2  # P1-03: step metadata only; the graph state lives in LangGraph
EVENT_ADAPTER: Final[TypeAdapter[RunEvent]] = TypeAdapter(RunEvent)

# Envelope fields live in their own columns; the payload column holds everything else.
ENVELOPE_FIELDS: Final = frozenset({"v", "run_id", "seq", "ts", "step_id", "type"})
STEP_REQUIRED: Final = frozenset(
    {"message.delta", "tool.started", "tool.completed", "step.discarded"}
)


def build_event(
    run_id: uuid.UUID,
    seq: int,
    ts: datetime,
    event_type: str,
    fields: dict[str, Any],
    step_id: uuid.UUID | None,
) -> RunEvent:
    """Validate `fields` by building the matching event. Raises ValueError (ValidationError)."""
    clashes = ENVELOPE_FIELDS & fields.keys()
    if clashes:
        raise ValueError(f"fields must not set envelope fields: {sorted(clashes)}")
    if event_type in STEP_REQUIRED and step_id is None:
        raise ValueError(f"{event_type} requires a step_id")
    return EVENT_ADAPTER.validate_python(
        {**fields, "type": event_type, "run_id": run_id, "seq": seq, "ts": ts, "step_id": step_id}
    )


def event_to_row(event: RunEvent, workspace_id: uuid.UUID) -> RunEventRow:
    return RunEventRow(
        workspace_id=workspace_id,
        run_id=event.run_id,
        seq=event.seq,
        v=event.v,
        step_id=event.step_id,
        type=event.type,
        payload=event.model_dump(mode="json", exclude=set(ENVELOPE_FIELDS)),
        created_at=event.ts,
    )


def event_from_row(row: RunEventRow) -> RunEvent:
    return EVENT_ADAPTER.validate_python(
        {
            **row.payload,
            "type": row.type,
            "v": row.v,
            "run_id": row.run_id,
            "seq": row.seq,
            "ts": row.created_at,
            "step_id": row.step_id,
        }
    )
