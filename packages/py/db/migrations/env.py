"""Alembic environment: runs migrations through the Threadhaven async engine.

Importing models registers every table on models.Base.metadata for autogenerate.
"""

import asyncio
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy.engine import Connection

from threadhaven_db import models
from threadhaven_db.engine import create_engine, database_url

DEFAULT_DATA_DIR = Path(".data")
config = context.config


def resolve_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    return database_url(DEFAULT_DATA_DIR)


def run_sync(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=models.Base.metadata,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async() -> None:
    engine = create_engine(resolve_url())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_sync)
    finally:
        await engine.dispose()


def run_offline() -> None:
    context.configure(
        url=resolve_url(),
        target_metadata=models.Base.metadata,
        render_as_batch=True,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


# Configure logging only from the command line, so programmatic upgrades keep the caller's logging.
if config.cmd_opts is not None and config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_async())
