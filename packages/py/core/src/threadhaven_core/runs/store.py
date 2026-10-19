"""Run transactions and the event log; publish events only after their write commits."""

import uuid
from collections.abc import Sequence
from typing import Any, Final, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.budget import ConnectionLabel, RunBudget
from threadhaven_contracts.events import FileCitation, RunEvent, RunStateChanged, StepDiscarded
from threadhaven_contracts.model_io import ChatMessage, Usage
from threadhaven_contracts.runs import RunState, StepState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.rows import CHECKPOINT_VERSION as CHECKPOINT_VERSION
from threadhaven_core.runs.rows import Checkpoint as Checkpoint
from threadhaven_core.runs.rows import UnsupportedCheckpoint as UnsupportedCheckpoint
from threadhaven_core.runs.rows import decode_checkpoint, event_from_row
from threadhaven_core.runs.states import TERMINAL, check_transition
from threadhaven_core.runs.transcript import history_for, save_answer
from threadhaven_core.runs.usage import append_event, save_usage, sum_tokens
from threadhaven_db.base import utc_now
from threadhaven_db.models import Conversation, Run, Step
from threadhaven_db.models import RunEvent as RunEventRow
from threadhaven_db.scoping import scoped_session

UNFINISHED: Final = (StepState.PENDING, StepState.RUNNING)
# Run state changes only through transition(), which calls check_transition() and writes these.
TRANSITION_ONLY: Final = frozenset({"run.state_changed", "run.completed"})


class RunNotFound(LookupError):
    """Raised by every method given a run_id that does not exist in this workspace."""


class StepNotFound(RunNotFound):
    """Raised by a step method given a step_id that does not exist in this workspace."""


