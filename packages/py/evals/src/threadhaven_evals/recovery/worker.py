"""The recovery worker: `python -m threadhaven_evals.recovery.worker --script PATH`.

It reads Settings from THREADHAVEN_* (the harness sets data_dir and short leases), builds its
runtime with `assemble()` exactly as the API does, with RecoveryChatModel and a registry holding
only `fake.effect`, and calls `supervisor.recover()` on start. It then sweeps until every run in
the database is terminal: each sweep calls `recover()` again (a killed worker's leases expire
`lease_seconds` after the kill, usually after this worker started) and submits queued runs, the
way the API's startRun does. It writes "ready" on stdout after the first sweep and exits 0 when
every run has finished.
"""

import argparse
import asyncio
import os
import sys
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Final

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_contracts.runs import RunState
from threadhaven_core.loop.checkpoints import open_checkpointer
from threadhaven_core.observability import configure_logging
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.states import TERMINAL
from threadhaven_core.runs.supervisor import LeaseUnavailable, RunSupervisor
from threadhaven_core.runtime import assemble
from threadhaven_core.settings import Settings
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Run
from threadhaven_db.scoping import ALLOW_UNSCOPED_OPTION
from threadhaven_evals.recovery.adapter import RecoveryChatModel
from threadhaven_evals.recovery.effect_tool import NAME, make_effect_tool
from threadhaven_providers.errors import classify_error

EFFECTS_LOG: Final = "effects.log"  # inside settings.data_dir
READY: Final = "ready"
POLL_S: Final = 0.2
UNSCOPED: Final = {ALLOW_UNSCOPED_OPTION: True}

log = structlog.get_logger(__name__)

type Factory = async_sessionmaker[AsyncSession]


async def unfinished_count(factory: Factory) -> int:
    """How many runs, in any workspace, are not terminal yet."""
    statement = select(func.count()).select_from(Run).where(Run.state.not_in(TERMINAL))
    async with factory() as session:
        return await session.scalar(statement.execution_options(**UNSCOPED)) or 0


async def submit_queued(factory: Factory, supervisor: RunSupervisor) -> int:
    """Submit every queued run; one whose lease is still live elsewhere waits for a later
    sweep. Returns how many were submitted."""
    statement = select(Run.workspace_id, Run.id).where(Run.state == RunState.QUEUED)
    async with factory() as session:
        rows = (await session.execute(statement.execution_options(**UNSCOPED))).all()
    submitted = 0
    for workspace_id, run_id in rows:
        try:
            await supervisor.submit(workspace_id, run_id)
        except LeaseUnavailable:
            continue
        submitted += 1
    return submitted


async def sweep(factory: Factory, supervisor: RunSupervisor) -> None:
    resumed = await supervisor.recover()
    submitted = await submit_queued(factory, supervisor)
    if resumed or submitted:
        log.info("recovery.sweep", resumed=len(resumed), submitted=submitted)


async def serve(
    settings: Settings,
    *,
    script: Path,
    delay_s: float,
    poll_s: float = POLL_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_ready: Callable[[], None] = lambda: None,
) -> None:
    """Run every unfinished run in settings.data_dir's database to a terminal state."""
    engine = create_engine(database_url(settings.data_dir))
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        registry = ToolRegistry()
        registry.register(make_effect_tool(settings.data_dir / EFFECTS_LOG))
        async with open_checkpointer(settings.graph_db()) as checkpointer:
            runtime = assemble(
                settings,
                session_factory=factory,
                bus=EventBus(),
                chat_model=RecoveryChatModel.from_json(script, delay_s=delay_s, sleep=sleep),
                classify_error=classify_error,
                registry=registry,
                owner_id=f"recovery-{os.getpid()}-{uuid.uuid4()}",
                checkpointer=checkpointer,
                tool_names=(NAME,),
            )
            try:
                await sweep(factory, runtime.supervisor)
                on_ready()
                while await unfinished_count(factory):
                    await sleep(poll_s)
                    await sweep(factory, runtime.supervisor)
            finally:
                await runtime.supervisor.shutdown()
    finally:
        await engine.dispose()


def announce_ready() -> None:
    sys.stdout.write(f"{READY}\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the recovery script's runs to the end.")
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--delay", type=float, default=0.0, help="seconds before each event")
    args = parser.parse_args(argv)
    settings = Settings()
    close_logging = configure_logging(settings)
    try:
        asyncio.run(
            serve(settings, script=args.script, delay_s=args.delay, on_ready=announce_ready)
        )
    finally:
        close_logging()


if __name__ == "__main__":
    main()
