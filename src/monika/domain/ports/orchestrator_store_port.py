# ==============================================================================
# File: domain/ports/orchestrator_store_port.py
# ==============================================================================

"""
Typed Domain Persistence & Runtime Port for TradingAgent Orchestrator
(PR R3.3 Wave B2 — closes F6-HIGH-06).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import AsyncContextManager, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class ShutdownPositionSnapshot:
    """Typed open-position summary captured during graceful orchestrator shutdown."""

    ticket: Optional[int]
    symbol: str
    direction: str
    volume: float
    entry_price: float
    sl: Optional[float]
    tp: Optional[float]


@dataclass(frozen=True)
class RecoveryCycleBriefTimestamps:
    """Typed latest cycle and fundamental brief timestamps for restart catch-up checks."""

    last_cycle_at: Optional[datetime]
    last_brief_generated_at: Optional[datetime]


@runtime_checkable
class OrchestratorStorePort(Protocol):
    """Typed persistence and runtime lifecycle port for TradingAgent orchestrator subsystems."""

    def open_tx(self) -> AsyncContextManager[object]:
        """Open a managed async transaction context for orchestrator recovery/monitor loops."""
        ...

    async def list_open_positions_and_emit_shutdown_event(
        self,
        *,
        correlation_id: str,
        actor: str = "main",
    ) -> list[ShutdownPositionSnapshot]:
        """Query open positions and emit a durable `system.shutdown` audit event."""
        ...

    async def get_latest_cycle_and_brief_timestamps(self) -> RecoveryCycleBriefTimestamps:
        """Fetch latest CyclePerformance and FundamentalBrief timestamps in a single transaction."""
        ...

    async def get_latest_news_digest_timestamp(self) -> Optional[datetime]:
        """Fetch latest NewsDigest generation timestamp, if any."""
        ...

    def run_startup_repair_ledger(self) -> dict[str, object]:
        """Execute startup WAL/ledger crash repairs synchronously (intended for thread offload)."""
        ...

    async def disable_batched_telemetry(self) -> None:
        """Flush and close batched telemetry sinks before persistence shutdown."""
        ...

    async def close_http_client_pools(self) -> None:
        """Close shared outbound HTTP connection pools during graceful shutdown."""
        ...


__all__ = [
    "OrchestratorStorePort",
    "RecoveryCycleBriefTimestamps",
    "ShutdownPositionSnapshot",
]
