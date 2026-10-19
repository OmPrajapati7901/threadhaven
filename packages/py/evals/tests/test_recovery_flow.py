"""Branch tests for the worker, the harness's subprocess driver and its report, without kills
of the real worker (the locked test does those)."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from threadhaven_contracts.runs import RunState
from threadhaven_core.runs.supervisor import RunSupervisor
from threadhaven_core.settings import Settings
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Run
from threadhaven_db.repositories.messages import MessageRepo
from threadhaven_db.scoping import scoped_session
from threadhaven_evals.recovery import harness, worker
from threadhaven_evals.recovery.effect_tool import EffectAudit, read_effects
from threadhaven_evals.recovery.harness import (
    SCRIPT,
    RecoveryFailed,
    RecoveryReport,
    WorkerCommand,
    collect,
    create_runs,
    drive,
    upgrade,
)

# A stand-in worker: counts its launches in argv[1], says "ready" unless told not to, then
# behaves as argv[2] says for this launch ("hang", "late", "exit:<code>", "silent", "slow").
FAKE_WORKER = """
import sys, time, pathlib
counter = pathlib.Path(sys.argv[1])
launch = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(launch + 1))
plan = sys.argv[2].split(",")[min(launch, len(sys.argv[2].split(",")) - 1)]
if plan == "slow":
    time.sleep(5)
if plan != "silent":
    print("ready", flush=True)
if plan == "hang":
    time.sleep(60)
if plan == "late":
    time.sleep(0.3)
