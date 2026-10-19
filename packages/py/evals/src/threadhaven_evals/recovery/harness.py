"""Kill -9 recovery harness (P0-22): queued scripted runs, a worker killed with SIGKILL at
seeded random moments and restarted, then a report built from the database and effects.log.

`python -m threadhaven_evals.recovery.cli --seed N` prints the report and its verdict.

`fake.effect` deduplicates a re-call with a logged run_id:tool_call_id key (a crash between the
effect and the end of its tool step re-runs the call). Such repeats are detected and reported as
`repeated_calls`, but they are informational, not failures: the card's P0 promise is that a
repeat is detected rather than silently duplicated, and M3's effect claims prevent re-execution.
A duplicate effect (the same labelled effect performed twice) is a runtime bug.
"""

import asyncio
import os
import random
import signal
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Final

from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

import threadhaven_db
from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Conversation, Message, Run, User, Workspace
from threadhaven_db.repositories.messages import MessageRepo
from threadhaven_db.scoping import scoped_session
from threadhaven_evals.recovery.effect_tool import EffectAudit, audit_effects, scripted_labels
from threadhaven_evals.recovery.worker import EFFECTS_LOG, READY, UNSCOPED

SCRIPT: Final = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "recovery_script.json"
ALEMBIC_INI: Final = Path(threadhaven_db.__file__).resolve().parents[2] / "alembic.ini"
DELAY_S: Final = 0.1  # per scripted event: the answer streams for ~2.7 s, longer than a window
KILL_WINDOW_S: Final = (0.3, 1.8)  # a kill lands this long after runs can make progress
LEASE_SECONDS: Final = 2
HEARTBEAT_SECONDS: Final = 1
READY_TIMEOUT_S: Final = 30.0
OVERALL_TIMEOUT_S: Final = 240.0
WORKER_LOG: Final = "worker.log"  # the workers' stderr, inside data_dir
QUESTION: Final = "Record both effects, then answer."
DONE: Final = frozenset({RunState.COMPLETED, RunState.COMPLETED_WITH_WARNINGS})


@dataclass(frozen=True)
class RecoveryReport:
    runs: int
    completed: int
    kills: int
    duplicate_effects: int
    duplicate_messages: int  # runs that saved more than one assistant message
    resumed_attempts: int


class RecoveryFailed(RuntimeError):
    """The worker crashed, never became ready, or the runs did not finish in time."""


def kill_offsets(seed: int, kills: int) -> list[float]:
    rng = random.Random(seed)  # noqa: S311 (reproducible kill times, not security)
    return [rng.uniform(*KILL_WINDOW_S) for _ in range(kills)]


def upgrade(data_dir: Path) -> None:
    """Create data_dir and migrate its database to head. Blocking."""
    data_dir.mkdir(parents=True, exist_ok=True)
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", database_url(data_dir))
    command.upgrade(config, "head")


async def create_runs(data_dir: Path, count: int) -> list[uuid.UUID]:
    """One workspace, and per run a conversation with a user message and a queued run."""
    engine = create_engine(database_url(data_dir))
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            user = User(display_name="Recovery", password_hash="-")  # noqa: S106
            session.add(user)
            await session.flush()
            workspace = Workspace(owner_user_id=user.id, name="recovery")
            session.add(workspace)
            await session.commit()
        store = RunStore(factory, workspace.id, EventBus())
        run_ids: list[uuid.UUID] = []
        for index in range(count):
            async with scoped_session(factory, workspace.id, write=True) as session:
                conversation = Conversation(workspace_id=workspace.id, title=f"run {index}")
                session.add(conversation)
                await session.flush()
                await MessageRepo(session).append(conversation.id, "user", QUESTION)
            run_ids.append(await store.create_run(conversation.id, {"max_steps": 10}))
        return run_ids
    finally:
        await engine.dispose()


@dataclass(frozen=True)
class Evidence:
    """Verdict inputs beyond the report, whose fields the card fixes."""

    answers_not_one: int  # completed runs that saved zero or several assistant messages
    effects: EffectAudit


async def collect(
    data_dir: Path, run_ids: Sequence[uuid.UUID], kills: int
) -> tuple[RecoveryReport, Evidence]:
    engine = create_engine(database_url(data_dir))
    try:
        async with async_sessionmaker(engine)() as session:
            query = select(Run).where(Run.id.in_(run_ids)).execution_options(**UNSCOPED)
            runs = list(await session.scalars(query))
            answers = (
                select(Message.run_id, func.count())
                .where(Message.run_id.in_(run_ids), Message.role == "assistant")
                .group_by(Message.run_id)
            )
            rows = await session.execute(answers.execution_options(**UNSCOPED))
            counts: dict[uuid.UUID | None, int] = dict(rows.all())
    finally:
        await engine.dispose()
    labels = scripted_labels(SCRIPT)
    audit = audit_effects(data_dir / EFFECTS_LOG, [str(run_id) for run_id in run_ids], labels)
    report = RecoveryReport(
        runs=len(runs),
        completed=sum(1 for run in runs if run.state in DONE),
        kills=kills,
        duplicate_effects=audit.duplicates,
        duplicate_messages=sum(1 for count in counts.values() if count > 1),
        resumed_attempts=sum(max(run.attempt - 1, 0) for run in runs),
    )
    not_one = sum(1 for run in runs if run.state in DONE and counts.get(run.id, 0) != 1)
    return report, Evidence(answers_not_one=not_one, effects=audit)


