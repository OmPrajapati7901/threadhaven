"""P0-22 locked test: ten scripted runs survive five SIGKILLs of their worker.

Slow (real subprocesses and real time), so it runs only when THREADHAVEN_RUN_RECOVERY=1, which
`just recovery` sets.
"""

import json
import os
import uuid
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from threadhaven_contracts.events import MessageCompleted, MessageDelta, RunEvent, StepDiscarded
from threadhaven_core.runs.rows import event_from_row
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Message, Run
from threadhaven_db.models import RunEvent as RunEventRow
from threadhaven_db.repositories.messages import message_text
from threadhaven_db.scoping import ALLOW_UNSCOPED_OPTION
from threadhaven_evals.recovery.harness import run_recovery

pytestmark = pytest.mark.skipif(
    os.environ.get("THREADHAVEN_RUN_RECOVERY") != "1",
    reason="slow kill -9 harness: run it with `just recovery`",
)

SCRIPT = Path(__file__).resolve().parents[1] / "fixtures" / "recovery_script.json"
UNSCOPED = {ALLOW_UNSCOPED_OPTION: True}


def scripted_answer() -> str:
    """The text the script's last turn streams: every run's answer."""
    turns = json.loads(SCRIPT.read_text(encoding="utf-8"))["turns"]
    return "".join(event["text"] for event in turns[-1] if event["type"] == "text_delta")


def scripted_effect_labels() -> list[str]:
    """The labels of the script's fake.effect calls: every run performs each once."""
    turns = json.loads(SCRIPT.read_text(encoding="utf-8"))["turns"]
    calls = [event["call"] for turn in turns for event in turn if event["type"] == "tool_call"]
    return sorted(json.loads(call["arguments_json"])["label"] for call in calls)


def logged_effect_labels(data_dir: Path) -> dict[str, list[str]]:
    """Each run's effect labels in effects.log (`run_id:tool_call_id<TAB>label` lines)."""
    text = (data_dir / "effects.log").read_text(encoding="utf-8")
    assert text.endswith("\n"), "effects.log ends with a partial line"
    labels: dict[str, list[str]] = defaultdict(list)
    for line in text.splitlines():
        key, separator, label = line.partition("\t")
        assert separator, f"malformed effects.log line {line!r}"
        labels[key.split(":", 1)[0]].append(label)
    return labels


def replay_answer(events: Sequence[RunEvent]) -> str:
    """The P0-20 rule: deltas build one segment per step, step.discarded drops that step's
    segment, and the answer is the remaining segments in order."""
    segments: dict[uuid.UUID | None, str] = {}
    for event in events:
        if isinstance(event, MessageDelta):
            segments[event.step_id] = segments.get(event.step_id, "") + event.text
        elif isinstance(event, StepDiscarded):
            segments.pop(event.step_id, None)
    return "".join(segments.values())


async def read_runs(
    data_dir: Path,
) -> tuple[list[uuid.UUID], dict[uuid.UUID, list[RunEvent]], dict[uuid.UUID, list[str]]]:
    """(run ids, each run's events in seq order, each run's saved assistant texts)."""
    engine = create_engine(database_url(data_dir))
    try:
        async with async_sessionmaker(engine)() as session:
            runs = await session.scalars(select(Run.id).execution_options(**UNSCOPED))
            run_ids = list(runs)
            rows = await session.scalars(
                select(RunEventRow)
                .order_by(RunEventRow.run_id, RunEventRow.seq)
                .execution_options(**UNSCOPED)
            )
            events: dict[uuid.UUID, list[RunEvent]] = defaultdict(list)
            for row in rows:
                events[row.run_id].append(event_from_row(row))
            messages = await session.scalars(
                select(Message)
                .where(Message.role == "assistant")
                .order_by(Message.seq)
                .execution_options(**UNSCOPED)
            )
            answers: dict[uuid.UUID, list[str]] = defaultdict(list)
            for message in messages:
                assert message.run_id is not None
                answers[message.run_id].append(message_text(message))
    finally:
        await engine.dispose()
    return run_ids, events, answers


async def test_ten_runs_survive_five_kills_without_duplicates(tmp_path: Path) -> None:
    data_dir = tmp_path / ".data"

    report = await run_recovery(runs=10, kills=5, seed=0, data_dir=data_dir)

    assert report.runs == 10
    assert report.kills == 5
    assert report.completed == 10
    assert report.duplicate_effects == 0
    assert report.duplicate_messages == 0
    assert report.resumed_attempts >= 1

    answer = scripted_answer()
    run_ids, events, answers = await read_runs(data_dir)
    assert len(run_ids) == 10
    effects = logged_effect_labels(data_dir)
    assert set(effects) == {str(run_id) for run_id in run_ids}
    for run_id in run_ids:
        run_events = events[run_id]
        assert replay_answer(run_events) == answer, f"run {run_id} replays a different answer"
        completed = [event for event in run_events if isinstance(event, MessageCompleted)]
        assert [event.text for event in completed] == [answer]
        assert answers[run_id] == [answer]
        assert sorted(effects[str(run_id)]) == scripted_effect_labels()
