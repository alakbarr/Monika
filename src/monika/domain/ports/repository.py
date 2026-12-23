# ==============================================================================
# File: domain/ports/repository.py
# ==============================================================================

"""
Domain Repository Ports & Protocols.

Defines pure abstract interfaces for database persistence operations,
strictly isolated from concrete database frameworks, ORMs, and sessions
(Clean Architecture Dependency Inversion Principle).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity
from monika.domain.entities.trade_trigger import TradeTriggerEntity
from monika.domain.ports.daily_heat_port import DailyNewEntryHeatPort
from monika.domain.ports.risk_ports import RiskDataProviderProtocol


@runtime_checkable
class PositionRepositoryPort(Protocol):
    """Pure domain protocol for Position and Order persistence."""

    async def get_open_positions(
        self,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> Sequence[PositionEntity]:
        """Fetch all currently open positions as domain entities."""
        ...

    async def count_open_positions(self) -> int:
        """Count the total number of open positions."""
        ...

    async def get_by_ticket(self, ticket: int, open_only: bool = False) -> Optional[PositionEntity]:
        """Fetch a position by its MT5 ticket number as domain entity."""
        ...

    async def get_by_id(self, position_id: int) -> Optional[PositionEntity]:
        """Fetch a position by primary key ID as domain entity."""
        ...

    async def get_by_tickets(self, tickets: Sequence[int], open_only: bool = True) -> Sequence[PositionEntity]:
        """Fetch positions matching a list of tickets as domain entities."""
        ...

    async def get_recent_positions(
        self,
        limit: int = 50,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Sequence[PositionEntity]:
        """Fetch most recent positions as domain entities."""
        ...

    async def create_position(
        self,
        symbol: str,
        direction: str,
        volume: float,
        entry_price: float,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        mt5_ticket: Optional[int] = None,
        is_paper: bool = True,
        order_id: Optional[str] = None,
        analysis_id: Optional[int] = None,
        pair_group_id: Optional[str] = None,
        source_strategy_id: Optional[str] = None,
        decision_source: Optional[str] = None,
        trailing_override_json: Optional[str] = None,
    ) -> PositionEntity:
        """Create, persist, and return a new trading position domain entity."""
        ...

    async def close_position(
        self,
        ticket: int,
        pnl: Optional[float] = None,
        closed_at: Optional[datetime] = None,
    ) -> Optional[PositionEntity]:
        """Close an existing position by MT5 ticket and return domain entity."""
        ...

    async def update_volume(
        self,
        ticket: int,
        volume: float,
        status: Optional[str] = None,
    ) -> Optional[PositionEntity]:
        """Update volume and optionally status of a position by MT5 ticket."""
        ...

    async def update_sl_tp(
        self,
        ticket: int,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
    ) -> Optional[PositionEntity]:
        """Update SL and/or TP of an open position by MT5 ticket."""
        ...

    async def update_trailing_override(
        self,
        ticket: int,
        override_json: Optional[str],
    ) -> Optional[PositionEntity]:
        """Update trailing override JSON for a position by MT5 ticket."""
        ...

    async def apply_bulk_breakeven(
        self,
        symbol: Optional[str] = None,
    ) -> int:
        """Update Stop Loss to entry price for all open positions matching symbol."""
        ...

    async def get_recent_order_logs(
        self,
        limit: int = 50,
        action: Optional[str] = None,
    ) -> Sequence[Any]:
        """Fetch latest raw broker order audit logs."""
        ...

    async def get_closed_positions(
        self,
        limit: int = 50,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> Sequence[PositionEntity]:
        """Fetch recently closed positions as domain entities."""
        ...

    async def get_active_orders(
        self,
        symbol: Optional[str] = None,
        limit: int = 50,
    ) -> Sequence[OrderEntity]:
        """Fetch pending or in-flight orders as domain entities."""
        ...

    async def get_portfolio_metrics(
        self,
        is_paper: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Calculate high-level portfolio performance metrics."""
        ...

    async def get_recent_executed_analysis_ids(self, limit: int = 500) -> Sequence[int]:
        """Fetch recent executed asset analysis IDs from positions."""
        ...

    async def get_recent_order_executed_analysis_ids(self, limit: int = 500) -> Sequence[int]:
        """Fetch recent executed asset analysis IDs from orders."""
        ...


