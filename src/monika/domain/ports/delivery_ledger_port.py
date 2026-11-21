# ==============================================================================
# File: domain/ports/delivery_ledger_port.py
# Description: Domain Port & Pure Helpers for Outbound Delivery Ledger
# ==============================================================================

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional, Protocol

_FLOOD_REGEX = re.compile(
    r"(?:retry in|retry after|flood wait:?|wait\s+|too many requests.*?wait\s*)\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


class DeliveryStatus(str, Enum):
    PENDING = "PENDING"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    DEAD_LETTER = "DEAD_LETTER"


@dataclass
class DeliveryEntry:
    idempotency_key: str
    platform: str
    recipient_id: str
    payload_hash: str
    status: DeliveryStatus
    attempts: int
    max_attempts: int
    created_at: float
    updated_at: float
    delivered_at: Optional[float] = None
    error_message: Optional[str] = None
    payload_json: Optional[str] = None
    flood_not_before: float = 0.0


def extract_flood_wait(error_str: str, default: float = 30.0) -> Optional[float]:
    """Extract wait duration in seconds from HTTP 429 / RetryAfter errors."""
    if not error_str:
        return None
    match = _FLOOD_REGEX.search(error_str)
    if match:
        try:
            wait_sec = float(match.group(1))
            return min(max(wait_sec, 1.0), 600.0)
        except ValueError:
            return default
    lowered = error_str.lower()
    if "429" in lowered or "too many requests" in lowered or "flood" in lowered:
        return default
    return None


def compute_idempotency_key(platform: str, recipient_id: str, content: str) -> str:
    """Compute deterministic SHA-256 idempotency key for outbound notifications."""
    raw = f"{platform.strip().lower()}:{str(recipient_id).strip()}:{content.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class DeliveryLedgerPort(Protocol):
    """Port interface for idempotent outbound notification delivery tracking."""

    async def register_intent(
        self,
        idempotency_key: str,
        platform: str,
        recipient_id: str,
        payload: Any,
        max_attempts: int = 3,
    ) -> tuple[bool, Optional[DeliveryEntry]]: ...

    async def mark_delivered(self, idempotency_key: str) -> None: ...

    async def mark_flood_delayed(self, idempotency_key: str, wait_seconds: float) -> None: ...

    async def mark_failed(self, idempotency_key: str, error: str) -> DeliveryStatus: ...

    async def get_pending_deliveries(self, limit: int = 50) -> list[DeliveryEntry]: ...

    async def get_record(self, idempotency_key: str) -> Optional[DeliveryEntry]: ...

    async def list_dead_letters(self, limit: int = 50) -> list[DeliveryEntry]: ...

    async def count_dead_letters(self) -> int: ...


__all__ = [
    "DeliveryEntry",
    "DeliveryLedgerPort",
    "DeliveryStatus",
    "compute_idempotency_key",
    "extract_flood_wait",
]
