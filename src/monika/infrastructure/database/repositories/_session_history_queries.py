# ==============================================================================
# File: infrastructure/database/repositories/_session_history_queries.py
# ==============================================================================

"""Canonical AgentSession + legacy TelegramConversation query helpers."""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import delete, func, select

from monika.infrastructure.database.domain_models.base import _utcnow
from monika.infrastructure.database.models import (
    AgentSession,
    AgentSessionMessage,
    TelegramConversation,
)


def normalize_session_source(source: Optional[str]) -> Optional[str]:
    if source is None:
        return None
    val = source.strip().lower()
    if not val or val == "all":
        return None
    if val in ("web", "interactive", "dashboard"):
        return "dashboard"
    return val


def classify_session_source(uid: str, platform: Optional[str] = None) -> str:
    plat = (platform or "").strip().lower()
    if plat in ("dashboard", "web", "interactive"):
        return "dashboard"
    if plat == "cli":
        return "cli"
    if plat == "telegram":
        return "telegram"
    if uid.startswith("dash"):
        return "dashboard"
    if uid.startswith("cli"):
        return "cli"
    return "telegram"


async def list_conversation_sessions_in_tx(
    session: Any,
    *,
    source: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
) -> list[dict[str, object]]:
    norm_source = normalize_session_source(source)
    search_q = search.strip().lower() if isinstance(search, str) and search.strip() else None
    merged: dict[str, dict[str, object]] = {}

    msg_ranked = (
        select(
            AgentSessionMessage.session_id.label("sid"),
            AgentSessionMessage.content.label("latest_message"),
            AgentSessionMessage.role.label("latest_role"),
            func.row_number()
            .over(
                partition_by=AgentSessionMessage.session_id,
                order_by=[AgentSessionMessage.created_at.desc(), AgentSessionMessage.id.desc()],
            )
            .label("rn"),
            func.count(AgentSessionMessage.id).over(partition_by=AgentSessionMessage.session_id).label("message_count"),
            func.max(AgentSessionMessage.created_at)
            .over(partition_by=AgentSessionMessage.session_id)
            .label("last_active"),
            func.min(AgentSessionMessage.created_at)
            .over(partition_by=AgentSessionMessage.session_id)
            .label("first_active"),
        )
        .where(AgentSessionMessage.active == 1)
        .subquery()
    )
    canon_stmt = select(
        AgentSession.id.label("uid"),
        AgentSession.platform.label("platform"),
        AgentSession.title.label("title"),
        AgentSession.created_at.label("sess_created"),
        AgentSession.updated_at.label("sess_updated"),
        msg_ranked.c.latest_message,
        msg_ranked.c.latest_role,
        msg_ranked.c.message_count,
        msg_ranked.c.last_active,
        msg_ranked.c.first_active,
    ).outerjoin(
        msg_ranked,
        (AgentSession.id == msg_ranked.c.sid) & (msg_ranked.c.rn == 1),
    )
    for row in (await session.execute(canon_stmt)).all():
        uid = str(row.uid)
        last_dt = row.last_active or row.sess_updated or row.sess_created
        first_dt = row.first_active or row.sess_created
        merged[uid] = {
            "uid": uid,
            "source": classify_session_source(uid, row.platform),
            "title": row.title,
            "message_count": int(row.message_count or 0),
            "last_active": last_dt.isoformat() if last_dt else None,
            "first_active": first_dt.isoformat() if first_dt else None,
            "latest_message": str(row.latest_message or ""),
            "latest_role": row.latest_role or "assistant",
        }

    legacy_ranked = select(
        TelegramConversation.telegram_user_id.label("uid"),
        TelegramConversation.message.label("latest_message"),
        TelegramConversation.role.label("latest_role"),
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
    ).subquery()
    legacy_stmt = select(
        legacy_ranked.c.uid,
        legacy_ranked.c.latest_message,
        legacy_ranked.c.latest_role,
        legacy_ranked.c.message_count,
        legacy_ranked.c.last_active,
        legacy_ranked.c.first_active,
    ).where(legacy_ranked.c.rn == 1)
    for row in (await session.execute(legacy_stmt)).all():
        uid = str(row.uid)
        existing = merged.get(uid)
        if existing is None:
            merged[uid] = {
                "uid": uid,
                "source": classify_session_source(uid),
                "title": None,
                "message_count": int(row.message_count or 0),
                "last_active": row.last_active.isoformat() if row.last_active else None,
                "first_active": row.first_active.isoformat() if row.first_active else None,
                "latest_message": str(row.latest_message or ""),
                "latest_role": row.latest_role or "assistant",
            }
        elif int(str(existing.get("message_count") or 0)) == 0:
            existing["message_count"] = int(row.message_count or 0)
            existing["latest_message"] = str(row.latest_message or "")
            existing["latest_role"] = row.latest_role or "assistant"
            existing["last_active"] = row.last_active.isoformat() if row.last_active else existing.get("last_active")
            existing["first_active"] = (
                row.first_active.isoformat() if row.first_active else existing.get("first_active")
            )

    filtered: list[dict[str, object]] = []
    for item in merged.values():
        if norm_source is not None and item.get("source") != norm_source:
            continue
        if search_q is not None:
            haystack = " ".join(
                [
                    str(item.get("uid") or ""),
                    str(item.get("title") or ""),
                    str(item.get("latest_message") or ""),
                ]
            ).lower()
            if search_q not in haystack:
                continue
        filtered.append(item)

    filtered.sort(key=lambda r: str(r.get("last_active") or ""), reverse=True)
    return filtered[:limit]


