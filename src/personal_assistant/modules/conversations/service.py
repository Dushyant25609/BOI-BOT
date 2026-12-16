from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ConversationMessage


class ConversationService:
    async def add_message(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        conversation_id: str,
        role: str,
        content: str,
    ) -> None:
        session.add(
            ConversationMessage(
                discord_user_id=discord_user_id,
                conversation_id=conversation_id,
                role=role,
                content=content,
            )
        )
        await session.commit()

    async def get_recent_messages(
        self,
        session: AsyncSession,
        *,
        conversation_id: str,
        limit: int = 12,
    ) -> list[dict[str, str]]:
        result = await session.scalars(
            select(ConversationMessage)
            .where(ConversationMessage.conversation_id == conversation_id)
            .order_by(ConversationMessage.created_at.desc())
            .limit(limit)
        )
        messages = list(result.all())
        messages.reverse()
        return [{"role": item.role, "content": item.content} for item in messages]


conversation_service = ConversationService()
