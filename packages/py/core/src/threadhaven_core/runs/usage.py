"""Session-taking ledger helpers; RunStore owns transactions and event publication."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_contracts.budget import ConnectionLabel
from threadhaven_contracts.events import RunEvent
from threadhaven_contracts.model_io import Usage
from threadhaven_core.runs.rows import build_event, event_to_row
from threadhaven_db.base import utc_now
from threadhaven_db.models import Run, Step, UsageRecord
from threadhaven_db.models import RunEvent as RunEventRow


async def save_usage(
    session: AsyncSession,
    run: Run,
    step_id: uuid.UUID | None,
    usage: Usage,
    connection_label: ConnectionLabel,
    model_name: str,
    latency_ms: int,
) -> None:
    if step_id is not None:
        step = await session.get(Step, step_id)
        if step is None or step.run_id != run.id:
            raise ValueError("usage step does not belong to this run")
    session.add(
        UsageRecord(
            workspace_id=run.workspace_id,
            run_id=run.id,
            step_id=step_id,
            connection_label=connection_label,
            model_name=model_name,
            served_model=usage.served_model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_tokens=usage.cached_input_tokens,
            latency_ms=latency_ms,
        )
    )


async def sum_tokens(session: AsyncSession, run_id: uuid.UUID) -> int:
    statement = select(func.sum(UsageRecord.input_tokens + UsageRecord.output_tokens)).where(
        UsageRecord.run_id == run_id
    )
    return (await session.scalar(statement)) or 0


async def append_event(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    run_id: uuid.UUID,
    event_type: str,
    fields: dict[str, object],
    step_id: uuid.UUID | None,
) -> RunEvent:
    highest = await session.scalar(
        select(func.max(RunEventRow.seq)).where(RunEventRow.run_id == run_id)
    )
    event = build_event(run_id, (highest or 0) + 1, utc_now(), event_type, fields, step_id)
    session.add(event_to_row(event, workspace_id))
    await session.flush()
    return event
