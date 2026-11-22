# ==============================================================================
# File: domain/ports/notification_port.py
# ==============================================================================

"""
Canonical Domain Port #4: Notification & Outbound Alerting Port.

Unifies NotifierPort and outbound channel dispatchers (Telegram, WhatsApp, Discord)
so application services and schedulers never import infrastructure.notifications directly.
"""

from __future__ import annotations

from typing import Any, Optional, Protocol, runtime_checkable

from monika.domain.ports.notifier import NotifierPort


@runtime_checkable
class NotificationPort(Protocol):
    """Canonical gateway for creating and resolving outbound notification dispatchers."""

    def get_notifier(self) -> NotifierPort:
        """Return canonical shared NotifierPort instance."""
        ...

    def create_notifier(self, *args: Any, **kwargs: Any) -> Any:
        """Create a configured AgentNotifier instance."""
        ...

    def set_shared_bot(self, bot: Any, chat_id: Optional[str] = None) -> None:
        """Bind active Telegram bot transport to the notification infrastructure."""
        ...

    def clear_shared_bot(self) -> None:
        """Unbind active Telegram bot transport during shutdown."""
        ...

    def get_alert_formatter(self) -> Any:
        """Return alert formatting helper facade."""
        ...


_NOTIFICATION_PORT: Optional[NotificationPort] = None


def register_notification_port(port: NotificationPort) -> None:
    """Register the canonical NotificationPort from bootstrap."""
    global _NOTIFICATION_PORT
    _NOTIFICATION_PORT = port


def get_notification_port() -> NotificationPort:
    """Return the registered NotificationPort (fail-closed if unregistered)."""
    if _NOTIFICATION_PORT is None:
        raise RuntimeError("NotificationPort is not registered in domain.ports.notification_port")
    return _NOTIFICATION_PORT


__all__ = [
    "NotificationPort",
    "register_notification_port",
    "get_notification_port",
]