@runtime_checkable
class TradeProposalRepositoryPort(Protocol):
    """Pure domain protocol for TradeTrigger and Signal persistence."""

    async def get_trigger_by_id(self, trigger_id: int) -> Optional[TradeTriggerEntity]:
        """Fetch a conditional trade trigger by ID as domain entity."""
        ...

    async def get_recent_triggers(
        self,
        limit: int = 50,
        status: Optional[str] = None,
    ) -> Sequence[TradeTriggerEntity]:
        """Fetch recent trade triggers ordered by creation time as domain entities."""
        ...

    async def create_trigger(
        self,
        trigger_type: str,
        condition_json: str,
        asset_analysis_id: Optional[int] = None,
        status: str = "pending",
    ) -> TradeTriggerEntity:
        """Create, persist, and return a new conditional trade trigger domain entity."""
        ...

    async def update_trigger_status(
        self,
        trigger_id: int,
        status: str,
        fired_at: Optional[datetime] = None,
    ) -> Optional[TradeTriggerEntity]:
        """Update trigger lifecycle status and return domain entity."""
        ...

    async def get_recent_signals(self, limit: int = 50) -> Sequence[Any]:
        """Fetch latest execution signals."""
        ...

    async def get_recent_executed_analysis_ids(self, limit: int = 500) -> Sequence[int]:
        """Fetch recent executed asset analysis IDs from signals."""
        ...


@runtime_checkable
class ActivityLogRepositoryPort(Protocol):
    """Pure domain protocol for ActivityLog audit logging."""

    async def log_activity(
        self,
        category: str,
        description: str,
        actor: str = "system",
        related_id: Optional[int] = None,
    ) -> Any:
        """Create and persist an activity log entry."""
        ...

    async def get_recent(
        self,
        limit: int = 100,
        offset: int = 0,
        category: Optional[str] = None,
        actor: Optional[str] = None,
    ) -> Sequence[Any]:
        """Fetch latest activity log records with optional filtering."""
        ...

    async def count_by_category(self, category: str) -> int:
        """Count total log entries in a given category."""
        ...


