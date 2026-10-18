"""Conversation data access. Every query is workspace-scoped by the session guard."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_db.models import Conversation
from threadhaven_db.scoping import WORKSPACE_KEY, UnscopedQueryError


class ConversationRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, title: str) -> Conversation:
        workspace_id: uuid.UUID | None = self._session.info.get(WORKSPACE_KEY)
        if workspace_id is None:
            raise UnscopedQueryError("cannot create a conversation without a workspace")
        conversation = Conversation(workspace_id=workspace_id, title=title)
        self._session.add(conversation)
        await self._session.flush()
        return conversation

    async def list(self) -> list[Conversation]:
        statement = (
            select(Conversation)
            .where(Conversation.archived_at.is_(None))
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        )
        return list((await self._session.execute(statement)).scalars())

    async def get(self, conversation_id: uuid.UUID) -> Conversation | None:
        statement = select(Conversation).where(Conversation.id == conversation_id)
        return (await self._session.execute(statement)).scalar_one_or_none()
