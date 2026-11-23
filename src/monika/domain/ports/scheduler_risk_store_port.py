# ==============================================================================
# File: domain/ports/scheduler_risk_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for Position State Cache, Exit Reviewer, Flash Crash
Detector, and Edge Strategy Runner (PR R3.3 Wave B3 — Cluster S2a).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class PositionCacheRefreshSnapshot:
    """Typed snapshot of DB kill-switch state and active/orphan position symbols."""

    db_kill_active: bool
    open_symbols: tuple[str, ...]
    orphan_symbols: tuple[str, ...]


@dataclass(frozen=True)
class FlashCrashCandlePoint:
    """Typed OHLC candle slice used by FlashCrashDetector."""

    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class ActiveSymbolSlotsResult:
    """Typed active strategy slots and legacy unattributed block flag for a symbol."""

    blocked_slots: tuple[tuple[Optional[str], Optional[str]], ...]
    legacy_block_all: bool


@runtime_checkable
class SchedulerRiskStorePort(Protocol):
    """Typed persistence port backing position state cache, exit review, flash crash, and edge runner."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        """Open a managed async transaction context."""
        ...

    def is_tx_factory_initialized(self) -> bool:
        """Return True if the persistence transaction factory has been initialized."""
        ...

    async def fetch_position_cache_snapshot(
        self,
        *,
        is_paper: Optional[bool],
        tx: object,
    ) -> PositionCacheRefreshSnapshot: ...

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]: ...

    async def upsert_system_config(
        self,
        *,
        key: str,
        value: str,
        tx: object,
        commit: bool = True,
    ) -> None: ...

    async def list_system_configs_by_prefix(
        self,
        *,
        prefix: str,
        tx: object,
    ) -> list[tuple[str, Optional[str]]]: ...

    async def delete_system_configs_by_keys(
        self,
        *,
        keys: Sequence[str],
        tx: object,
        commit: bool = True,
    ) -> int: ...

    async def list_open_positions(
        self,
        *,
        is_paper: Optional[bool] = None,
        symbol: Optional[str] = None,
        tx: object,
    ) -> list[object]: ...

    async def list_open_position_symbols(self, *, tx: object) -> list[str]: ...

    async def get_latest_price_bar(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        tx: object,
    ) -> Optional[tuple[float, Optional[datetime]]]: ...

    async def get_latest_atr_h1(
        self,
        *,
        symbol: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[float]: ...

    async def list_recent_candles_since(
        self,
        *,
        symbol: str,
        timeframe: str,
        since: datetime,
        tx: object,
    ) -> list[FlashCrashCandlePoint]: ...

    async def record_flash_crash_audit(
        self,
        *,
        description: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None: ...

    async def list_recent_closed_positions(
        self,
        *,
        symbol: str,
        limit: int = 5,
        tx: object,
    ) -> list[tuple[str, float]]: ...

    async def get_recent_strategy_analysis_time(
        self,
        *,
        symbol: str,
        strategy_id: str,
        cutoff: datetime,
        tx: object,
    ) -> Optional[datetime]: ...

    async def list_active_symbol_slots(
        self,
        *,
        symbol: str,
        is_paper: bool,
        tx: object,
    ) -> ActiveSymbolSlotsResult: ...

    async def get_latest_vix_close(self, *, tx: object) -> Optional[float]: ...

    async def get_latest_llm_analysis_payload(
        self,
        *,
        symbol: str,
        tx: object,
    ) -> Optional[dict[str, object]]: ...

    def build_edge_asset_analysis(
        self,
        *,
        symbol: str,
        generated_at: datetime,
        decision: str,
        confidence: float,
        entry_zone: str,
        price_at_analysis: Optional[float],
        stop_loss: Optional[float],
        take_profit: Optional[float],
        invalidation: str,
        rationale: str,
        decision_source: str,
        risk_multiplier: float,
        source_strategy_id: str,
        pair_group_id: Optional[str] = None,
    ) -> object: ...

    def build_trade_trigger(
        self,
        *,
        asset_analysis_id: object,
        trigger_type: str,
        condition_json: str,
        status: str = "pending",
    ) -> object: ...


__all__ = [
    "ActiveSymbolSlotsResult",
    "FlashCrashCandlePoint",
    "PositionCacheRefreshSnapshot",
    "SchedulerRiskStorePort",
]
