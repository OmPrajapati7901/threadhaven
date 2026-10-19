"""Conversation messages as the model sees them, read and written inside RunStore's sessions."""

from typing import Final, Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_contracts.model_io import ChatMessage
from threadhaven_db.models import Message, Run
from threadhaven_db.repositories.messages import MessageRepo, message_text

type Role = Literal["system", "user", "assistant", "tool"]

# Model output that may rest on tool results is stored as untrusted (plan section 9).
ANSWER_TAINT: Final = "untrusted"


async def history_for(session: AsyncSession, run: Run) -> list[ChatMessage]:
    """The conversation's messages up to and including the run's user message.

    The API saves the user message, commits, and only then creates the run, so the run's
    history is every message created no later than the run itself."""
    messages = await MessageRepo(session).list(run.conversation_id)
    return [
        ChatMessage(role=cast(Role, message.role), content=message_text(message))
        for message in messages
        if message.created_at <= run.created_at
    ]


async def save_answer(session: AsyncSession, run: Run, text: str) -> Message:
    return await MessageRepo(session).append(
        run.conversation_id, "assistant", text, taint=ANSWER_TAINT, run_id=run.id
    )
