# ==============================================================================
# File: logging_observability/dashboard/ws_ticket.py
# ==============================================================================

"""Compatibility re-export of single-use WebSocket ticket manager from core.security."""

from monika.core.security.http_auth import (
    DEFAULT_TICKET_TTL_SECONDS,
    TicketPayload,
    WsTicketManager,
    WsTicketPayload,
    get_ws_ticket_manager,
)

__all__ = [
    "DEFAULT_TICKET_TTL_SECONDS",
    "TicketPayload",
    "WsTicketManager",
    "WsTicketPayload",
    "get_ws_ticket_manager",
]
