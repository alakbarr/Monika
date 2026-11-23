# ==============================================================================
# File: application/services/session_history_service.py
# ==============================================================================

"""Application facade for conversation session history (single-SQL ROW_NUMBER, zero N+1)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from monika.application.bootstrap import resolve_port
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort


class SessionHistoryService:
    """Unified session browser and transcript service across Dashboard, CLI, TUI, and Telegram."""

    @staticmethod
    def _classify_source(uid: str) -> str:
        if uid.startswith("dash"):
            return "dashboard"
        if uid.startswith("cli"):
            return "cli"
        return "telegram"

    @classmethod
    async def list_sessions(
        cls,
        *,
        source: Optional[str] = None,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Return recent conversation sessions with latest message in ONE SQL query."""
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        rows = await store.list_conversation_sessions(
            source=source,
            limit=limit,
            tx_opener=session_factory,
        )
        out: List[Dict[str, Any]] = []
        for row in rows:
            uid = str(row.get("uid") or "")
            preview = str(row.get("latest_message") or "")
            out.append(
                {
                    "session_id": uid,
                    "source": cls._classify_source(uid),
                    "message_count": int(str(row.get("message_count") or 0)),
                    "last_active": row.get("last_active"),
                    "first_active": row.get("first_active"),
                    "last_message": preview[:120],
                    "last_role": row.get("latest_role") or "assistant",
                }
            )
        return out

    @staticmethod
    async def get_session_messages(
        *,
        session_id: str,
        limit: int = 100,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        return [
            dict(item)
            for item in await store.list_session_messages(
                session_id=session_id,
                limit=limit,
                tx_opener=session_factory,
            )
        ]

    @staticmethod
    async def list_tui_active_sessions(
        *,
        limit: int = 5,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        return [
            dict(item)
            for item in await store.list_tui_active_sessions(
                limit=limit,
                tx_opener=session_getter,
            )
        ]
