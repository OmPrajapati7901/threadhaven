"""Conversation messages as the model sees them, read and written inside RunStore's sessions."""

from typing import Final

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_db.models import Message, Run
from threadhaven_db.repositories.messages import MessageRepo, message_text

# Model output that may rest on tool results is stored as untrusted (plan section 9).
ANSWER_TAINT: Final = "untrusted"


async def history_for(session: AsyncSession, run: Run) -> list[AnyMessage]:
    """The conversation's messages up to and including the run's user message.

    The API saves the user message, commits, and only then creates the run, so the run's
    history is every message created no later than the run itself."""
    messages = await MessageRepo(session).list(run.conversation_id)
    return [as_message(m) for m in messages if m.created_at <= run.created_at]


def as_message(message: Message) -> AnyMessage:
    """A stored conversation message as a LangChain message. Conversations hold the user's
    questions and the saved answers (P0-24); any other role is a bug, not a history."""
    text = message_text(message)
    match message.role:
        case "user":
            return HumanMessage(content=text)
        case "assistant":
            return AIMessage(content=text)
        case "system":
            return SystemMessage(content=text)
        case role:
            raise ValueError(f"message {message.id} has role {role!r}, not a history role")


async def save_answer(session: AsyncSession, run: Run, text: str) -> Message:
    return await MessageRepo(session).append(
        run.conversation_id, "assistant", text, taint=ANSWER_TAINT, run_id=run.id
    )
