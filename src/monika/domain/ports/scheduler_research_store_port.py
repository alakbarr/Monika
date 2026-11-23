# ==============================================================================
# File: domain/ports/scheduler_research_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for Research, Digest, Playbook, Synthesis, and Cron
Schedulers (PR R3.3 Wave B3 — Cluster S3).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import AsyncContextManager, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class CronDeliveryRecord:
    """Typed pending cron delivery record drained from the durable delivery queue."""

    delivery_id: str
    job_id: str
    text: str
    created_at: str


@runtime_checkable
class SchedulerResearchStorePort(Protocol):
    """Typed store port for digest slicing, playbook curation, alpha discovery, synthesis, and cron deliveries."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        """Open a managed async transaction context."""
        ...

    async def commit_tx(self, tx: object) -> None:
        """Commit an open managed transaction."""
        ...

    async def count_recent_digest_slices(self, *, since: datetime, tx: object) -> int:
        """Count NewsDigestSlice rows generated at or after `since`."""
        ...

    async def has_recent_digest_slice(self, *, since: datetime, tx: object) -> bool:
        """Return True if at least one NewsDigestSlice exists at or after `since`."""
        ...

    async def fetch_closed_paper_trade_pnls(
        self,
        *,
        symbol: str,
        since: datetime,
        limit: int = 50,
        tx: object,
    ) -> list[float]:
        """Fetch recent closed paper-trade `pnl_pct` values for `symbol` since `since`."""
        ...

    async def fetch_profitable_reflection_lessons(
        self,
        *,
        symbol: str,
        limit: int = 30,
        tx: object,
    ) -> list[str]:
        """Fetch non-empty lesson texts from resolved profitable DecisionReflection rows."""
        ...

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        """Read a SystemConfig value by key within `tx`."""
        ...

    async def upsert_system_config(self, *, key: str, value: str, tx: object) -> None:
        """Insert or update a SystemConfig key/value row within `tx`."""
        ...

    async def add_activity_log(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[str] = None,
        tx: object,
    ) -> None:
        """Stage an ActivityLog record inside `tx`."""
        ...

    def get_sandbox_query_symbols(self) -> dict[str, object]:
        """Return query/type bindings required by the synthesized strategy execution sandbox."""
        ...

    def build_canary_candles(
        self,
        symbol: str,
        *,
        timeframe: str = "H1",
        count: int = 120,
    ) -> list[object]:
        """Construct deterministic synthetic OHLCV bar objects for strategy canary validation."""
        ...

    def enqueue_cron_delivery(
        self,
        *,
        delivery_id: str,
        job_id: str,
        target_session_id: str,
        payload_text: str,
        created_at: str,
        db_path: Optional[Path] = None,
    ) -> None:
        """Persist a pending cron delivery targeting `target_session_id`."""
        ...

    def drain_pending_cron_deliveries(
        self,
        *,
        target_session_id: str,
        delivered_at: str,
        db_path: Optional[Path] = None,
    ) -> list[CronDeliveryRecord]:
        """Read and mark delivered all pending cron deliveries for `target_session_id`."""
        ...


__all__ = [
    "CronDeliveryRecord",
    "SchedulerResearchStorePort",
]
