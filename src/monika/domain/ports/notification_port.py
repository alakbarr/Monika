# ==============================================================================
# File: domain/ports/notification_port.py
# ==============================================================================

"""
Canonical Domain Port #4: Notification & Outbound Alerting Port.

Defines strictly typed operational delivery contracts composing `NotifierPort`
for outbound alerts, trade proposals, cycle summaries, and outbox flushing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Protocol, runtime_checkable

from monika.domain.ports.notifier import NotifierPort


@dataclass(frozen=True)
class NotificationDeliveryResult:
    """Typed outcome of an outbound notification dispatch."""

    delivered: bool
    channel: str = "telegram"
    error: Optional[str] = None


@runtime_checkable
class NotificationPort(Protocol):
    """Canonical typed gateway for outbound operator notifications and alert outbox flushing."""

    @property
    def notifier(self) -> NotifierPort:
        """Underlying pure NotifierPort transport."""
        ...

    async def send_info(self, message: str) -> NotificationDeliveryResult:
        """Send an informational notification."""
        ...

    async def send_markdown(self, message: str) -> NotificationDeliveryResult:
        """Send a Markdown-formatted notification."""
        ...

    async def send_warning(self, message: str) -> NotificationDeliveryResult:
        """Send a warning notification."""
        ...

    async def send_critical(self, message: str) -> NotificationDeliveryResult:
        """Send a critical emergency alert."""
        ...

    async def send_proposal(
        self,
        message: str,
        *,
        analysis_id: Optional[int] = None,
    ) -> NotificationDeliveryResult:
        """Send a trade proposal notification with optional approval reference."""
        ...

    async def send_cycle_summary(self, summary: Mapping[str, object]) -> NotificationDeliveryResult:
        """Dispatch a structured cycle summary report."""
        ...

    async def flush_outbox(self) -> int:
        """Flush queued persistent outbox alerts and return delivered count."""
        ...

    def create_notifier(self) -> NotifierPort:
        """Construct a fresh concrete NotifierPort instance."""
        ...

    def get_notifier_factory(self) -> object:
        """Return the concrete notifier class/factory for runtime diagnostics."""
        ...


__all__ = [
    "NotificationDeliveryResult",
    "NotificationPort",
]
