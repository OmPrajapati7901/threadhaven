"""Application factory and the ASGI entry point used by uvicorn."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from threadhaven_core.observability import configure_logging, configure_tracing
from threadhaven_core.settings import Settings


def create_app() -> FastAPI:
    """Build the API with every route registered."""
    settings = Settings()
    provider = configure_tracing(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        close_logging = configure_logging(settings)
        try:
            yield
        finally:
            try:
                if provider is not None:
                    await asyncio.to_thread(provider.shutdown)
            finally:
                close_logging()

    app = FastAPI(title="Threadhaven", lifespan=lifespan)
    if provider is not None:
        FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)

    # P0-03 replaces this with a router and the HealthResponse contract.
    @app.get("/api/v1/health")
    async def get_health() -> dict[str, str]:
        structlog.get_logger().info("health", path="/api/v1/health", status_code=200)
        return {"status": "ok"}

    return app


app = create_app()
