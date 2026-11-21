# ==============================================================================
# File: application/services/session_history_service.py
# ==============================================================================

"""Application facade for conversation session history (single-SQL ROW_NUMBER, zero N+1)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import desc, func, select


def _default_session_factory() -> Any:
    from monika.infrastructure.database.db import AsyncSessionLocal

    return AsyncSessionLocal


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
        from monika.infrastructure.database.models import TelegramConversation

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            ranked = select(
                TelegramConversation.telegram_user_id.label("uid"),
                TelegramConversation.message.label("latest_message"),
                TelegramConversation.role.label("latest_role"),
                TelegramConversation.timestamp.label("ts"),
                func.row_number()
                .over(
                    partition_by=TelegramConversation.telegram_user_id,
                    order_by=[TelegramConversation.timestamp.desc(), TelegramConversation.id.desc()],
                )
                .label("rn"),
                func.count(TelegramConversation.id)
                .over(partition_by=TelegramConversation.telegram_user_id)
                .label("message_count"),
                func.max(TelegramConversation.timestamp)
                .over(partition_by=TelegramConversation.telegram_user_id)
                .label("last_active"),
                func.min(TelegramConversation.timestamp)
                .over(partition_by=TelegramConversation.telegram_user_id)
                .label("first_active"),
            )

            if source == "dashboard":
                ranked = ranked.where(TelegramConversation.telegram_user_id.like("dash%"))
            elif source == "cli":
                ranked = ranked.where(TelegramConversation.telegram_user_id.like("cli%"))
            elif source == "telegram":
                ranked = ranked.where(
                    ~TelegramConversation.telegram_user_id.like("dash%"),
                    ~TelegramConversation.telegram_user_id.like("cli%"),
                )

            ranked_sub = ranked.subquery()
            stmt = (
                select(
                    ranked_sub.c.uid,
                    ranked_sub.c.latest_message,
                    ranked_sub.c.latest_role,
                    ranked_sub.c.message_count,
                    ranked_sub.c.last_active,
                    ranked_sub.c.first_active,
                )
                .where(ranked_sub.c.rn == 1)
                .order_by(desc(ranked_sub.c.last_active))
                .limit(limit)
            )
            rows = (await session.execute(stmt)).all()
            out: List[Dict[str, Any]] = []
            for row in rows:
                uid = str(row.uid)
                preview = str(row.latest_message or "")
                out.append(
                    {
                        "session_id": uid,
                        "source": cls._classify_source(uid),
                        "message_count": int(row.message_count or 0),
                        "last_active": row.last_active.isoformat() if row.last_active else None,
                        "first_active": row.first_active.isoformat() if row.first_active else None,
                        "last_message": preview[:120],
                        "last_role": row.latest_role or "assistant",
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
        from monika.infrastructure.database.models import TelegramConversation

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            stmt = (
                select(TelegramConversation)
                .where(TelegramConversation.telegram_user_id == session_id)
                .order_by(TelegramConversation.timestamp.asc())
                .limit(limit)
            )
            msgs = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "id": m.id,
                    "session_id": m.telegram_user_id,
                    "role": m.role,
                    "message": m.message,
                    "timestamp": m.timestamp.isoformat() if m.timestamp else None,
                }
                for m in msgs
            ]

    @staticmethod
    async def list_tui_active_sessions(
        *,
        limit: int = 5,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import TelegramConversation

        if session_getter is None:
            from monika.infrastructure.database.db import get_session

            getter = get_session
        else:
            getter = session_getter

        async with getter() as session:
            stmt = (
                select(
                    TelegramConversation.telegram_user_id,
                    func.count(TelegramConversation.id).label("cnt"),
                )
                .group_by(TelegramConversation.telegram_user_id)
                .order_by(desc("cnt"))
                .limit(limit)
            )
            rows = (await session.execute(stmt)).all()
            return [{"telegram_user_id": r.telegram_user_id, "cnt": int(r.cnt or 0)} for r in rows]