sys.exit(int(plan.split(":")[1]) if plan.startswith("exit:") else 0)
"""


def fake_worker(tmp_path: Path, plan: str) -> WorkerCommand:
    argv = [sys.executable, "-c", FAKE_WORKER, str(tmp_path / "launches"), plan]
    return WorkerCommand(argv, {}, sys.stderr)


def launches(tmp_path: Path) -> int:
    return int((tmp_path / "launches").read_text())


@pytest.fixture
async def data_dir(tmp_path: Path) -> Path:
    data = tmp_path / ".data"
    await asyncio.to_thread(upgrade, data)
    return data


async def test_drive_kills_once_per_offset_then_lets_the_last_worker_finish(
    tmp_path: Path,
) -> None:
    kills = await drive(fake_worker(tmp_path, "hang,hang,exit:0"), [0.05, 0.05], resume_after_s=0)

    assert kills == 2
    assert launches(tmp_path) == 3


async def test_drive_stops_killing_when_a_worker_finishes_every_run_first(tmp_path: Path) -> None:
    kills = await drive(fake_worker(tmp_path, "exit:0"), [5.0, 5.0])

    assert kills == 0
    assert launches(tmp_path) == 1


@pytest.mark.parametrize(("plan", "offsets"), [("exit:3", [5.0]), ("hang,exit:3", [0.05])])
async def test_drive_fails_when_a_worker_exits_with_an_error(
    tmp_path: Path, plan: str, offsets: list[float]
) -> None:
    with pytest.raises(RecoveryFailed, match="code 3"):
        await drive(fake_worker(tmp_path, plan), offsets, resume_after_s=0)


async def test_drive_never_counts_a_worker_that_died_some_other_way_as_a_kill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            process.terminate()
        await process.wait()

    monkeypatch.setattr(harness, "stop", terminate)

    with pytest.raises(RecoveryFailed, match="code -15"):
        await drive(fake_worker(tmp_path, "hang"), [0.05])


async def test_drive_ends_without_a_kill_when_the_worker_finishes_as_it_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def wait(process: asyncio.subprocess.Process) -> None:
        await process.wait()

    monkeypatch.setattr(harness, "stop", wait)

    assert await drive(fake_worker(tmp_path, "late"), [0.05, 0.05]) == 0
    assert launches(tmp_path) == 1


async def test_drive_fails_when_a_worker_exits_before_it_is_ready(tmp_path: Path) -> None:
    with pytest.raises(RecoveryFailed, match="before it was ready"):
        await drive(fake_worker(tmp_path, "silent"), [])


async def test_drive_fails_when_a_worker_is_never_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(harness, "READY_TIMEOUT_S", 0.2)

    with pytest.raises(RecoveryFailed, match="not ready within"):
        await drive(fake_worker(tmp_path, "slow"), [])


async def test_a_report_of_untouched_runs_counts_them_and_nothing_else(data_dir: Path) -> None:
    run_ids = await create_runs(data_dir, 3)

    report, evidence = await collect(data_dir, run_ids, kills=2)

    assert report == RecoveryReport(3, 0, 2, 0, 0, 0)
    assert evidence.answers_not_one == 0
    assert evidence.effects == EffectAudit(0, 6, 0, "effects.log is missing")


async def test_a_report_counts_completed_runs_resumes_and_answers_per_run(
    data_dir: Path,
) -> None:
    first, second, third = await create_runs(data_dir, 3)
    engine = create_engine(database_url(data_dir))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    done = RunState.COMPLETED_WITH_WARNINGS
    changes = (
        (first, {"state": done, "attempt": 3}),  # two answers
        (second, {"attempt": 1}),
        (third, {"state": done, "attempt": 1}),  # no answer
    )
    async with factory() as session:
        for run_id, values in changes:
            statement = update(Run).where(Run.id == run_id).values(**values)
            await session.execute(statement.execution_options(**worker.UNSCOPED))
        query = select(Run.workspace_id, Run.conversation_id).where(Run.id == first)
        row = (await session.execute(query.execution_options(**worker.UNSCOPED))).one()
        workspace_id, conversation_id = row.workspace_id, row.conversation_id
        await session.commit()
    async with scoped_session(factory, workspace_id, write=True) as session:
        for _ in range(2):
            await MessageRepo(session).append(conversation_id, "assistant", "a", run_id=first)
    await engine.dispose()

    report, evidence = await collect(data_dir, [first, second, third], kills=1)

    assert (report.completed, report.resumed_attempts, report.duplicate_messages) == (2, 2, 1)
    assert evidence.answers_not_one == 2


def settings_for(data_dir: Path) -> Settings:
    return Settings(data_dir=data_dir, kb_dir=data_dir / "kb", model_name="recovery-script")


async def test_the_worker_runs_every_queued_run_to_its_answer(data_dir: Path) -> None:
    run_ids = await create_runs(data_dir, 2)
    ready: list[bool] = []

    await worker.serve(
        settings_for(data_dir),
        script=SCRIPT,
        delay_s=0,
        poll_s=0.01,
        on_ready=lambda: ready.append(True),
    )

    report, evidence = await collect(data_dir, run_ids, kills=0)
    assert ready == [True]
    assert (report.completed, report.duplicate_messages) == (2, 0)
    assert evidence == harness.Evidence(answers_not_one=0, effects=EffectAudit(0, 0, 0))
    assert len(read_effects(data_dir / worker.EFFECTS_LOG)) == 4


async def test_a_queued_run_leased_elsewhere_is_left_for_a_later_sweep(data_dir: Path) -> None:
    (run_id,) = await create_runs(data_dir, 1)
    engine = create_engine(database_url(data_dir))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    live = datetime.now(UTC) + timedelta(minutes=5)
    async with factory() as session:
        statement = update(Run).where(Run.id == run_id)
        statement = statement.values(lease_owner="other", lease_expires_at=live)
        await session.execute(statement.execution_options(**worker.UNSCOPED))
        await session.commit()

    class NoExecutor:
        async def execute(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("never started")

    supervisor = RunSupervisor(lambda _: None, NoExecutor(), factory=factory, owner_id="me")  # type: ignore[arg-type]
    submitted = await worker.submit_queued(factory, supervisor)
    unfinished = await worker.unfinished_count(factory)
    await engine.dispose()

    assert (submitted, unfinished) == (0, 1)


def test_the_worker_entrypoint_announces_ready_and_exits_when_runs_are_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / ".data"
    upgrade(data)
    monkeypatch.setenv("THREADHAVEN_DATA_DIR", str(data))
    monkeypatch.setenv("THREADHAVEN_MODEL_NAME", "recovery-script")

    worker.main(["--script", str(SCRIPT)])

    assert capsys.readouterr().out == "ready\n"
    assert (data / "logs" / "threadhaven.jsonl").exists()


async def test_run_recovery_uses_a_temporary_data_dir_and_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def finish_at_once(*args: object, **kwargs: object) -> int:
        return 0

    async def never_finish(*args: object, **kwargs: object) -> int:
        await asyncio.sleep(60)
        return 0

    monkeypatch.setattr(harness, "drive", finish_at_once)
    report = await harness.run_recovery(runs=2, kills=1)
    monkeypatch.setattr(harness, "drive", never_finish)
    monkeypatch.setattr(harness, "OVERALL_TIMEOUT_S", 0.05)

    assert report == RecoveryReport(2, 0, 0, 0, 0, 0)
    with pytest.raises(RecoveryFailed, match="did not finish"):
        await harness.run_recovery(runs=1, kills=1)


async def test_a_cancel_while_waiting_for_ready_kills_the_worker(tmp_path: Path) -> None:
    started: list[asyncio.subprocess.Process] = []
    real_exec = asyncio.create_subprocess_exec

    async def recording_exec(*args: object, **kwargs: object) -> asyncio.subprocess.Process:
        process = await real_exec(*args, **kwargs)  # type: ignore[arg-type]
        started.append(process)
        return process

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(asyncio, "create_subprocess_exec", recording_exec)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.2):
                await harness.start_worker(fake_worker(tmp_path, "slow"))

    assert [process.returncode for process in started] == [-9]
