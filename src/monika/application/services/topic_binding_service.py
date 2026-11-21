# ==============================================================================
# File: application/services/topic_binding_service.py
# ==============================================================================

"""Application service mapping Telegram forum topics to isolated ChatAgent sessions."""

from __future__ import annotations

import logging
from typing import Any, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger("TradingAgent.TopicManager")


class TopicManager:
    """Maps Telegram forum topics to isolated ChatAgent sessions."""

    def __init__(self, session_factory: Optional[Any] = None):
        if session_factory is not None:
            self._session_factory = session_factory
        else:
            from monika.infrastructure.database.db import AsyncSessionLocal

            self._session_factory = AsyncSessionLocal

    async def get_session_for_topic(self, chat_id: int, topic_id: Optional[int]) -> Optional[str]:
        """Look up existing session ID for this topic."""
        from monika.infrastructure.database.models import TelegramTopicBinding

        if topic_id is None:
            return None
        async with self._session_factory() as session:
            result = await session.execute(
                select(TelegramTopicBinding).where(
                    TelegramTopicBinding.chat_id == chat_id,
                    TelegramTopicBinding.topic_id == topic_id,
                )
            )
            binding = result.scalar_one_or_none()
            return binding.session_id if binding else None

    async def create_topic_session(self, chat_id: int, topic_id: Optional[int], topic_name: str = "") -> str:
        """Create new session for topic (or return existing), return session_id."""
        from monika.infrastructure.database.models import TelegramTopicBinding

        if topic_id is None:
            return f"tg_chat_{chat_id}"
        session_id = f"tg_topic_{chat_id}_{topic_id}"

        async with self._session_factory() as session:
            existing = (
                await session.execute(
                    select(TelegramTopicBinding).where(
                        TelegramTopicBinding.chat_id == chat_id,
                        TelegramTopicBinding.topic_id == topic_id,
                    )
                )
            ).scalar_one_or_none()
            if existing:
                if topic_name and existing.topic_name != topic_name:
                    existing.topic_name = topic_name
                    await session.commit()
                return existing.session_id

            try:
                binding = TelegramTopicBinding(
                    chat_id=chat_id,
                    topic_id=topic_id,
                    topic_name=topic_name or f"Topic-{topic_id}",
                    session_id=session_id,
                )
                session.add(binding)
                await session.commit()
                logger.info(f"[TopicManager] Created session {session_id} for chat {chat_id} topic {topic_id}")
            except IntegrityError:
                await session.rollback()
                existing = (
                    await session.execute(
                        select(TelegramTopicBinding).where(
                            TelegramTopicBinding.chat_id == chat_id,
                            TelegramTopicBinding.topic_id == topic_id,
                        )
                    )
                ).scalar_one_or_none()
                if existing:
                    return existing.session_id
        return session_id

    async def cleanup_deleted_topic(self, chat_id: int, topic_id: int) -> None:
        """Prune binding when Telegram topic is deleted."""
        from monika.infrastructure.database.models import TelegramTopicBinding

        async with self._session_factory() as session:
            await session.execute(
                delete(TelegramTopicBinding).where(
                    TelegramTopicBinding.chat_id == chat_id,
                    TelegramTopicBinding.topic_id == topic_id,
                )
            )
            await session.commit()
            logger.info(f"[TopicManager] Cleaned up topic {topic_id} for chat {chat_id}")

    async def list_topics_for_chat(self, chat_id: int) -> List[Any]:
        """List all topic bindings for a specific chat/group."""
        from monika.infrastructure.database.models import TelegramTopicBinding

        async with self._session_factory() as session:
            result = await session.execute(
                select(TelegramTopicBinding)
                .where(TelegramTopicBinding.chat_id == chat_id)
                .order_by(TelegramTopicBinding.created_at.asc())
            )
            return list(result.scalars().all())
