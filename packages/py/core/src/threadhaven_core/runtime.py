"""The one place that wires bus -> store factory -> agent loop -> supervisor (composition root
for core). The API lifespan and the recovery worker (P0-22) call it with their own adapter,
registry and tools."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from threadhaven_core.interfaces.model import ModelAdapter
from threadhaven_core.loop.agent import AgentLoop, LoopConfig
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.store import RunStore
from threadhaven_core.runs.supervisor import RunSupervisor
from threadhaven_core.settings import Settings
from threadhaven_core.tools.registry import ToolRegistry


@dataclass(frozen=True)
class Runtime:
    bus: EventBus
    store_for: Callable[[uuid.UUID], RunStore]
    loop: AgentLoop
    supervisor: RunSupervisor


def assemble(
    settings: Settings,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    bus: EventBus,
    adapter: ModelAdapter,
    registry: ToolRegistry,
    owner_id: str,
    tool_names: tuple[str, ...] | None = None,
) -> Runtime:
    """tool_names None keeps LoopConfig's default; the recovery worker passes its own."""

    def store_for(workspace_id: uuid.UUID) -> RunStore:
        return RunStore(session_factory, workspace_id, bus)

    config = LoopConfig(model=settings.model_name, connection_label=settings.model_data_boundary)
    if tool_names is not None:
        config = LoopConfig(
            model=settings.model_name,
            tool_names=tool_names,
            connection_label=settings.model_data_boundary,
        )
    loop = AgentLoop(
        adapter=adapter,
        registry=registry,
        store_for=store_for,
        config=config,
        workspace_dir=settings.kb_dir,
    )
    supervisor = RunSupervisor(
        store_for,
        loop,
        factory=session_factory,
        owner_id=owner_id,
        lease_seconds=settings.lease_seconds,
        heartbeat_seconds=settings.heartbeat_seconds,
    )
    return Runtime(bus=bus, store_for=store_for, loop=loop, supervisor=supervisor)
