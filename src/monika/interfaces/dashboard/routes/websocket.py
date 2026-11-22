# ==============================================================================
# File: logging_observability/dashboard/routes/websocket.py
# Description: Thin Backward-Compatible Facade for Modular routes/ws Package
# ==============================================================================

"""WebSocket streaming & conversation session router facade."""

from __future__ import annotations

from monika.interfaces.dashboard.routes.ws import (
    MAX_ACTIVE_WEBSOCKETS,
    TokenCoalescingBuffer,
    _authorize_ws_chat_session,
    _is_origin_allowed,
    create_ws_ticket,
    get_session_messages,
    list_sessions,
    router,
    websocket_agent_chat,
    websocket_live_feed,
    websocket_router,
    websocket_system_logs,
    websocket_terminal_pty,
)

__all__ = [
    "MAX_ACTIVE_WEBSOCKETS",
    "TokenCoalescingBuffer",
    "_authorize_ws_chat_session",
    "_is_origin_allowed",
    "create_ws_ticket",
    "get_session_messages",
    "list_sessions",
    "router",
    "websocket_agent_chat",
    "websocket_live_feed",
    "websocket_router",
    "websocket_system_logs",
    "websocket_terminal_pty",
]
