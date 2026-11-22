"""
Modular WebSocket & Session Routes Package.
"""

from __future__ import annotations

from monika.interfaces.dashboard.routes.ws.agent_chat import websocket_agent_chat
from monika.interfaces.dashboard.routes.ws.common import (
    MAX_ACTIVE_WEBSOCKETS,
    TokenCoalescingBuffer,
    authorize_ws_chat_session as _authorize_ws_chat_session,
    create_ws_ticket,
    get_session_messages,
    is_origin_allowed as _is_origin_allowed,
    list_sessions,
    router,
    websocket_router,
)
from monika.interfaces.dashboard.routes.ws.live_feed import websocket_live_feed
from monika.interfaces.dashboard.routes.ws.logs import websocket_system_logs
from monika.interfaces.dashboard.routes.ws.terminal_pty import websocket_terminal_pty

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
