# ==============================================================================
# File: infrastructure/database/repositories/_agent_chat_session_repo.py
# ==============================================================================

"""
Single-SSoT SQLAlchemy Session Transcript, Tool Digest & Portable Search Helpers.

Persists interactive transcripts, verified tool digests, and isolated memory records
directly onto canonical ORM tables (`agent_sessions`, `agent_session_messages`,
`session_tool_records`, `user_preferences`) with PostgreSQL 16 + SQLite parity.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
import re
import time
from typing import Any, Optional

from sqlalchemy import String, delete, or_, select, type_coerce

from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.agent_chat_store_port import (
    SessionMessageRecord,
    SessionSearchHit,
    SessionToolDigest,
)
from monika.infrastructure.database import models as models_mod

logger = logging.getLogger("TradingAgent.AgentChatSessionRepo")

_HIDDEN_SEARCH_PLATFORMS: frozenset[str] = frozenset({"subagent", "tool"})
_MAX_MESSAGE_CHARS = 16000
_MAX_TOOL_DIGEST_CHARS = 2000
_MAX_SEARCH_SNIPPET_CHARS = 2000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


async def ensure_agent_session_row(
    session: Any,
    *,
    session_id: str,
    user_id: str,
    platform: str = "telegram",
    title: Optional[str] = None,
) -> None:
    """Ensure parent `agent_sessions` row exists before child message/tool writes (FK safety)."""
    sess_cls = models_mod.AgentSession
    sid = str(session_id or user_id or "default")[:64]
    uid = str(user_id or "default")[:64]
    plat = str(platform or "telegram").strip().lower()[:32] or "telegram"
    existing = (await session.execute(select(sess_cls).where(sess_cls.id == sid))).scalars().first()
    if existing is None:
        session.add(
            sess_cls(
                id=sid,
                user_id=uid,
                platform=plat,
                title=redact_sensitive_text(str(title))[:255] if title else None,
            )
        )
        await session.flush()
    else:
        existing.updated_at = _utcnow()
        if title and not existing.title:
            existing.title = redact_sensitive_text(str(title))[:255]


async def append_session_message_row(
    session: Any,
    *,
    session_id: str,
    user_id: str,
    role: str,
    content: str,
    platform: str = "telegram",
    tool_name: Optional[str] = None,
    metadata_json: Optional[str] = None,
) -> int:
    """Persist one redacted message row into `agent_session_messages` with FK-ordered parent upsert."""
    sid = str(session_id or user_id or "default")[:64]
    clean_content = redact_sensitive_text(str(content or ""))[:_MAX_MESSAGE_CHARS]
    title_hint = clean_content[:120] if role == "user" else None
    await ensure_agent_session_row(session, session_id=sid, user_id=user_id, platform=platform, title=title_hint)

    msg_cls = models_mod.AgentSessionMessage
    row = msg_cls(
        session_id=sid,
        role=str(role or "user")[:16],
        content=clean_content,
        active=1,
        compacted=0,
        tool_name=str(tool_name)[:64] if tool_name else None,
        metadata_json=redact_sensitive_text(metadata_json)[:4000] if metadata_json else None,
    )
    session.add(row)
    await session.flush()
    msg_id = int(getattr(row, "id", 0) or 0)
    await session.commit()
    return msg_id


async def record_session_tool_digest_row(
    session: Any,
    *,
    session_id: str,
    turn_ordinal: int,
    tool_name: str,
    arguments_json: Optional[str],
    output_text: str,
    is_error: bool = False,
    has_side_effects: bool = False,
) -> None:
    """Persist a compact redacted tool digest into `session_tool_records`."""
    rec_cls = models_mod.SessionToolRecord
    sid = str(session_id or "default")[:64]
    row = rec_cls(
        session_id=sid,
        turn_ordinal=int(turn_ordinal),
        tool_name=str(tool_name or "tool")[:64],
        arguments_json=redact_sensitive_text(str(arguments_json))[:1000] if arguments_json else None,
        output_text=redact_sensitive_text(str(output_text or ""))[:_MAX_TOOL_DIGEST_CHARS],
        is_error=1 if is_error else 0,
        has_side_effects=1 if has_side_effects else 0,
        created_at=float(time.time()),
    )
    session.add(row)
    await session.commit()


async def list_session_message_rows(
    session: Any,
    *,
    session_id: str,
    limit: int,
    include_tool_digests: bool = True,
) -> list[SessionMessageRecord]:
    """Return newest-first active messages for `session_id` from `agent_session_messages`."""
    msg_cls = models_mod.AgentSessionMessage
    sid = str(session_id or "default")[:64]
    stmt = (
        select(msg_cls)
        .where(msg_cls.session_id == sid, msg_cls.active == 1)
        .order_by(msg_cls.id.desc())
        .limit(max(1, int(limit)))
    )
    rows = (await session.execute(stmt)).scalars().all()
    out: list[SessionMessageRecord] = []
    for row in rows:
        raw_content = getattr(row, "content", None)
        if not isinstance(raw_content, str):
            continue
        role = str(getattr(row, "role", "") or "")
        if not include_tool_digests and role == "tool":
            continue
        out.append(
            SessionMessageRecord(
                id=int(getattr(row, "id", 0) or 0),
                session_id=str(getattr(row, "session_id", sid)),
                role=role,
                content=raw_content,
                tool_name=getattr(row, "tool_name", None),
                created_at=getattr(row, "created_at", None),
            )
        )
    return out


async def list_session_tool_digest_rows(
    session: Any,
    *,
    session_id: str,
    limit: int = 8,
) -> list[SessionToolDigest]:
    """Return newest-first compact tool digests for `session_id`."""
    rec_cls = models_mod.SessionToolRecord
    sid = str(session_id or "default")[:64]
    stmt = (
        select(rec_cls)
        .where(rec_cls.session_id == sid)
        .order_by(rec_cls.created_at.desc(), rec_cls.id.desc())
        .limit(max(1, int(limit)))
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [
        SessionToolDigest(
            tool_name=str(getattr(r, "tool_name", "") or ""),
            summary_text=str(getattr(r, "output_text", "") or ""),
            is_error=bool(getattr(r, "is_error", 0)),
            created_at=float(getattr(r, "created_at", 0.0) or 0.0),
        )
        for r in rows
    ]


async def purge_session_ledger_rows(session: Any, *, session_id: str) -> int:
    """Delete session messages, tool digests, and parent session row for `session_id`."""
    sid = str(session_id or "default")[:64]
    msg_cls = models_mod.AgentSessionMessage
    rec_cls = models_mod.SessionToolRecord
    sess_cls = models_mod.AgentSession

    existing_msg = (
        (await session.execute(select(msg_cls.id).where(msg_cls.session_id == sid).limit(1))).scalars().first()
    )
    existing_sess = (await session.execute(select(sess_cls.id).where(sess_cls.id == sid).limit(1))).scalars().first()
    if not isinstance(existing_msg, int) and not isinstance(existing_sess, str):
        return 0
    res_msg = await session.execute(delete(msg_cls).where(msg_cls.session_id == sid))
    await session.execute(delete(rec_cls).where(rec_cls.session_id == sid))
    await session.execute(delete(sess_cls).where(sess_cls.id == sid))
    return int(getattr(res_msg, "rowcount", 0) or 0)


def legacy_telegram_keys(user_id: str) -> list[str]:
    """Return [user_id] plus raw DM user ID when `user_id` uses `dm:<uid>:<role>` scoping."""
    keys = [user_id]
    if user_id.startswith("dm:"):
        raw_uid = user_id.split(":")[1]
        if raw_uid:
            keys.append(raw_uid)
    return keys


def _tokenize_search_query(query: str) -> list[str]:
    tokens = re.findall(r"[a-zA-Z0-9_\-]+", (query or "").lower())
    return [t for t in dict.fromkeys(tokens) if len(t) >= 2][:8]


def _score_search_hit(
    text: str,
    tokens: list[str],
    *,
    created_at: Optional[datetime],
    platform: str,
    now: datetime,
) -> float:
    low = (text or "").lower()
    if not tokens:
        base = 1.0
    else:
        matched = 0.0
        for tok in tokens:
            cnt = low.count(tok)
            if cnt > 0:
                matched += 1.0 + math.log1p(cnt) * 0.35
        if matched <= 0.0:
            return 0.0
        base = matched / max(1, len(tokens))
        if " ".join(tokens) in low:
            base += 0.5
    ts = _as_utc(created_at)
    age_days = max(0.0, (now - ts).total_seconds() / 86400.0) if ts is not None else 30.0
    recency_boost = 1.0 / (1.0 + age_days / 14.0)
    plat_mult = 0.4 if platform == "cron" else 1.0
    return round((base + 0.35 * recency_boost) * plat_mult, 4)


async def search_sessions_portable(
    session: Any,
    *,
    user_id: Optional[str] = None,
    query: Optional[str] = None,
    session_id: Optional[str] = None,
    around_message_id: Optional[int] = None,
    after: Optional[datetime] = None,
    before: Optional[datetime] = None,
    limit: int = 10,
) -> list[SessionSearchHit]:
    """Portable PostgreSQL 16 + SQLite cross-session search with BM25/recency rerank and legacy fallback."""
    msg_cls = models_mod.AgentSessionMessage
    sess_cls = models_mod.AgentSession
    conv_cls = models_mod.TelegramConversation
    eff_limit = max(1, min(int(limit or 10), 25))
    now = _utcnow()
    after_utc = _as_utc(after)
    before_utc = _as_utc(before)
    tokens = _tokenize_search_query(query or "")

    # Mode 1: Direct session inspection (optionally around a specific message_id)
    if session_id:
        sid = str(session_id).strip()
        if sid.startswith("legacy:"):
            legacy_uid = sid.split(":", 1)[1]
            stmt_leg = (
                select(conv_cls)
                .where(conv_cls.telegram_user_id == type_coerce(legacy_uid, String))
                .order_by(conv_cls.timestamp.desc())
                .limit(eff_limit)
            )
            leg_rows = (await session.execute(stmt_leg)).scalars().all()
            return [
                SessionSearchHit(
                    session_id=sid,
                    platform="telegram",
                    title=f"Legacy session {legacy_uid}",
                    message_id=int(getattr(r, "id", 0) or 0),
                    role=str(getattr(r, "role", "")),
                    snippet=str(getattr(r, "message", "") or "")[:_MAX_SEARCH_SNIPPET_CHARS],
                    score=1.0,
                    created_at=getattr(r, "timestamp", None),
                )
                for r in reversed(leg_rows)
            ]

        sess_row = (await session.execute(select(sess_cls).where(sess_cls.id == sid))).scalars().first()
        if sess_row is not None and str(getattr(sess_row, "platform", "")).lower() in _HIDDEN_SEARCH_PLATFORMS:
            return []
        if user_id and sess_row is not None and str(getattr(sess_row, "user_id", "")) not in (str(user_id), "default"):
            return []

        stmt = select(msg_cls).where(msg_cls.session_id == sid, msg_cls.active == 1)
        if around_message_id is not None:
            half = max(2, eff_limit // 2)
            stmt = stmt.where(msg_cls.id >= int(around_message_id) - half, msg_cls.id <= int(around_message_id) + half)
        stmt = stmt.order_by(msg_cls.id.asc()).limit(eff_limit)
        rows = (await session.execute(stmt)).scalars().all()
        plat = str(getattr(sess_row, "platform", "telegram")) if sess_row is not None else "telegram"
        title = str(getattr(sess_row, "title", "") or sid) if sess_row is not None else sid
        return [
            SessionSearchHit(
                session_id=sid,
                platform=plat,
                title=title,
                message_id=int(getattr(r, "id", 0) or 0),
                role=str(getattr(r, "role", "")),
                snippet=str(getattr(r, "content", "") or "")[:_MAX_SEARCH_SNIPPET_CHARS],
                score=1.0,
                created_at=getattr(r, "created_at", None),
            )
            for r in rows
        ]

    # Mode 2: Keyword search or recent session browsing across agent_session_messages + legacy fallback
    hits: list[SessionSearchHit] = []
    sess_stmt = select(sess_cls)
    if user_id:
        sess_stmt = sess_stmt.where(sess_cls.user_id == str(user_id))
    sess_rows = (await session.execute(sess_stmt.order_by(sess_cls.updated_at.desc()).limit(100))).scalars().all()
    sess_meta: dict[str, tuple[str, str]] = {}
    allowed_sids: list[str] = []
    for sr in sess_rows:
        plat = str(getattr(sr, "platform", "telegram") or "telegram").lower()
        if plat in _HIDDEN_SEARCH_PLATFORMS:
            continue
        sid_val = str(getattr(sr, "id", ""))
        allowed_sids.append(sid_val)
        sess_meta[sid_val] = (plat, str(getattr(sr, "title", "") or sid_val))

    if allowed_sids:
        msg_stmt = select(msg_cls).where(msg_cls.session_id.in_(allowed_sids), msg_cls.active == 1)
        if tokens:
            msg_stmt = msg_stmt.where(or_(*[msg_cls.content.ilike(f"%{tok}%") for tok in tokens]))
        if after_utc is not None:
            msg_stmt = msg_stmt.where(msg_cls.created_at >= after_utc)
        if before_utc is not None:
            msg_stmt = msg_stmt.where(msg_cls.created_at <= before_utc)
        msg_stmt = msg_stmt.order_by(msg_cls.created_at.desc()).limit(eff_limit * 6)
        msg_rows = (await session.execute(msg_stmt)).scalars().all()
        for r in msg_rows:
            sid_val = str(getattr(r, "session_id", ""))
            plat, title = sess_meta.get(sid_val, ("telegram", sid_val))
            content = str(getattr(r, "content", "") or "")
            sc = _score_search_hit(content, tokens, created_at=getattr(r, "created_at", None), platform=plat, now=now)
            hits.append(
                SessionSearchHit(
                    session_id=sid_val,
                    platform=plat,
                    title=title,
                    message_id=int(getattr(r, "id", 0) or 0),
                    role=str(getattr(r, "role", "")),
                    snippet=content[:_MAX_SEARCH_SNIPPET_CHARS],
                    score=sc,
                    created_at=getattr(r, "created_at", None),
                )
            )

    # Read-only fallback to legacy telegram_conversations when canonical ledger has fewer than `eff_limit` hits
    if len(hits) < eff_limit:
        leg_stmt = select(conv_cls)
        if user_id:
            leg_stmt = leg_stmt.where(conv_cls.telegram_user_id == type_coerce(str(user_id), String))
        if tokens:
            leg_stmt = leg_stmt.where(or_(*[conv_cls.message.ilike(f"%{tok}%") for tok in tokens]))
        if after_utc is not None:
            leg_stmt = leg_stmt.where(conv_cls.timestamp >= after_utc)
        if before_utc is not None:
            leg_stmt = leg_stmt.where(conv_cls.timestamp <= before_utc)
        leg_stmt = leg_stmt.order_by(conv_cls.timestamp.desc()).limit(eff_limit * 4)
        leg_rows = (await session.execute(leg_stmt)).scalars().all()
        seen_texts = {(h.role, h.snippet[:120]) for h in hits}
        for r in leg_rows:
            msg_txt = str(getattr(r, "message", "") or "")
            role_val = str(getattr(r, "role", ""))
            if (role_val, msg_txt[:120]) in seen_texts:
                continue
            sc = _score_search_hit(
                msg_txt, tokens, created_at=getattr(r, "timestamp", None), platform="telegram", now=now
            )
            uid_val = str(getattr(r, "telegram_user_id", "default"))
            hits.append(
                SessionSearchHit(
                    session_id=f"legacy:{uid_val}",
                    platform="telegram",
                    title=f"Legacy session {uid_val}",
                    message_id=int(getattr(r, "id", 0) or 0),
                    role=role_val,
                    snippet=msg_txt[:_MAX_SEARCH_SNIPPET_CHARS],
                    score=sc,
                    created_at=getattr(r, "timestamp", None),
                )
            )
            seen_texts.add((role_val, msg_txt[:120]))

    def _hit_sort_key(hit: SessionSearchHit) -> tuple[float, float]:
        ts_utc = _as_utc(hit.created_at)
        return (hit.score, ts_utc.timestamp() if ts_utc is not None else 0.0)

    hits.sort(key=_hit_sort_key, reverse=True)
    return hits[:eff_limit]