@runtime_checkable
class SystemConfigRepositoryPort(Protocol):
    """Pure domain protocol for runtime SystemConfig persistence."""

    async def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Fetch raw string configuration value by key."""
        ...

    async def get_bool(self, key: str, default: bool = False) -> bool:
        """Fetch configuration value parsed as boolean."""
        ...

    async def set(self, key: str, value: str, description: Optional[str] = None) -> Any:
        """Upsert a configuration entry atomically."""
        ...

    async def get_all(self) -> Sequence[Any]:
        """Fetch all configuration entries."""
        ...

    async def is_kill_switch_active(self) -> bool:
        """Check whether the global emergency kill switch is engaged."""
        ...

    async def set_kill_switch(self, active: bool) -> None:
        """Engage or disengage the global emergency kill switch."""
        ...

    async def is_system_paused(self) -> bool:
        """Check whether trading operations are temporarily paused."""
        ...

    async def set_system_paused(self, paused: bool) -> None:
        """Pause or unpause trading operations."""
        ...

    async def get_risk_override(self) -> Optional[str]:
        """Fetch active risk override payload if configured."""
        ...

    async def set_risk_override(self, override_json: Optional[str]) -> None:
        """Set or clear dynamic risk parameter override."""
        ...


@runtime_checkable
class RiskRepositoryPort(RiskDataProviderProtocol, DailyNewEntryHeatPort, Protocol):
    """Pure domain protocol for Risk state and metric persistence."""

    async def get_open_exposure_positions(
        self,
        is_paper: Optional[bool] = None,
        exclude_order_id: Optional[Any] = None,
        session: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Return open exposure records combining Position, PaperTradeRecord, and in-flight Orders."""
        ...

    async def get_pause_and_kill_status(
        self,
        today_start: datetime,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Return SystemConfig pause/kill flags and latest RiskState row since today_start."""
        ...

    async def record_auto_unpause(
        self,
        risk_state_id: Optional[int] = None,
        clear_manual_pause_cfg: bool = False,
        clear_trading_paused_cfg: bool = False,
        session: Any | None = None,
    ) -> None:
        """Persist expiration cleanup for timed trading pauses outside RiskGate.evaluate()."""
        ...

    async def set_trading_paused(
        self,
        paused: bool,
        reason: Optional[str] = None,
        duration_hours: Optional[float] = None,
        today_start: Optional[datetime] = None,
        clear_keys: tuple[str, ...] = (),
        session: Any | None = None,
    ) -> None:
        """Persist manual pause or resume state across RiskState and SystemConfig."""
        ...

    async def count_daily_positions_and_paper_trades(
        self,
        today_start: datetime,
        today_end: datetime,
        session: Any | None = None,
        track: str | None = None,
    ) -> tuple[int, int]:
        """Return (live_positions_today, filled_paper_trades_today); ``track`` scopes to quant/ai."""
        ...

    async def get_active_exposure_snapshot(
        self,
        symbol: str,
        is_paper: Optional[bool] = None,
        pair_group_id: Optional[str] = None,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Return counts and row metadata for active pending orders, open paper trades, and open positions."""
        ...

    async def get_latest_stop_loss_hit(
        self,
        symbol: str,
        cutoff: datetime,
        as_of: Optional[datetime] = None,
        is_paper: Optional[bool] = None,
        source_strategy_id: Optional[str] = None,
        session: Any | None = None,
    ) -> Optional[datetime]:
        """Return most recent closed_at timestamp of an sl_hit outcome after cutoff."""
        ...

    async def count_recent_closed_losses(
        self,
        symbol: str,
        cutoff: datetime,
        max_consecutive: int,
        source_strategy_id: Optional[str] = None,
        as_of: Optional[datetime] = None,
        session: Any | None = None,
    ) -> int:
        """Count leading consecutive realized losses or sl_hit outcomes for symbol/slot."""
        ...

    async def get_macro_regime_inputs(
        self,
        eod_cutoff: datetime,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Return latest DXY close, real 10Y yield, and nominal 10Y yield up to eod_cutoff."""
        ...

    async def get_latest_vpin(
        self,
        symbol: str,
        as_of: Optional[datetime] = None,
        session: Any | None = None,
    ) -> Optional[float]:
        """Return latest finite VPIN value from ORDER_FLOW_SNAPSHOT TechnicalIndicator."""
        ...

    async def get_daily_ohlcv_volumes(
        self,
        symbol: str,
        since: datetime,
        limit: int = 20,
        as_of: Optional[datetime] = None,
        session: Any | None = None,
    ) -> list[float]:
        """Return recent daily OHLCV volumes for ADV liquidity validation."""
        ...

    async def get_economic_calendar_status(
        self,
        currencies: list[str],
        now: datetime,
        window_minutes: int,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Return calendar freshness metadata, user blacklists, and events inside check window."""
        ...

    async def get_paper_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Return closed weekly/daily paper trade records and open paper positions with prices/anchors."""
        ...

    async def get_live_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Return closed weekly live TradeOutcomes and current trading-day RiskState."""
        ...

    async def get_analysis_factor_slot(
        self,
        analysis_id: int,
        session: Any | None = None,
    ) -> tuple[Optional[str], Optional[str]]:
        """Return (source_strategy_id, decision_source) for an AssetAnalysis row."""
        ...

    async def get_open_positions_detailed(
        self,
        is_paper: Optional[bool] = None,
        session: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Return detailed open Position/PaperTradeRecord dictionaries for portfolio heat & factor checks."""
        ...

    async def get_active_other_symbols(
        self,
        exclude_symbol: str,
        is_paper: Optional[bool] = None,
        session: Any | None = None,
    ) -> list[str]:
        """Return distinct open Position symbols excluding exclude_symbol."""
        ...

    async def get_series_points(
        self,
        symbol: str,
        timeframe: str = "H1",
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: Optional[int] = None,
        descending: bool = False,
        series_kind: str = "ohlcv",
        session: Any | None = None,
    ) -> list[tuple[datetime, float]]:
        """Return (timestamp, value) series points from OHLCV, DXYData, or TreasuryYield."""
        ...

    async def get_risk_gate_read_snapshot(
        self,
        today_start: datetime,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Return latest RiskState and open position count for dashboard/status reads."""
        ...

    async def record_risk_verdict_log(
        self,
        order_log_payload: dict[str, Any],
        session: Any | None = None,
    ) -> None:
        """Persist a RiskGate decision audit entry to OrderLog."""
        ...

    async def apply_risk_state_pnl_delta(
        self,
        pnl_delta: float,
        equity: Optional[float],
        max_daily_drawdown_pct: float,
        today_start: datetime,
        session: Any | None = None,
    ) -> dict[str, Any]:
        """Atomically update daily RiskState PnL/drawdown and return pause decision metadata."""
        ...

    async def get_and_clear_risk_override(
        self,
        session: Any | None = None,
    ) -> Optional[dict[str, Any]]:
        """Consume and delete one-shot risk_override from SystemConfig if present."""
        ...

    async def get_latest_vix_record(
        self,
        as_of: Optional[datetime] = None,
        session: Any | None = None,
    ) -> Optional[dict[str, Any]]:
        """Return latest VIX close and timestamp on or before as_of."""
        ...

    async def count_open_positions(
        self,
        is_paper: Optional[bool] = None,
        session: Any | None = None,
    ) -> int:
        """Count currently open Position rows optionally scoped by is_paper."""
        ...


@runtime_checkable
class AnalysisRepositoryPort(Protocol):
    """Pure domain protocol for Analysis and deduplication queries."""

    async def get_recent_executed_analysis_ids(self, limit: int = 500) -> Sequence[int]:
        """Fetch recent executed asset analysis IDs."""
        ...

    async def get_by_id(self, analysis_id: int) -> Optional[Any]:
        """Fetch an analysis record by ID."""
        ...


@runtime_checkable
class PaperTradeRepositoryPort(Protocol):
    """Pure domain protocol for PaperTradeRecord persistence."""

    async def get_open_records(self, symbol: Optional[str] = None) -> Sequence[Any]:
        """Fetch active open paper trade records."""
        ...

    async def get_by_id(self, record_id: int) -> Optional[Any]:
        """Fetch a paper trade record by primary key ID."""
        ...

    async def create_record(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        risk_pct: float = 0.75,
        analysis_id: Optional[int] = None,
        stated_entry_price: Optional[float] = None,
        requested_lot: Optional[float] = None,
        slippage_applied: float = 0.0,
    ) -> Any:
        """Create and persist a new simulated paper trade record."""
        ...

    async def close_record(
        self,
        record_id: int,
        exit_price: float,
        pnl_pct: float,
        exit_reason: str = "manual",
    ) -> Optional[Any]:
        """Close an existing paper trade record."""
        ...


@runtime_checkable
class MarketDataRepositoryPort(Protocol):
    """Pure domain protocol for historical price bars and macroeconomic rates."""

    async def get_recent_bars(
        self, symbol: str, timeframe: str = "H1", limit: int = 100, as_of: Optional[datetime] = None
    ) -> Sequence[Any]:
        """Fetch historical OHLCV price bars."""
        ...

    async def get_latest_vix(self, as_of: Optional[datetime] = None) -> Optional[float]:
        """Fetch latest available VIX index level."""
        ...

    async def get_latest_dxy(self, as_of: Optional[datetime] = None) -> Optional[float]:
        """Fetch latest available DXY index close."""
        ...

    async def get_latest_yield(self, tenor: str = "10Y", as_of: Optional[datetime] = None) -> Optional[float]:
        """Fetch latest treasury yield percent."""
        ...


@runtime_checkable
class UserPreferenceRepositoryPort(Protocol):
    """Pure domain protocol for user preferences and chart workspace persistence."""

    async def get_preference(
        self,
        category: str,
        key: str,
        user_id: str = "default",
    ) -> Optional[dict[str, Any]]:
        """Fetch a specific preference by category and key."""
        ...

    async def set_preference(
        self,
        category: str,
        key: str,
        value: dict[str, Any],
        user_id: str = "default",
    ) -> dict[str, Any]:
        """Save or update a preference for a category and key."""
        ...

    async def delete_preference(
        self,
        category: str,
        key: str,
        user_id: str = "default",
    ) -> bool:
        """Delete or deactivate a preference."""
        ...

    async def list_preferences(
        self,
        category: str,
        user_id: str = "default",
    ) -> dict[str, dict[str, Any]]:
        """List all active preferences within a category."""
        ...

    async def resolve_chart_workspace_config(
        self,
        symbol: Optional[str] = None,
        user_id: str = "default",
    ) -> dict[str, Any]:
        """Resolve effective chart workspace configuration for symbol or fallback to global."""
        ...

    async def get_chart_workspace_bundle(
        self,
        user_id: str = "default",
    ) -> dict[str, Any]:
        """Return global config and all symbol override configs as a bundle."""
        ...
