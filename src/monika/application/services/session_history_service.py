# ==============================================================================
# File: application/services/session_history_service.py
# ==============================================================================

"""Application facade for unified canonical AgentSession + legacy conversation history."""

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

    @staticmethod
    def _normalize_source_filter(source: Optional[str], channel: Optional[str] = None) -> Optional[str]:
        raw = source if source is not None and source.strip() else channel
        if not raw or not raw.strip():
            return None
        val = raw.strip().lower()
        if val == "all":
            return None
        if val in ("web", "interactive", "dashboard"):
            return "dashboard"
        return val

    @classmethod
    async def list_sessions(
        cls,
        *,
        source: Optional[str] = None,
        channel: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Return recent canonical & legacy conversation sessions with preview, title, and channel."""
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        eff_source = cls._normalize_source_filter(source, channel)
        rows = await store.list_conversation_sessions(
            source=eff_source,
            search=search,
            limit=limit,
            tx_opener=session_factory,
        )
        out: List[Dict[str, Any]] = []
        for row in rows:
            uid = str(row.get("uid") or "")
            preview = str(row.get("latest_message") or "")
            resolved_source = str(row.get("source") or cls._classify_source(uid))
            out.append(
                {
                    "session_id": uid,
                    "source": resolved_source,
                    "channel": "web" if resolved_source == "dashboard" else resolved_source,
                    "title": row.get("title"),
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
    async def rename_session(
        *,
        session_id: str,
        title: str,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> bool:
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        return bool(
            await store.rename_conversation_session(
                session_id=session_id,
                title=title,
                tx_opener=session_factory,
            )
        )

    @staticmethod
    async def delete_session(
        *,
        session_id: str,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        return dict(
            await store.delete_conversation_session(
                session_id=session_id,
                tx_opener=session_factory,
            )
        )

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
