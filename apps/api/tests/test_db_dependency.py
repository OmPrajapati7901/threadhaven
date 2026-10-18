"""The lifespan builds the sessionmaker and get_db yields a plain session and closes it."""

from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_api.db import get_db
from threadhaven_api.main import create_app


async def test_get_db_yields_a_session_without_a_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("THREADHAVEN_DATA_DIR", str(tmp_path))
    app: FastAPI = create_app()
    seen: dict[str, object] = {}

    @app.get("/probe")
    async def probe(db: AsyncSession = Depends(get_db)) -> dict[str, bool]:  # noqa: B008
        seen["session"] = db
        await db.execute(text("SELECT 1"))
        return {"scoped": "workspace_id" in db.info}

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/probe")
        session = seen["session"]
        assert isinstance(session, AsyncSession)
        assert not session.in_transaction()
    assert response.json() == {"scoped": False}
