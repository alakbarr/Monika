# ==============================================================================
# File: infrastructure/adapters/notification_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #4 (NotificationPort)."""

from __future__ import annotations

from typing import Any, Optional

from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.notifier import NotifierPort
from monika.infrastructure.notifications import telegram_notifier
from monika.infrastructure.notifications.telegram_notifier import AgentNotifier, get_notifier


class InfrastructureNotificationAdapter(NotificationPort):
    """Concrete NotificationPort binding AgentNotifier and Telegram notification helpers."""

    def get_notifier(self) -> NotifierPort:
        return get_notifier()

    def create_notifier(self, *args: Any, **kwargs: Any) -> Any:
        return AgentNotifier(*args, **kwargs)

    def set_shared_bot(self, bot: Any, chat_id: Optional[str] = None) -> None:
        AgentNotifier._shared_bot = bot
        if chat_id is not None:
            notifier = get_notifier()
            notifier.admin_id = str(chat_id)

    def clear_shared_bot(self) -> None:
        AgentNotifier._shared_bot = None

    def get_alert_formatter(self) -> Any:
        return telegram_notifier


__all__ = ["InfrastructureNotificationAdapter"]
