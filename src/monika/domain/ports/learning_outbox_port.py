"""Strict domain port for durable trade-close learning outbox persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

OutboxEventType = Literal["partial_tp", "final_close"]
OutboxStatus = Literal["pending", "processing", "done", "dead_letter"]


def build_trade_close_idempotency_key(
    *,
    is_paper: bool,
    entity_id: int,
    event_type: OutboxEventType,
    close_seq: int = 0,
) -> str:
    """Build canonical trade-close outbox idempotency key separating partial_tp vs final_close."""
    if isinstance(entity_id, bool) or entity_id <= 0:
        raise ValueError(f"entity_id must be a positive integer, got {entity_id!r}")
    if isinstance(close_seq, bool) or close_seq < 0:
        raise ValueError(f"close_seq must be a non-negative integer, got {close_seq!r}")
    if event_type == "final_close" and close_seq != 0:
        raise ValueError(f"final_close requires close_seq == 0, got {close_seq}")
    if event_type == "partial_tp" and close_seq < 1:
        raise ValueError(f"partial_tp requires close_seq >= 1, got {close_seq}")
    scope = "paper" if is_paper else "live"
    return f"{scope}:{entity_id}:{event_type}:{close_seq}"


@dataclass(frozen=True, slots=True)
class TradeCloseOutboxRow:
    """Immutable DTO representing one durable trade-close learning event."""

    id: int
    idempotency_key: str
    event_type: OutboxEventType
    is_paper: bool
    symbol: str
    position_id: int | None
    paper_trade_id: int | None
    broker_ticket: int | None
    payload_json: str
    status: OutboxStatus
    attempts: int
    max_attempts: int
    lease_until: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    processed_at: datetime | None


@runtime_checkable
class TradeCloseOutboxPort(Protocol):
    """Port for atomic enqueue, leased claiming, completion, retry/dead-letter, and pruning."""

    async def enqueue_event(
        self,
        *,
        idempotency_key: str,
        event_type: OutboxEventType,
        is_paper: bool,
        symbol: str,
        payload_json: str,
        position_id: int | None = None,
        paper_trade_id: int | None = None,
        broker_ticket: int | None = None,
        max_attempts: int = 5,
        tx: object | None = None,
    ) -> bool: ...

    async def claim_pending_batch(
        self,
        *,
        limit: int = 20,
        lease_seconds: int = 300,
        now_utc: datetime | None = None,
    ) -> list[TradeCloseOutboxRow]: ...

    async def mark_done(
        self,
        outbox_id: int,
        *,
        now_utc: datetime | None = None,
    ) -> bool: ...

    async def mark_failed(
        self,
        outbox_id: int,
        *,
        error: str,
        retry_delay_seconds: int = 30,
        now_utc: datetime | None = None,
    ) -> OutboxStatus: ...

    async def prune_terminal(
        self,
        *,
        retention_days: int = 30,
        now_utc: datetime | None = None,
    ) -> int: ...

    async def count_by_status(self) -> dict[str, int]: ...


__all__ = [
    "OutboxEventType",
    "OutboxStatus",
    "TradeCloseOutboxPort",
    "TradeCloseOutboxRow",
    "build_trade_close_idempotency_key",
]
