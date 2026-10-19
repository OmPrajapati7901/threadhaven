"""Conversations under /api/v1: list, create, read, messages and starting a run."""

import uuid
from typing import Final

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_api.auth.deps import AuthContext, current_user
from threadhaven_api.db import get_db
from threadhaven_api.runs.routes import run_summary
from threadhaven_contracts.conversations import (
    ConversationCreate,
    ConversationDetail,
    ConversationSummary,
    MessageOut,
    RunStarted,
    StartRunRequest,
)
from threadhaven_core.runs.bus import EventBus
from threadhaven_core.runs.states import TERMINAL
from threadhaven_core.runs.store import RunNotFound, RunStore
from threadhaven_core.runs.supervisor import LeaseUnavailable, RunSupervisor, SupervisorClosed
from threadhaven_db.models import Conversation, Run
from threadhaven_db.repositories.conversations import ConversationRepo
from threadhaven_db.repositories.messages import MessageRepo, message_text
from threadhaven_db.scoping import begin_write

router = APIRouter(prefix="/api/v1", tags=["conversations"])

DEFAULT_BUDGET: Final = {"max_steps": 20}  # P0-18 replaces this with the configured budget


def conversation_summary(conversation: Conversation) -> ConversationSummary:
    return ConversationSummary(
        id=conversation.id, title=conversation.title, created_at=conversation.created_at
    )


async def require_conversation(db: AsyncSession, conversation_id: uuid.UUID) -> Conversation:
    conversation = await ConversationRepo(db).get(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.get("/conversations", operation_id="listConversations")
async def list_conversations(
    _: AuthContext = Depends(current_user),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> list[ConversationSummary]:
    """List the workspace's conversations, newest first."""
    return [conversation_summary(c) for c in await ConversationRepo(db).list()]


@router.post("/conversations", status_code=201, operation_id="createConversation")
async def create_conversation(
    body: ConversationCreate,
    _: AuthContext = Depends(current_user),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> ConversationSummary:
    """Create an empty conversation."""
    await begin_write(db)
    conversation = await ConversationRepo(db).create(body.title)
    summary = conversation_summary(conversation)
    await db.commit()
    return summary


@router.get("/conversations/{conversation_id}", operation_id="getConversation")
async def get_conversation(
    conversation_id: uuid.UUID,
    _: AuthContext = Depends(current_user),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> ConversationDetail:
    """Read one conversation with its latest run."""
    conversation = await require_conversation(db, conversation_id)
    statement = (
        select(Run)
        .where(Run.conversation_id == conversation_id)
        .order_by(Run.created_at.desc(), Run.id.desc())
        .limit(1)
    )
    latest = (await db.execute(statement)).scalar_one_or_none()
    return ConversationDetail(
        **conversation_summary(conversation).model_dump(),
        latest_run=None if latest is None else run_summary(latest),
    )


@router.get("/conversations/{conversation_id}/messages", operation_id="listMessages")
async def list_messages(
    conversation_id: uuid.UUID,
    _: AuthContext = Depends(current_user),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> list[MessageOut]:
    """List a conversation's messages in order."""
    await require_conversation(db, conversation_id)
    return [
        MessageOut(
            id=m.id,
            seq=m.seq,
            role=m.role,  # type: ignore[arg-type]
            text=message_text(m),
            run_id=m.run_id,
            created_at=m.created_at,
        )
        for m in await MessageRepo(db).list(conversation_id)
    ]


async def save_user_message(db: AsyncSession, conversation_id: uuid.UUID, text: str) -> None:
    """Check the conversation has no active run, then append the message and commit."""
    await begin_write(db)
    await require_conversation(db, conversation_id)
    active = select(Run.id).where(
        Run.conversation_id == conversation_id, Run.state.not_in(TERMINAL)
    )
    if (await db.execute(active.limit(1))).first() is not None:
        raise HTTPException(status_code=409, detail="The conversation already has an active run")
    await MessageRepo(db).append(conversation_id, "user", text)
    await db.commit()


@router.post("/conversations/{conversation_id}/runs", status_code=202, operation_id="startRun")
async def start_run(
    conversation_id: uuid.UUID,
    body: StartRunRequest,
    request: Request,
    auth: AuthContext = Depends(current_user),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> RunStarted:
    """Save the user's message and start a run for it."""
    supervisor: RunSupervisor | None = request.app.state.supervisor
    if supervisor is None:
        raise HTTPException(status_code=503, detail="No model executor is configured")
    await save_user_message(db, conversation_id, body.message)
    bus: EventBus = request.app.state.event_bus
    store = RunStore(request.app.state.sessionmaker, auth.workspace_id, bus)
    run_id = await store.create_run(conversation_id, DEFAULT_BUDGET)
    try:
        await supervisor.submit(auth.workspace_id, run_id)
    except SupervisorClosed:
        raise HTTPException(status_code=503, detail="The server is shutting down") from None
    except LeaseUnavailable, RunNotFound:
        raise HTTPException(status_code=409, detail="The run could not be started") from None
    return RunStarted(run_id=run_id, events_url=f"/api/v1/runs/{run_id}/events")
