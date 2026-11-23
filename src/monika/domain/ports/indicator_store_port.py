# ==============================================================================
# File: domain/ports/indicator_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Ports for Market Structure & Technical Indicator Services.

Separates pure domain calculations from relational persistence, enabling composition-based
application services with savepoint isolation per `(symbol, timeframe)` (F6-CRIT-23).
"""

from __future__ import annotations

from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, Sequence, runtime_checkable

import pandas as pd

from monika.domain.indicators.structure import (
    FVGData,
    LiquidityZoneData,
    OrderBlockData,
    StructureBreakData,
)


@runtime_checkable
class MarketStructureStorePort(Protocol):
    """Typed persistence port for market structure primitives and savepoint isolation."""

    def isolated_savepoint(self, tx: Optional[object] = None) -> AsyncContextManager[None]:
        """Enter an isolated savepoint / nested transaction scope on `tx`."""
        ...

    async def prune_old_data(
        self,
        symbol: str,
        timeframe: str,
        cutoff: datetime,
        *,
        tx: Optional[object] = None,
    ) -> None:
        """Delete expired swing points and liquidity zones older than `cutoff`."""
        ...

    async def load_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int = 500,
        tx: Optional[object] = None,
    ) -> Optional[pd.DataFrame]:
        """Load recent OHLCV bars chronologically as a DataFrame."""
        ...

    async def fetch_unfilled_fvgs(
        self,
        symbol: str,
        timeframe: str,
        *,
        tx: Optional[object] = None,
    ) -> list[FVGData]:
        """Fetch existing unfilled Fair Value Gaps as detached domain DTOs."""
        ...

    async def fetch_unmitigated_order_blocks(
        self,
        symbol: str,
        timeframe: str,
        *,
        tx: Optional[object] = None,
    ) -> list[OrderBlockData]:
        """Fetch existing unmitigated Order Blocks as detached domain DTOs."""
        ...

    async def save_swings(
        self,
        symbol: str,
        timeframe: str,
        highs: pd.DataFrame,
        lows: pd.DataFrame,
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        """Replace stored swing points for `(symbol, timeframe)`."""
        ...

    async def save_sr_zones(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[Mapping[str, object]],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        """Replace stored Support/Resistance zones for `(symbol, timeframe)`."""
        ...

    async def save_liquidity(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[LiquidityZoneData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        """Replace stored liquidity zones for `(symbol, timeframe)`."""
        ...

    async def save_fvg(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[FVGData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        """Upsert Fair Value Gaps with age and distance pruning."""
        ...

    async def save_order_blocks(
        self,
        symbol: str,
        timeframe: str,
        blocks: Sequence[OrderBlockData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        """Upsert Order Blocks with mitigation pruning."""
        ...

    async def save_structure_breaks(
        self,
        symbol: str,
        timeframe: str,
        breaks: Sequence[StructureBreakData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        """Replace BOS/CHoCH structure breaks for `(symbol, timeframe)`."""
        ...

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        """Commit active transaction handle if present."""
        ...

    async def rollback_tx(self, tx: Optional[object] = None) -> None:
        """Rollback active transaction handle if present."""
        ...

    async def get_structure_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> dict[str, object]:
        """Load compact point-in-time market structure snapshot."""
        ...


@runtime_checkable
class TechnicalIndicatorStorePort(Protocol):
    """Typed persistence port for technical indicators and batch delta checks."""

    def isolated_savepoint(self, tx: Optional[object] = None) -> AsyncContextManager[None]:
        """Enter an isolated savepoint / nested transaction scope on `tx`."""
        ...

    async def fetch_latest_timestamps(
        self,
        symbols: Sequence[str],
        timeframes: Sequence[str],
        *,
        tx: Optional[object] = None,
    ) -> tuple[dict[tuple[str, str], datetime], dict[tuple[str, str], datetime]]:
        """Batch fetch latest OHLCV and indicator timestamps per `(symbol, timeframe)`."""
        ...

    async def load_ohlcv_raw(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int,
        cutoff: datetime,
        tx: Optional[object] = None,
    ) -> Optional[pd.DataFrame]:
        """Load raw chronological OHLCV bars from persistence up to `cutoff`."""
        ...

    async def save_indicators(
        self,
        symbol: str,
        timeframe: str,
        clean_indicators: Mapping[datetime, Sequence[Mapping[str, object]]],
        *,
        tx: Optional[object] = None,
    ) -> int:
        """Incrementally upsert normalized indicator rows."""
        ...

    async def save_order_flow_snapshot(
        self,
        symbol: str,
        timeframe: str,
        payload_json: str,
        timestamp: datetime,
        *,
        tx: Optional[object] = None,
    ) -> None:
        """Persist serialized ORDER_FLOW_SNAPSHOT indicator row."""
        ...

    async def get_latest_indicator(
        self,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        *,
        cutoff: datetime,
        tx: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        """Fetch latest stored indicator row at or before `cutoff`."""
        ...

    async def get_indicator_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        series_depth: int = 15,
        cutoff: datetime,
        tx: Optional[object] = None,
    ) -> dict[str, object]:
        """Fetch multi-bar indicator snapshot with deltas and series arrays."""
        ...

    async def rollback_and_expunge(self, tx: Optional[object] = None) -> None:
        """Rollback and expunge dirty ORM state on `tx`."""
        ...

    async def expunge_tx(self, tx: Optional[object] = None) -> None:
        """Expunge cached ORM state on `tx` to bound memory growth."""
        ...


__all__ = [
    "MarketStructureStorePort",
    "TechnicalIndicatorStorePort",
]
