"""P0-21 migration against a populated baseline; constraints and rollback to 0001."""

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.py.db.tests.locked.test_baseline import seed
from threadhaven_contracts.runs import StepState
from threadhaven_db.engine import create_engine, database_url
from threadhaven_db.models import Run, Step, UsageRecord
from threadhaven_db.scoping import scoped_session

DB_PACKAGE = Path(__file__).resolve().parents[1]


async def test_0002_upgrade_constraints_and_downgrade(tmp_path: Path) -> None:
    config = Config(str(DB_PACKAGE / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url(tmp_path))
    await asyncio.to_thread(command.upgrade, config, "0001")
    engine = create_engine(database_url(tmp_path))
    try:
        workspace_id, _, run_id = await seed(engine)
        await engine.dispose()
        await asyncio.to_thread(command.upgrade, config, "0002")
        async with engine.connect() as connection:
            indexes = await connection.run_sync(lambda c: inspect(c).get_indexes("usage_records"))
            checks = await connection.run_sync(
                lambda c: inspect(c).get_check_constraints("usage_records")
            )
        assert [i["column_names"] for i in indexes] == [["workspace_id"]]
        assert len(checks) == 1
        await verify_rows(async_sessionmaker(engine, expire_on_commit=False), workspace_id, run_id)
        await asyncio.to_thread(command.downgrade, config, "0001")
        async with engine.connect() as connection:
            assert "usage_records" not in await connection.run_sync(
                lambda c: inspect(c).get_table_names()
            )
    finally:
        await engine.dispose()


async def verify_rows(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID, run_id: uuid.UUID
) -> None:
    async with scoped_session(factory, workspace_id, write=True) as session:
        ids = {"workspace_id": workspace_id, "run_id": run_id}
        step = Step(**ids, idx=1, kind="model", state=StepState.RUNNING, checkpoint={})
        session.add(step)
        await session.flush()
        fields: dict[str, Any] = {**ids, "model_name": "m"}
        fields.update(input_tokens=1, output_tokens=2, cached_tokens=0, latency_ms=3)
        row = UsageRecord(**fields, step_id=step.id, connection_label="local")
        session.add(row)
        await session.flush()
        assert row.cost_usd == 0
    with pytest.raises(IntegrityError, match="CHECK"):
        async with scoped_session(factory, workspace_id, write=True) as session:
            session.add(UsageRecord(**fields, connection_label="bad"))
    async with scoped_session(factory, workspace_id, write=True) as session:
        await session.execute(delete(Step).where(Step.id == step.id))
    async with scoped_session(factory, workspace_id, write=True) as session:
        saved = (await session.scalars(select(UsageRecord))).one()
        assert saved.step_id is None
        assert saved.cost_usd.as_tuple().exponent == -6
        await session.execute(delete(Run).where(Run.id == run_id))
    async with scoped_session(factory, workspace_id) as session:
        assert list(await session.scalars(select(UsageRecord))) == []
