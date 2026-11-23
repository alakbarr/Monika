# ==============================================================================
# File: domain/ports/protocol_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for `application/protocol/` (SSVP, EnhancedCDS,
BriefContaminationGuard, ContextCoherence, ContextSnapshot, CoherenceFlagTracker).

Eliminates direct SQLAlchemy/ORM imports from `application/protocol/` and replaces
per-symbol N+1 queries with batched `GROUP BY symbol` reads (`F6-CRIT-30`, PR R3.3).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class BatchedTemporalTimestamps:
    """Cycle-level batched timestamps for temporal CDS across all symbols (4 queries total)."""

    brief_ts: Optional[datetime] = None
    vix_ts: Optional[object] = None
    h4_ohlcv_by_symbol: dict[str, datetime] = field(default_factory=dict)
    indicators_by_symbol: dict[str, datetime] = field(default_factory=dict)


@dataclass(frozen=True)
class ProtocolBarSample:
    """Detached OHLCV close/timestamp sample for protocol divergence checks."""

    timestamp: datetime
    close: float


@dataclass(frozen=True)
class ProtocolAnalysisDecision:
    """Detached AssetAnalysis decision & timestamp for task CDS."""

    decision: str
    generated_at: Optional[datetime]


@dataclass(frozen=True)
class ProtocolBriefRecord:
    """Detached FundamentalBrief record for SSVP, Snapshot, and ContaminationGuard."""

    brief_id: Optional[int]
    generated_at: Optional[datetime]
    structured_json: Optional[str]
    currency_bias: Optional[dict[str, object]] = None


@runtime_checkable
class ProtocolStorePort(Protocol):
    """Typed store port backing all `application/protocol/` persistence queries."""

    async def list_recent_h4_bars(
        self,
        symbol: str,
        *,
        limit: int = 20,
        tx: object,
    ) -> list[ProtocolBarSample]:
        """Return chronologically ordered recent H4 bars for `symbol`."""
        ...

    async def list_h4_bars_around_time(
        self,
        symbol: str,
        *,
        center_time: datetime,
        window_hours: int = 4,
        tx: object,
    ) -> list[ProtocolBarSample]: ...

    async def get_latest_h4_bar(
        self,
        symbol: str,
        *,
        tx: object,
    ) -> Optional[ProtocolBarSample]: ...

    async def get_batched_temporal_timestamps(
        self,
        symbols: Sequence[str],
        *,
        now: datetime,
        eod_cutoff: Optional[datetime] = None,
        include_vix: bool = True,
        tx: object,
    ) -> BatchedTemporalTimestamps:
        """Fetch brief_ts, optional vix_ts, and GROUP BY symbol max OHLCV/indicator timestamps in <=4 queries."""
        ...

    async def list_recent_analysis_decisions(
        self,
        symbol: str,
        *,
        limit: int = 5,
        tx: object,
    ) -> list[ProtocolAnalysisDecision]: ...

    async def list_recent_briefs_since(
        self,
        *,
        cutoff: datetime,
        limit: int = 20,
        tx: object,
    ) -> list[ProtocolBriefRecord]: ...

    async def get_latest_brief(
        self,
        *,
        tx: object,
    ) -> Optional[ProtocolBriefRecord]: ...

    async def list_recent_dxy_closes(
        self,
        *,
        eod_cutoff: Optional[datetime] = None,
        limit: int = 5,
        tx: object,
    ) -> list[float]: ...

    async def get_latest_vix_sample(
        self,
        *,
        eod_cutoff: Optional[datetime] = None,
        tx: object,
    ) -> Optional[tuple[float, Optional[object]]]:
        """Return `(close, date)` of latest VIX record or None."""
        ...

    async def list_analysis_snapshot_ids_since(
        self,
        *,
        cycle_start: datetime,
        tx: object,
    ) -> list[str]: ...

    async def get_system_config_value(
        self,
        key: str,
        *,
        tx: object,
    ) -> Optional[str]: ...

    async def list_coherence_override_trades(
        self,
        *,
        since: datetime,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[tuple[Optional[float], str]]:
        """Return `(pnl_pct, analysis_rationale)` pairs for closed market-outcome paper trades."""
        ...


__all__ = [
    "BatchedTemporalTimestamps",
    "ProtocolAnalysisDecision",
    "ProtocolBarSample",
    "ProtocolBriefRecord",
    "ProtocolStorePort",
]
