# ==============================================================================
# File: domain/ports/calibration_validation_store_port.py
# ==============================================================================

"""
Domain port for calibration and data freshness/temporal validation persistence.

Encapsulates all ORM queries and system-config writes required by
`monika.application.calibration.*` and `monika.application.validation.*`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class CdsTradeOutcomeRecord:
    """Closed trade outcome paired with analysis CDS score for threshold calibration."""

    cds_score: float
    pnl_pct: Optional[float] = None
    exit_reason: Optional[str] = None


@dataclass(frozen=True)
class ConfidenceOutcomeRecord:
    """Closed trade outcome paired with analysis confidence and regime."""

    confidence: float
    exit_reason: str
    market_regime: str = ""
    pnl_pct: Optional[float] = None


@dataclass(frozen=True)
class ResolvedPrescreenSkipRecord:
    """Resolved prescreen skip decision paired with 4h forward price."""

    symbol: str
    reason: str
    price_at_check: Optional[float]
    price_4h_after: float


@dataclass(frozen=True)
class FreshnessChainTimestamps:
    """Latest timestamps across OHLCV, COT, fundamental brief, and VIX tables."""

    h4_ohlcv: Optional[datetime] = None
    cot: Optional[date | datetime] = None
    fundamental_brief: Optional[datetime] = None
    vix: Optional[date | datetime] = None


@dataclass(frozen=True)
class MacroFreshnessTimestamps:
    """Latest timestamps across news, calendar, and macro data tables."""

    latest_news: Optional[datetime] = None
    latest_calendar: Optional[datetime] = None
    latest_vix: Optional[date | datetime] = None
    latest_yield: Optional[date | datetime] = None
    latest_dxy: Optional[date | datetime] = None
    latest_cot: Optional[date | datetime] = None
    latest_fedwatch: Optional[datetime] = None


@runtime_checkable
class CalibrationValidationStorePort(Protocol):
    """Strictly typed persistence port for calibration and data validation workflows."""

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        """Fetch raw string value for `key` from SystemConfig, or None if missing."""
        ...

    async def upsert_system_config_value(
        self,
        key: str,
        value: str,
        *,
        tx: object,
        commit: bool = False,
    ) -> None:
        """Insert or update `key` in SystemConfig on `tx`."""
        ...

    async def bump_float_system_config(
        self,
        key: str,
        *,
        default_value: float,
        delta: float,
        max_value: float,
        tx: object,
    ) -> tuple[float, float]:
        """Read float config `key`, bump by `delta` capped at `max_value`, persist, and return `(old, new)`."""
        ...

    async def commit_tx(self, tx: object) -> None:
        """Commit the active transaction handle `tx`."""
        ...

    async def list_cds_calibration_outcomes(
        self,
        *,
        since: datetime,
        as_of: datetime,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[CdsTradeOutcomeRecord]:
        """Fetch closed market-outcome trades with non-null analysis CDS scores in `[since, as_of]`."""
        ...

    async def list_confidence_calibration_outcomes(
        self,
        *,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[ConfidenceOutcomeRecord]:
        """Fetch closed TP/SL paper trades joined with non-null analysis confidence values."""
        ...

    async def resolve_pending_prescreen_logs(
        self,
        *,
        cutoff: datetime,
        limit: int = 200,
        tx: object,
    ) -> int:
        """Resolve pending prescreen logs older than `cutoff` using +4h H4 OHLCV bars."""
        ...

    async def list_resolved_prescreen_skips(
        self,
        *,
        limit: int = 300,
        tx: object,
    ) -> list[ResolvedPrescreenSkipRecord]:
        """Fetch recent resolved prescreen skip entries with non-null forward prices."""
        ...

    async def get_symbol_atr_pct(self, symbol: str, *, tx: object) -> float:
        """Return latest H4 ATR as percentage of close price (or empirical 14-bar fallback / 0.5)."""
        ...

    async def get_temporal_freshness_chain_timestamps(
        self,
        symbol: str,
        *,
        as_of: datetime,
        tx: object,
    ) -> FreshnessChainTimestamps:
        """Fetch savepoint-isolated latest timestamps across H4 OHLCV, COT, brief, and VIX."""
        ...

    async def get_latest_ohlcv_timestamp(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: datetime,
        use_canonical: bool = True,
        tx: object,
    ) -> Optional[datetime]:
        """Return latest OHLCV timestamp <= `as_of` for `(symbol, timeframe)`."""
        ...

    async def get_latest_indicator_timestamp(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: datetime,
        tx: object,
    ) -> Optional[datetime]:
        """Return latest TechnicalIndicator timestamp <= `as_of` for `(symbol, timeframe)`."""
        ...

    async def get_macro_freshness_timestamps(
        self,
        *,
        as_of: datetime,
        eod_cutoff: date,
        tx: object,
    ) -> MacroFreshnessTimestamps:
        """Return latest timestamps across news, economic calendar, VIX, yield, DXY, COT, and FedWatch."""
        ...


__all__ = [
    "CalibrationValidationStorePort",
    "CdsTradeOutcomeRecord",
    "ConfidenceOutcomeRecord",
    "FreshnessChainTimestamps",
    "MacroFreshnessTimestamps",
    "ResolvedPrescreenSkipRecord",
]
