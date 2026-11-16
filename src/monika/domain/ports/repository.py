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
from typing import Any, Dict, List, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity
from monika.domain.entities.trade_trigger import TradeTriggerEntity
from monika.domain.risk.ports import RiskDataProviderProtocol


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
        is_paper: bool = False,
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
class RiskRepositoryPort(RiskDataProviderProtocol, Protocol):
    """Pure domain protocol for Risk state and metric persistence."""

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
