"""Mapping between stored rows (run events, step checkpoints) and typed values."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from pydantic import TypeAdapter

from threadhaven_contracts.events import RunEvent
from threadhaven_db.models import RunEvent as RunEventRow

CHECKPOINT_VERSION: Final = 1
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


class UnsupportedCheckpoint(Exception):
    """Raised when a stored checkpoint's v is not CHECKPOINT_VERSION."""


@dataclass(frozen=True)
class Checkpoint:
    step_idx: int
    data: dict[str, Any]  # without the stored "v" key


def decode_checkpoint(step_idx: int, stored: dict[str, Any]) -> Checkpoint:
    data = dict(stored)
    version = data.pop("v", None)
    if version != CHECKPOINT_VERSION:
        raise UnsupportedCheckpoint(f"checkpoint v{version!r} is not v{CHECKPOINT_VERSION}")
    return Checkpoint(step_idx=step_idx, data=data)
