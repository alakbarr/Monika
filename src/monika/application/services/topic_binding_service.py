# ==============================================================================
# File: application/services/topic_binding_service.py
# ==============================================================================

"""Application service mapping Telegram forum topics to isolated ChatAgent sessions."""

from __future__ import annotations

import logging
from typing import Any, List, Optional

from monika.application.bootstrap import resolve_port
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort

logger = logging.getLogger("TradingAgent.TopicManager")


class TopicManager:
    """Maps Telegram forum topics to isolated ChatAgent sessions."""

    def __init__(self, session_factory: Optional[Any] = None):
        self._session_factory = session_factory

    async def get_session_for_topic(self, chat_id: int, topic_id: Optional[int]) -> Optional[str]:
        """Look up existing session ID for this topic."""
        if topic_id is None:
            return None
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        return await store.get_topic_binding_session_id(
            chat_id,
            topic_id,
            tx_opener=self._session_factory,
        )

    async def create_topic_session(self, chat_id: int, topic_id: Optional[int], topic_name: str = "") -> str:
        """Create new session for topic (or return existing), return session_id."""
        if topic_id is None:
            return f"tg_chat_{chat_id}"
        session_id = f"tg_topic_{chat_id}_{topic_id}"
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        return await store.create_or_update_topic_binding(
            chat_id,
            topic_id,
            topic_name,
            session_id,
            tx_opener=self._session_factory,
        )

    async def cleanup_deleted_topic(self, chat_id: int, topic_id: int) -> None:
        """Prune binding when Telegram topic is deleted."""
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        await store.delete_topic_binding(
            chat_id,
            topic_id,
            tx_opener=self._session_factory,
        )

    async def list_topics_for_chat(self, chat_id: int) -> List[Any]:
        """List all topic bindings for a specific chat/group."""
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        return list(await store.list_topic_bindings(chat_id, tx_opener=self._session_factory))
