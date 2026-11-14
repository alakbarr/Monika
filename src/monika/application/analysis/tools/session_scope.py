# ==============================================================================
# File: application/analysis/tools/session_scope.py
# ==============================================================================

"""Per-session ContextVar scope and bounded store lookup for stateful domain tools."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import contextvars
import os
import threading
from pathlib import Path
from typing import Any, Optional, TypeVar

T = TypeVar("T")

DEFAULT_TOOL_SESSION_ID: str = "default"
_ACTIVE_TOOL_SESSION_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "monika_tool_session_id", default=DEFAULT_TOOL_SESSION_ID
)
_ACTIVE_WORKSPACE_CWD: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "monika_workspace_cwd", default=None
)


def get_active_workspace_cwd(context: Any = None) -> Optional[str]:
    """Return explicit context workspace_cwd or active ContextVar workspace path."""
    raw: Any = None
    if isinstance(context, dict):
        raw = context.get("workspace_cwd") or context.get("cwd")
    elif context is not None:
        raw = getattr(context, "workspace_cwd", None) or getattr(context, "cwd", None)
    if isinstance(raw, (str, Path)) and str(raw).strip():
        return str(raw).strip()
    ctx_val = _ACTIVE_WORKSPACE_CWD.get()
    return ctx_val if isinstance(ctx_val, str) and ctx_val.strip() else None


def bind_workspace_cwd(workspace_cwd: Optional[str | Path]) -> contextvars.Token[Optional[str]]:
    """Bind the active ContextVar to workspace_cwd and return a reset token."""
    normalized = str(workspace_cwd).strip() if workspace_cwd is not None and str(workspace_cwd).strip() else None
    return _ACTIVE_WORKSPACE_CWD.set(normalized)


def reset_workspace_cwd(token: contextvars.Token[Optional[str]]) -> None:
    """Reset the active workspace_cwd ContextVar using the captured token."""
    _ACTIVE_WORKSPACE_CWD.reset(token)


def resolve_workspace_path(path: str, context: Any = None) -> str:
    """Resolve relative paths against active workspace_cwd when present."""
    if not path:
        return path
    p = Path(path)
    if p.is_absolute():
        return path
    cwd = get_active_workspace_cwd(context=context)
    if not cwd:
        return path
    return os.path.normpath(str(Path(cwd) / p))


def get_active_tool_session_id() -> str:
    """Return the active async/thread tool session identifier."""
    val = _ACTIVE_TOOL_SESSION_ID.get()
    return val if isinstance(val, str) and val.strip() else DEFAULT_TOOL_SESSION_ID


def resolve_tool_session_id(context: Any = None, session_id: Optional[str] = None) -> str:
    """Resolve explicit session_id, context.session_id, or active ContextVar session."""
    if isinstance(session_id, str) and session_id.strip():
        return session_id.strip()
    if isinstance(context, dict):
        ctx_sid = context.get("session_id")
        if isinstance(ctx_sid, str) and ctx_sid.strip():
            return ctx_sid.strip()
    elif context is not None:
        ctx_sid = getattr(context, "session_id", None)
        if isinstance(ctx_sid, str) and ctx_sid.strip():
            return ctx_sid.strip()
    return get_active_tool_session_id()


def bind_tool_session_id(session_id: Optional[str]) -> contextvars.Token[str]:
    """Bind the active ContextVar to session_id and return a reset token."""
    normalized = session_id.strip() if isinstance(session_id, str) and session_id.strip() else DEFAULT_TOOL_SESSION_ID
    return _ACTIVE_TOOL_SESSION_ID.set(normalized)


def reset_tool_session_id(token: contextvars.Token[str]) -> None:
    """Reset the active tool session ContextVar using the captured token."""
    _ACTIVE_TOOL_SESSION_ID.reset(token)


def get_or_create_session_slot(
    stores: OrderedDict[str, T],
    default_slot: T,
    factory: Callable[[], T],
    *,
    session_id: Optional[str] = None,
    max_sessions: int = 128,
    lock: Optional[threading.Lock] = None,
) -> T:
    """Fetch or lazily instantiate a session-isolated engine/store with bounded LRU eviction."""
    sid = resolve_tool_session_id(session_id=session_id)
    if sid == DEFAULT_TOOL_SESSION_ID:
        return default_slot

    def _lookup() -> T:
        if sid in stores:
            stores.move_to_end(sid)
            return stores[sid]
        while len(stores) >= max_sessions:
            oldest_key = next(iter(stores))
            if oldest_key == DEFAULT_TOOL_SESSION_ID:
                stores.move_to_end(oldest_key)
                if len(stores) <= 1:
                    break
                oldest_key = next(iter(stores))
            stores.pop(oldest_key, None)
        created = factory()
        stores[sid] = created
        return created

    if lock is not None:
        with lock:
            return _lookup()
    return _lookup()
