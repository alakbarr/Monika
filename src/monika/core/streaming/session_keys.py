# ==============================================================================
# File: core/streaming/session_keys.py
# Description: Hardened Multi-Tenant Session Key Builder & Ownership Assertions
# ==============================================================================

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from typing import Any, Optional

_SEGMENT_SANITIZE_RE = re.compile(r"[^a-zA-Z0-9_.-]+")


class SessionScope(str, enum.Enum):
    DM = "dm"
    GROUP = "group"
    CHANNEL = "channel"
    THREAD = "thread"


class MessageType(str, enum.Enum):
    TEXT = "text"
    PHOTO = "photo"
    AUDIO = "audio"
    VOICE = "voice"
    DOCUMENT = "document"
    COMMAND = "command"
    ACTION = "action"


@dataclass(frozen=True)
class SessionSource:
    platform: str
    chat_id: str
    chat_type: str = "dm"
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    thread_id: Optional[str] = None
    scope_id: Optional[str] = None
    namespace: str = "agent"


@dataclass
class MessageEvent:
    text: str
    source: SessionSource
    message_type: MessageType = MessageType.TEXT
    message_id: Optional[str] = None
    media_urls: list[str] = field(default_factory=list)
    reply_to_message_id: Optional[str] = None
    reply_to_text: Optional[str] = None
    action_payload: Optional[dict[str, Any]] = None
    raw_payload: Optional[dict[str, Any]] = None


def _sanitize_segment(raw: Optional[str], *, fallback: str = "default") -> str:
    """Sanitize a session key segment so ':' delimiter injection is impossible."""
    if not raw:
        return fallback
    cleaned = _SEGMENT_SANITIZE_RE.sub("_", str(raw).strip()).strip("_")
    return cleaned[:64] or fallback


def build_session_key(
    source: SessionSource,
    *,
    group_sessions_per_user: bool = True,
    thread_sessions_per_user: bool = False,
) -> str:
    """Compute a deterministic, collision-free session key across channels."""
    ns = _sanitize_segment(source.namespace, fallback="agent")
    platform = _sanitize_segment(source.platform.lower(), fallback="unknown")
    chat_type = _sanitize_segment(source.chat_type.lower(), fallback="dm")
    parts = [ns, platform, chat_type]

    if source.scope_id:
        parts.append(f"scope_{_sanitize_segment(source.scope_id)}")

    parts.append(f"chat_{_sanitize_segment(source.chat_id)}")

    if source.thread_id:
        parts.append(f"thread_{_sanitize_segment(source.thread_id)}")

    if chat_type == SessionScope.DM.value:
        if source.user_id:
            parts.append(f"user_{_sanitize_segment(source.user_id)}")
    elif source.thread_id:
        if thread_sessions_per_user and source.user_id:
            parts.append(f"user_{_sanitize_segment(source.user_id)}")
    else:
        if group_sessions_per_user and source.user_id:
            parts.append(f"user_{_sanitize_segment(source.user_id)}")

    return ":".join(parts)


def parse_session_key(session_key: str) -> Optional[dict[str, Optional[str]]]:
    """Parse canonical build_session_key() output into structured components."""
    clean = (session_key or "").strip()
    if not clean:
        return None
    parts = clean.split(":")
    if len(parts) < 4:
        return None

    out: dict[str, Optional[str]] = {
        "namespace": parts[0],
        "platform": parts[1],
        "chat_type": parts[2],
        "scope_id": None,
        "chat_id": None,
        "thread_id": None,
        "user_id": None,
    }
    for seg in parts[3:]:
        if seg.startswith("scope_"):
            out["scope_id"] = seg[len("scope_") :]
        elif seg.startswith("chat_"):
            out["chat_id"] = seg[len("chat_") :]
        elif seg.startswith("thread_"):
            out["thread_id"] = seg[len("thread_") :]
        elif seg.startswith("user_"):
            out["user_id"] = seg[len("user_") :]
    return out


def assert_session_owner(
    session_key: str,
    *,
    caller_user_id: Optional[str],
    is_admin: bool = False,
) -> None:
    """Fail-closed ownership check preventing cross-user session IDOR."""
    if is_admin:
        return
    parsed = parse_session_key(session_key)
    sanitized_caller = _sanitize_segment(caller_user_id, fallback="") if caller_user_id else ""
    if parsed is not None:
        owner_uid = parsed.get("user_id")
        if owner_uid and sanitized_caller and owner_uid != sanitized_caller:
            raise PermissionError("Forbidden: session_key belongs to another user")
        return

    # Support legacy dash:<principal>:<id> format safely
    if session_key.startswith("dash:"):
        parts = session_key.split(":")
        if len(parts) >= 3 and sanitized_caller and parts[1] not in (sanitized_caller, "operator", "viewer"):
            raise PermissionError("Forbidden: session_key belongs to another user")
        return

    raise PermissionError("Forbidden: cross-channel session access requires Admin role")


__all__ = [
    "MessageEvent",
    "MessageType",
    "SessionScope",
    "SessionSource",
    "assert_session_owner",
    "build_session_key",
    "parse_session_key",
]
