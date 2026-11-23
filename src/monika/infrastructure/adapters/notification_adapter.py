# ==============================================================================
# File: infrastructure/adapters/notification_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #4 (NotificationPort)."""

from __future__ import annotations

from typing import Mapping, Optional

from monika.domain.ports.notification_port import NotificationDeliveryResult, NotificationPort
from monika.domain.ports.notifier import NotifierPort
from monika.infrastructure.notifications.telegram_notifier import AgentNotifier, get_notifier


class InfrastructureNotificationAdapter(NotificationPort):
    """Concrete typed NotificationPort delegating to AgentNotifier."""

    def __init__(self, notifier: Optional[AgentNotifier] = None) -> None:
        self._notifier = notifier

    def _resolve(self) -> AgentNotifier:
        if self._notifier is None:
            self._notifier = get_notifier()
        return self._notifier

    @property
    def notifier(self) -> NotifierPort:
        return self._resolve()

    async def send_info(self, message: str) -> NotificationDeliveryResult:
        try:
            await self._resolve().send_info(message)
            return NotificationDeliveryResult(delivered=True)
        except Exception as exc:
            return NotificationDeliveryResult(delivered=False, error=str(exc))

    async def send_markdown(self, message: str) -> NotificationDeliveryResult:
        try:
            await self._resolve().send_markdown(message)
            return NotificationDeliveryResult(delivered=True)
        except Exception as exc:
            return NotificationDeliveryResult(delivered=False, error=str(exc))

    async def send_warning(self, message: str) -> NotificationDeliveryResult:
        try:
            await self._resolve().send_warning(message)
            return NotificationDeliveryResult(delivered=True)
        except Exception as exc:
            return NotificationDeliveryResult(delivered=False, error=str(exc))

    async def send_critical(self, message: str) -> NotificationDeliveryResult:
        try:
            await self._resolve().send_critical(message)
            return NotificationDeliveryResult(delivered=True)
        except Exception as exc:
            return NotificationDeliveryResult(delivered=False, error=str(exc))

    async def send_proposal(
        self,
        message: str,
        *,
        analysis_id: Optional[int] = None,
    ) -> NotificationDeliveryResult:
        try:
            agent_notifier = self._resolve()
            keyboard = AgentNotifier.build_trade_proposal_keyboard(analysis_id) if analysis_id is not None else None
            await agent_notifier.send_proposal(message, reply_markup=keyboard)
            return NotificationDeliveryResult(delivered=True)
        except Exception as exc:
            return NotificationDeliveryResult(delivered=False, error=str(exc))

    async def send_cycle_summary(self, summary: Mapping[str, object]) -> NotificationDeliveryResult:
        try:
            await self._resolve().send_cycle_summary(dict(summary))
            return NotificationDeliveryResult(delivered=True)
        except Exception as exc:
            return NotificationDeliveryResult(delivered=False, error=str(exc))

    async def flush_outbox(self) -> int:
        return int(await self._resolve().flush_outbox())

    def create_notifier(self) -> NotifierPort:
        return AgentNotifier()

    def get_notifier_factory(self) -> object:
        return AgentNotifier


__all__ = ["InfrastructureNotificationAdapter"]