def worker_env(data_dir: Path) -> dict[str, str]:
    return {
        **os.environ,
        "THREADHAVEN_DATA_DIR": str(data_dir),
        "THREADHAVEN_KB_DIR": str(data_dir / "kb"),
        "THREADHAVEN_MODEL_PROVIDER": "fake",
        "THREADHAVEN_MODEL_NAME": "recovery-script",
        "THREADHAVEN_LEASE_SECONDS": str(LEASE_SECONDS),
        "THREADHAVEN_HEARTBEAT_SECONDS": str(HEARTBEAT_SECONDS),
    }


@dataclass(frozen=True)
class WorkerCommand:
    argv: Sequence[str]
    env: dict[str, str]
    stderr: IO[str]


def worker_command(data_dir: Path, stderr: IO[str]) -> WorkerCommand:
    argv = [sys.executable, "-m", "threadhaven_evals.recovery.worker"]
    argv += ["--script", str(SCRIPT), "--delay", str(DELAY_S)]
    return WorkerCommand(argv, worker_env(data_dir), stderr)


async def start_worker(worker: WorkerCommand) -> asyncio.subprocess.Process:
    """Start a worker and wait for its "ready" line (its first sweep is done)."""
    process = await asyncio.create_subprocess_exec(
        *worker.argv, env=worker.env, stdout=asyncio.subprocess.PIPE, stderr=worker.stderr
    )
    assert process.stdout is not None  # noqa: S101 (stdout=PIPE)
    try:
        async with asyncio.timeout(READY_TIMEOUT_S):
            line = await process.stdout.readline()
    except BaseException as error:  # never leave a worker behind, even when cancelled
        await stop(process)
        if isinstance(error, TimeoutError):
            raise RecoveryFailed(f"the worker was not ready within {READY_TIMEOUT_S} s") from None
        raise
    if line.decode().strip() != READY:
        await stop(process)
        raise RecoveryFailed(f"the worker exited before it was ready (code {process.returncode})")
    return process


async def stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.send_signal(signal.SIGKILL)
    await process.wait()


async def exits_within(process: asyncio.subprocess.Process, timeout_s: float) -> bool:
    try:
        async with asyncio.timeout(max(timeout_s, 0)):
            await process.wait()
    except TimeoutError:
        return False
    return True


def check_exit(process: asyncio.subprocess.Process) -> None:
    if process.returncode != 0:
        raise RecoveryFailed(f"the worker failed with code {process.returncode}")


async def drive(
    worker: WorkerCommand,
    offsets: Sequence[float],
    *,
    resume_after_s: float = LEASE_SECONDS - HEARTBEAT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Kill the worker once per offset and restart it, then let the last one finish; returns
    the number of kills. A kill lands `offset` seconds after runs can progress: after ready,
    and no sooner than `resume_after_s` (the earliest a killed worker's lease can expire) after
    the previous kill. A worker that finishes every run before its kill ends the kills early."""
    killed_at: float | None = None
    kills = 0
    for offset in offsets:
        process = await start_worker(worker)
        start = clock() if killed_at is None else max(clock(), killed_at + resume_after_s)
        try:
            exited = await exits_within(process, start + offset - clock())
        finally:
            await stop(process)  # SIGKILL unless it has exited
        if not exited and process.returncode == -signal.SIGKILL:
            killed_at, kills = clock(), kills + 1
            continue
        check_exit(process)  # it ended on its own: a crash never counts as a kill
        return kills
    process = await start_worker(worker)
    try:
        await process.wait()
    finally:
        await stop(process)
    check_exit(process)
    return kills


async def run_with_evidence(
    *, runs: int, kills: int, seed: int, data_dir: Path
) -> tuple[RecoveryReport, Evidence]:
    await asyncio.to_thread(upgrade, data_dir)
    run_ids = await create_runs(data_dir, runs)
    with (data_dir / WORKER_LOG).open("a", encoding="utf-8") as stderr:
        try:
            async with asyncio.timeout(OVERALL_TIMEOUT_S):
                done = await drive(worker_command(data_dir, stderr), kill_offsets(seed, kills))
        except TimeoutError:
            raise RecoveryFailed(f"the runs did not finish within {OVERALL_TIMEOUT_S} s") from None
    return await collect(data_dir, run_ids, done)


async def run_recovery(
    *, runs: int = 10, kills: int = 5, seed: int = 0, data_dir: Path | None = None
) -> RecoveryReport:
    if data_dir is not None:
        return (await run_with_evidence(runs=runs, kills=kills, seed=seed, data_dir=data_dir))[0]
    with tempfile.TemporaryDirectory(prefix="threadhaven-recovery-") as temporary:
        data = Path(temporary) / ".data"
        return (await run_with_evidence(runs=runs, kills=kills, seed=seed, data_dir=data))[0]
