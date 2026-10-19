"""Application factory and the ASGI entry point used by uvicorn."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib.metadata import version

import structlog
from fastapi import APIRouter, FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from sqlalchemy.ext.asyncio import async_sessionmaker

from threadhaven_api.auth.routes import router as auth_router
from threadhaven_api.openapi import custom_openapi
from threadhaven_api.origin import OriginGuardMiddleware
from threadhaven_api.runs.stream import router as stream_router
from threadhaven_contracts import HealthResponse
from threadhaven_core.observability import configure_logging, configure_tracing
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.settings import Settings
from threadhaven_db.engine import create_engine, database_url

MAX_CONCURRENT_HASHES = 2  # argon2id uses ~64 MiB each; bound concurrent hashing

router = APIRouter(prefix="/api/v1")


@router.get("/health", response_model=HealthResponse, operation_id="getHealth")
async def get_health() -> HealthResponse:
    """Report that the API is up and which version is running."""
    structlog.get_logger().info("health", path="/api/v1/health", status_code=200)
    return HealthResponse(status="ok", version=version("threadhaven-api"))


def create_app() -> FastAPI:
    """Build the API with every route registered."""
    settings = Settings()
    provider = configure_tracing(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        close_logging = configure_logging(settings)
        engine = create_engine(database_url(settings.data_dir))
        app.state.settings = settings
        app.state.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            yield
        finally:
            try:
                await engine.dispose()
                if provider is not None:
                    await asyncio.to_thread(provider.shutdown)
            finally:
                close_logging()

    app = FastAPI(title="Threadhaven", lifespan=lifespan)
    app.openapi = lambda: custom_openapi(app)  # type: ignore[method-assign]
    app.state.clock = lambda: datetime.now(UTC)
    app.state.event_bus = EventBus()
    app.state.hash_limit = asyncio.Semaphore(MAX_CONCURRENT_HASHES)
    app.add_middleware(OriginGuardMiddleware, allowed_hosts=settings.allowed_hosts)
    if provider is not None:
        FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)

    app.include_router(router)
    app.include_router(auth_router)
    app.include_router(stream_router)

    return app


app = create_app()
