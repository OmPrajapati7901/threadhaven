"""Message data access. Every query is workspace-scoped by the session guard."""

import uuid
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_db.models import Message
from threadhaven_db.scoping import WORKSPACE_KEY, UnscopedQueryError

CONTENT_VERSION: Final = 1


def message_text(message: Message) -> str:
    """The text of a stored message; ValueError for a content version this code cannot read."""
    version = message.content.get("v")
    if version != CONTENT_VERSION:
        raise ValueError(f"message content v{version!r} is not v{CONTENT_VERSION}")
    return str(message.content["text"])


class MessageRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(
        self,
        conversation_id: uuid.UUID,
        role: str,
        text: str,
        *,
        taint: str = "trusted",
        run_id: uuid.UUID | None = None,
    ) -> Message:
        """Add a message with seq = max(seq) + 1; the caller started the write with begin_write."""
        workspace_id: uuid.UUID | None = self._session.info.get(WORKSPACE_KEY)
        if workspace_id is None:
            raise UnscopedQueryError("cannot append a message without a workspace")
        highest = await self._session.scalar(
            select(func.max(Message.seq)).where(Message.conversation_id == conversation_id)
        )
        message = Message(
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            run_id=run_id,
            seq=(highest or 0) + 1,
            role=role,
            content={"v": CONTENT_VERSION, "text": text},
            taint=taint,
        )
        self._session.add(message)
        await self._session.flush()
        return message

    async def list(self, conversation_id: uuid.UUID) -> list[Message]:
        statement = (
            select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq)
        )
        return list((await self._session.execute(statement)).scalars())
