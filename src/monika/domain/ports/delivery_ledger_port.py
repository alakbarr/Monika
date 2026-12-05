# ==============================================================================
# File: domain/ports/delivery_ledger_port.py
# Description: Domain Port & Pure Helpers for Outbound Delivery Ledger
# ==============================================================================

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import html
import re
from typing import Any, Optional, Protocol, Sequence, runtime_checkable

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
        wait_sec = float(match.group(1))
        return min(max(wait_sec, 1.0), 600.0)
    lowered = error_str.lower()
    if "429" in lowered or "too many requests" in lowered or "flood" in lowered:
        return default
    return None


def compute_idempotency_key(platform: str, recipient_id: str, content: str) -> str:
    """Compute deterministic SHA-256 idempotency key for outbound notifications."""
    raw = f"{platform.strip().lower()}:{str(recipient_id).strip()}:{content.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OutboundRecord:
    """Normalized delivered outbound notification, command output, or chart artifact record."""

    idempotency_key: str
    platform: str
    recipient_id: str
    category: str
    title: str
    plain_text: str
    delivered_at: float
    metadata: dict[str, Any] = field(default_factory=dict)


def html_to_plain_summary(raw_text: str, *, max_chars: int = 12000) -> tuple[str, str]:
    """Strip HTML tags/entities and return `(title_line, plain_text)` for ledger indexing."""
    text = html.unescape(re.sub(r"<[^>]+>", "", str(raw_text or "")))
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    plain = "\n".join(lines)[:max_chars]
    title = ""
    for ln in lines:
        cleaned = ln.lstrip("●▲▼▸•-* ").strip()
        if cleaned.upper() in ("INFO", "WARNING", "ALERT", "CRITICAL", "CRITICAL · SYSTEM ALERT"):
            continue
        title = cleaned[:160]
        break
    if not title and lines:
        title = lines[0][:160]
    return title, plain


def classify_outbound_category(plain_text: str, *, prefix: str = "", default: str = "system_info") -> str:
    """Deterministically categorize an outbound system message for recall filtering."""
    blob = f"{prefix}\n{plain_text}".upper()
    if "DAILY DESK REPORT" in blob:
        return "daily_desk_report"
    if "SMART MONEY CONCEPTS (SMC)" in blob or "CANDLESTICK CHART" in blob or "EQUITY CURVE" in blob:
        return "chart_artifact"
    if "ACTION PROPOSAL" in blob or "TRADE PROPOSAL" in blob:
        return "trade_proposal"
    if "CRITICAL" in blob or "RISKGATE" in blob or "KILL" in blob or "DRAWDOWN" in blob or "EMERGENCY" in blob:
        return "risk_alert"
    if "CYCLE COMPLETE" in blob or "OPEN POSITIONS" in blob or "SL/TP" in blob or "POSITION" in blob:
        return "position_alert"
    if "BREAKING" in blob or "NEWS" in blob or "HIGH-IMPACT" in blob or "RELEASE" in blob:
        return "news_alert"
    return default


@runtime_checkable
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

    async def record_delivered_message(
        self,
        *,
        platform: str,
        recipient_id: str,
        category: str,
        title: str,
        plain_text: str,
        metadata: Optional[dict[str, Any]] = None,
        tx: Optional[object] = None,
    ) -> str: ...

    async def list_recent_delivered(
        self,
        *,
        recipient_ids: Sequence[str],
        since_ts: float,
        category: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 10,
        tx: Optional[object] = None,
    ) -> list[OutboundRecord]: ...


__all__ = [
    "DeliveryEntry",
    "DeliveryLedgerPort",
    "DeliveryStatus",
    "OutboundRecord",
    "classify_outbound_category",
    "compute_idempotency_key",
    "extract_flood_wait",
    "html_to_plain_summary",
]