class RunStore:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        workspace_id: uuid.UUID,
        bus: EventBus,
    ) -> None:
        self._factory = factory
        self._workspace_id = workspace_id
        self._bus = bus

    async def create_run(self, conversation_id: uuid.UUID, budget: dict[str, Any]) -> uuid.UUID:
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            run_id, event = await self._create_run(session, conversation_id, budget)
        self._bus.publish(event)
        return run_id

    async def transition(
        self, run_id: uuid.UUID, target: RunState, reason: str | None = None
    ) -> RunStateChanged:
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            changed, events = await self._transition(session, run_id, target, reason)
        self._publish_all(events)
        return changed

    async def transition_as(
        self, run_id: uuid.UUID, target: RunState, owner: str, reason: str | None = None
    ) -> RunStateChanged | None:
        """Transition only while `owner` holds the run's lease, checked in the same write (a
        fence against a stale owner). Returns None and writes nothing when it does not; a
        terminal target also clears the lease in that write."""
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            run = await self._require_run(session, run_id)
            if run.lease_owner != owner:
                return None
            changed, events = await self._transition(session, run_id, target, reason)
            if target in TERMINAL:
                run.lease_owner, run.lease_expires_at = None, None
        self._publish_all(events)
        return changed

    async def append(
        self,
        run_id: uuid.UUID,
        event_type: str,
        fields: dict[str, Any],
        step_id: uuid.UUID | None = None,
    ) -> RunEvent:
        if event_type in TRANSITION_ONLY:
            raise ValueError(f"{event_type} is written only by RunStore.transition")
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            await self._require_run(session, run_id)
            event = await self._append(session, run_id, event_type, fields, step_id)
        self._bus.publish(event)
        return event

    async def start_step(self, run_id: uuid.UUID, kind: str) -> tuple[uuid.UUID, int]:
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            await self._require_run(session, run_id)
            highest = await session.scalar(select(func.max(Step.idx)).where(Step.run_id == run_id))
            step = Step(
                workspace_id=self._workspace_id,
                run_id=run_id,
                idx=(highest or 0) + 1,
                kind=kind,
                state=StepState.RUNNING,
            )
            session.add(step)
            await session.flush()
            return step.id, step.idx

    async def finish_step(
        self, step_id: uuid.UUID, state: StepState, checkpoint: dict[str, Any]
    ) -> None:
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            step = await self._require_step(session, step_id)
            step.state = state
            step.checkpoint = {"v": CHECKPOINT_VERSION, **checkpoint}
            step.ended_at = utc_now()

    async def discard_step(
        self, step_id: uuid.UUID, reason: Literal["provider_error", "interrupted"]
    ) -> StepDiscarded:
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            step = await self._require_step(session, step_id)
            discarded = await self._discard_step(session, step, reason)
        self._bus.publish(discarded)
        return discarded

    async def discard_unfinished_steps(self, run_id: uuid.UUID) -> list[uuid.UUID]:
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            await self._require_run(session, run_id)
            statement = (
                select(Step)
                .where(Step.run_id == run_id, Step.state.in_(UNFINISHED))
                .order_by(Step.idx)
            )
            steps = list((await session.execute(statement)).scalars())
            events = [await self._discard_step(session, step, "interrupted") for step in steps]
        self._publish_all(events)
        return [step.id for step in steps]

    async def complete_run(
        self,
        run_id: uuid.UUID,
        *,
        text: str,
        citations: list[FileCitation],
        outcome: Literal["completed", "completed_with_warnings", "failed"],
        step_id: uuid.UUID | None,
    ) -> None:
        """Save the answer, message.completed and the move to `outcome` in one transaction;
        InvalidTransition, with nothing written, when the run cannot move to `outcome`."""
        target = RunState(outcome)
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            run = await self._require_run(session, run_id)
            check_transition(run.state, target)
            message = await save_answer(session, run, text)
            fields = {"message_id": message.id, "text": text, "citations": citations}
            done = await self._append(session, run_id, "message.completed", fields, step_id)
            _, events = await self._transition(session, run_id, target, None)
        self._publish_all([done, *events])

    async def record_usage(
        self,
        run_id: uuid.UUID,
        step_id: uuid.UUID | None,
        usage: Usage,
        *,
        connection_label: ConnectionLabel,
        model_name: str,
        latency_ms: int,
        tokens_remaining: int,
    ) -> None:
        async with scoped_session(self._factory, self._workspace_id, write=True) as session:
            run = await self._require_run(session, run_id)
            await save_usage(session, run, step_id, usage, connection_label, model_name, latency_ms)
            fields = {"tokens_in": usage.input_tokens, "tokens_out": usage.output_tokens}
            fields["tokens_remaining"] = tokens_remaining
            event = await self._append(session, run_id, "usage.updated", fields, step_id)
        self._bus.publish(event)

    async def load_budget(self, run_id: uuid.UUID) -> RunBudget:
        async with scoped_session(self._factory, self._workspace_id) as session:
            return RunBudget.model_validate((await self._require_run(session, run_id)).budget)

    async def tokens_used(self, run_id: uuid.UUID) -> int:
        async with scoped_session(self._factory, self._workspace_id) as session:
            await self._require_run(session, run_id)
            return await sum_tokens(session, run_id)

    async def load_history(self, run_id: uuid.UUID) -> list[ChatMessage]:
        async with scoped_session(self._factory, self._workspace_id) as session:
            return await history_for(session, await self._require_run(session, run_id))

    async def last_checkpoint(self, run_id: uuid.UUID) -> Checkpoint | None:
        async with scoped_session(self._factory, self._workspace_id) as session:
            await self._require_run(session, run_id)
            statement = (
                select(Step)
                .where(Step.run_id == run_id, Step.state == StepState.SUCCEEDED)
                .order_by(Step.idx.desc())
                .limit(1)
            )
            step = (await session.execute(statement)).scalar_one_or_none()
        return None if step is None else decode_checkpoint(step.idx, step.checkpoint)

    async def events_after(
        self, run_id: uuid.UUID, after_seq: int, limit: int = 500
    ) -> list[RunEvent]:
        async with scoped_session(self._factory, self._workspace_id) as session:
            await self._require_run(session, run_id)
            statement = (
                select(RunEventRow)
                .where(RunEventRow.run_id == run_id, RunEventRow.seq > after_seq)
                .order_by(RunEventRow.seq)
                .limit(limit)
            )
            rows = list((await session.execute(statement)).scalars())
        return [event_from_row(row) for row in rows]

    async def get_state(self, run_id: uuid.UUID) -> RunState:
        async with scoped_session(self._factory, self._workspace_id) as session:
            return (await self._require_run(session, run_id)).state

    async def _create_run(
        self, session: AsyncSession, conversation_id: uuid.UUID, budget: dict[str, Any]
    ) -> tuple[uuid.UUID, RunEvent]:
        conversation = await session.get(Conversation, conversation_id)
        if conversation is None:
            raise LookupError(f"conversation {conversation_id} not found")
        run = Run(
            workspace_id=self._workspace_id,
            conversation_id=conversation_id,
            state=RunState.QUEUED,
            budget=budget,
        )
        session.add(run)
        await session.flush()
        fields = {"from_state": None, "to_state": RunState.QUEUED}
        event = await self._append(session, run.id, "run.state_changed", fields, None)
        return run.id, event

    async def _transition(
        self, session: AsyncSession, run_id: uuid.UUID, target: RunState, reason: str | None
    ) -> tuple[RunStateChanged, list[RunEvent]]:
        run = await self._require_run(session, run_id)
        check_transition(run.state, target)
        previous, now = run.state, utc_now()
        run.state = target
        if target is RunState.RUNNING and run.started_at is None:
            run.started_at = now
        if target in TERMINAL:
            run.ended_at = now
        fields = {"from_state": previous, "to_state": target, "reason": reason}
        changed = await self._append(session, run_id, "run.state_changed", fields, None)
        assert isinstance(changed, RunStateChanged)  # noqa: S101 (narrowing for the type checker)
        events: list[RunEvent] = [changed]
        if target in TERMINAL:
            completed = await self._append(
                session, run_id, "run.completed", {"outcome": target.value}, None
            )
            events.append(completed)
        return changed, events

    async def _append(
        self,
        session: AsyncSession,
        run_id: uuid.UUID,
        event_type: str,
        fields: dict[str, Any],
        step_id: uuid.UUID | None,
    ) -> RunEvent:
        return await append_event(session, self._workspace_id, run_id, event_type, fields, step_id)

    async def _discard_step(
        self, session: AsyncSession, step: Step, reason: Literal["provider_error", "interrupted"]
    ) -> StepDiscarded:
        step.state = StepState.FAILED if reason == "provider_error" else StepState.INTERRUPTED
        step.ended_at = utc_now()
        event = await self._append(
            session, step.run_id, "step.discarded", {"reason": reason}, step.id
        )
        assert isinstance(event, StepDiscarded)  # noqa: S101 (narrowing for the type checker)
        return event

    async def _require_run(self, session: AsyncSession, run_id: uuid.UUID) -> Run:
        run = await session.get(Run, run_id)
        if run is None:
            raise RunNotFound(f"run {run_id} not found")
        return run

    async def _require_step(self, session: AsyncSession, step_id: uuid.UUID) -> Step:
        step = await session.get(Step, step_id)
        if step is None:
            raise StepNotFound(f"step {step_id} not found")
        return step

    def _publish_all(self, events: Sequence[RunEvent]) -> None:
        for event in events:
            self._bus.publish(event)