async def list_session_messages_in_tx(
    session: Any,
    *,
    session_id: str,
    limit: int = 100,
) -> list[dict[str, object]]:
    canon_stmt = (
        select(AgentSessionMessage)
        .where(
            AgentSessionMessage.session_id == session_id,
            AgentSessionMessage.active == 1,
        )
        .order_by(AgentSessionMessage.created_at.asc(), AgentSessionMessage.id.asc())
        .limit(limit)
    )
    canon_msgs = (await session.execute(canon_stmt)).scalars().all()
    if canon_msgs:
        return [
            {
                "id": m.id,
                "session_id": m.session_id,
                "role": m.role,
                "message": m.content,
                "timestamp": m.created_at.isoformat() if m.created_at else None,
            }
            for m in canon_msgs
        ]

    stmt = (
        select(TelegramConversation)
        .where(TelegramConversation.telegram_user_id == session_id)
        .order_by(TelegramConversation.timestamp.asc(), TelegramConversation.id.asc())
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


async def rename_conversation_session_in_tx(
    session: Any,
    *,
    session_id: str,
    title: str,
) -> bool:
    clean_title = title.strip()[:120]
    now = _utcnow()
    existing = (await session.execute(select(AgentSession).where(AgentSession.id == session_id))).scalar_one_or_none()
    if existing is not None:
        existing.title = clean_title
        existing.updated_at = now
        await session.commit()
        return True

    legacy_exists = (
        await session.execute(
            select(TelegramConversation.id).where(TelegramConversation.telegram_user_id == session_id).limit(1)
        )
    ).scalar_one_or_none()
    if legacy_exists is None:
        return False

    session.add(
        AgentSession(
            id=session_id,
            user_id=session_id,
            platform=classify_session_source(session_id),
            title=clean_title,
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()
    return True


async def delete_conversation_session_in_tx(
    session: Any,
    *,
    session_id: str,
) -> dict[str, object]:
    res_asm = await session.execute(delete(AgentSessionMessage).where(AgentSessionMessage.session_id == session_id))
    res_as = await session.execute(delete(AgentSession).where(AgentSession.id == session_id))
    res_tc = await session.execute(
        delete(TelegramConversation).where(TelegramConversation.telegram_user_id == session_id)
    )
    await session.commit()
    asm_count = int(getattr(res_asm, "rowcount", 0) or 0)
    as_count = int(getattr(res_as, "rowcount", 0) or 0)
    tc_count = int(getattr(res_tc, "rowcount", 0) or 0)
    return {
        "existed": (asm_count + as_count + tc_count) > 0,
        "deleted_messages": asm_count + tc_count,
    }


__all__ = [
    "classify_session_source",
    "delete_conversation_session_in_tx",
    "list_conversation_sessions_in_tx",
    "list_session_messages_in_tx",
    "normalize_session_source",
    "rename_conversation_session_in_tx",
]
