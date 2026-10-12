"""Application factory and the ASGI entry point used by uvicorn."""

from fastapi import FastAPI


def create_app() -> FastAPI:
    """Build the API with every route registered."""
    app = FastAPI(title="Threadhaven")

    # P0-03 replaces this with a router and the HealthResponse contract.
    @app.get("/api/v1/health")
    async def get_health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
