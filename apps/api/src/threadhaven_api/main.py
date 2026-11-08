"""Application factory and the ASGI entry point used by uvicorn."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from importlib.metadata import version

import structlog
from fastapi import APIRouter, FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from sqlalchemy.ext.asyncio import async_sessionmaker

from threadhaven_api.auth.routes import router as auth_router
from threadhaven_api.conversations.routes import router as conversations_router
from threadhaven_api.openapi import custom_openapi
from threadhaven_api.origin import OriginGuardMiddleware
from threadhaven_api.runs.routes import router as runs_router
from threadhaven_api.runs.stream import router as stream_router
from threadhaven_api.tracing import build_tracing
from threadhaven_api.wiring import build_chat_model
from threadhaven_contracts import HealthResponse
from threadhaven_core.loop.checkpoints import open_checkpointer
from threadhaven_core.observability import configure_logging, configure_tracing
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_core.runs.supervisor import RunSupervisor
from threadhaven_core.runtime import assemble
from threadhaven_core.settings import ENV_FILE, Settings
from threadhaven_core.tools.registry import ToolRegistry
from threadhaven_db.engine import create_engine, database_url
from threadhaven_providers.errors import classify_error
from threadhaven_tools.kb_search import KeywordIndex, make_kb_search
from threadhaven_tools.workspace import READ_FILE

MAX_CONCURRENT_HASHES = 2  # argon2id uses ~64 MiB each; bound concurrent hashing

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/api/v1")


@router.get("/health", response_model=HealthResponse, operation_id="getHealth")
async def get_health() -> HealthResponse:
    """Report that the API is up and which version is running."""
    structlog.get_logger().info("health", path="/api/v1/health", status_code=200)
    return HealthResponse(status="ok", version=version("threadhaven-api"))


def build_supervisor(app: FastAPI) -> RunSupervisor | None:
    """A supervisor around an executor placed on app.state before start-up (tests), or None."""
    if app.state.executor is None:
        return None
    factory, bus = app.state.sessionmaker, app.state.event_bus
    return RunSupervisor(
        lambda workspace_id: RunStore(factory, workspace_id, bus),
        app.state.executor,
        factory=factory,
        owner_id=f"api-{uuid.uuid4()}",
        lease_seconds=app.state.settings.lease_seconds,
        heartbeat_seconds=app.state.settings.heartbeat_seconds,
    )


def index_kb(settings: Settings, index: KeywordIndex) -> int:
    """Index settings.kb_dir (created when missing); blocking, so it runs in a worker thread."""
    settings.kb_dir.mkdir(parents=True, exist_ok=True)
    return index.index_folder(settings.kb_dir)


async def build_registry(settings: Settings, index: KeywordIndex) -> ToolRegistry:
    """The P0 tools: kb.search over settings.kb_dir (indexed once, at start-up) and read_file."""
    count = await asyncio.to_thread(index_kb, settings, index)
    log.info("kb.indexed", files=count)
    registry = ToolRegistry()
    registry.register(make_kb_search(index))
    registry.register(READ_FILE)
    return registry


async def start_runtime(
    app: FastAPI, settings: Settings, index: KeywordIndex, cleanup: AsyncExitStack
) -> RunSupervisor | None:
    """Wire the agent loop with assemble(); without a configured model, executor stays None,
    no checkpointer file is created and startRun answers 503. An executor already on app.state
    (tests) keeps its own supervisor."""
    if app.state.executor is not None:
        return build_supervisor(app)
    try:
        chat_model = build_chat_model(settings)
    except ValueError as error:
        log.warning("model.not_configured", reason=str(error))
        return None
    tracing = build_tracing(settings)
    cleanup.push_async_callback(asyncio.to_thread, tracing.flush)
    # Opened only for a configured model, before the supervisor starts, so the exit stack
    # closes it after the supervisor's shutdown.
    checkpointer = await cleanup.enter_async_context(open_checkpointer(settings.graph_db()))
    runtime = assemble(
        settings,
        session_factory=app.state.sessionmaker,
        bus=app.state.event_bus,
        chat_model=chat_model,
        classify_error=classify_error,
        registry=await build_registry(settings, index),
        owner_id=f"api-{uuid.uuid4()}",
        checkpointer=checkpointer,
        callbacks=tracing.callbacks,
    )
    app.state.executor = runtime.loop
    return runtime.supervisor


def reset_runtime(app: FastAPI) -> None:
    app.state.supervisor = None
    app.state.executor = None


def create_app() -> FastAPI:
    """Build the API with every route registered."""
    settings = Settings(_env_file=ENV_FILE)  # pyright: ignore[reportCallIssue]
    provider = configure_tracing(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Clean-up callbacks run in reverse order, and every one runs even when another fails.
        async with AsyncExitStack() as cleanup:
            cleanup.callback(configure_logging(settings))
            if provider is not None:
                cleanup.push_async_callback(asyncio.to_thread, provider.shutdown)
            engine = create_engine(database_url(settings.data_dir))
            cleanup.push_async_callback(engine.dispose)
            app.state.settings = settings
            app.state.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
            index = KeywordIndex()
            cleanup.callback(index.close)
            cleanup.callback(reset_runtime, app)
            app.state.supervisor = await start_runtime(app, settings, index, cleanup)
            if app.state.supervisor is not None:
                cleanup.push_async_callback(app.state.supervisor.shutdown)
                await app.state.supervisor.recover()  # resume runs a crash left unfinished
            yield

    app = FastAPI(title="Threadhaven", lifespan=lifespan)
    app.openapi = lambda: custom_openapi(app)  # type: ignore[method-assign]
    app.state.clock = lambda: datetime.now(UTC)
    app.state.event_bus = EventBus()
    app.state.executor = None  # the lifespan wires the agent loop when a model is configured
    app.state.hash_limit = asyncio.Semaphore(MAX_CONCURRENT_HASHES)
    app.add_middleware(OriginGuardMiddleware, allowed_hosts=settings.allowed_hosts)
    if provider is not None:
        FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)

    app.include_router(router)
    app.include_router(auth_router)
    app.include_router(conversations_router)
    app.include_router(runs_router)
    app.include_router(stream_router)

    return app


app = create_app()
