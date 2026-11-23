# ==============================================================================
# File: domain/ports/scheduler_cycle_store_port.py
# ==============================================================================

"""Domain Port for CycleScheduler & GraphCycleScheduler persistence operations."""

from __future__ import annotations

from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, runtime_checkable


@runtime_checkable
class SchedulerCycleStorePort(Protocol):
    """Typed persistence port for analysis cycle schedulers and background reports."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        """Open a transactional context manager."""
        ...

    async def commit_tx(self, *, tx: object) -> None:
        """Commit pending mutations on `tx`."""
        ...

    def add_activity_log(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: object,
    ) -> None:
        """Stage an ActivityLog record on `tx`."""
        ...

    async def is_budget_paused(
        self,
        *,
        settings: Mapping[str, object],
        force_recheck: bool = True,
        tx: object,
    ) -> bool:
        """Return True when paid LLM budget pause is active."""
        ...

    async def get_rolling_7day_cost(self, *, tx: object) -> dict[str, object]:
        """Return rolling 7-day LLM spend and monthly projection."""
        ...

    async def log_cycle_cost(
        self,
        *,
        stage1_in: int,
        stage1_out: int,
        stage2_in: int,
        stage2_out: int,
        settings: Mapping[str, object],
        cycle_id: Optional[str],
        tx: object,
    ) -> float:
        """Persist cycle LLM token cost and return computed USD cost."""
        ...

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None:
        """Emit an immutable trading event on `tx`."""
        ...

    async def get_system_config_row(self, *, key: str, tx: object) -> Optional[object]:
        """Fetch a mutable SystemConfig record by key."""
        ...

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        """Fetch a SystemConfig string value by key."""
        ...

    async def upsert_system_config(
        self,
        *,
        key: str,
        value: str,
        tx: object,
        commit: bool = True,
    ) -> None:
        """Insert or update a SystemConfig key-value entry."""
        ...

    async def list_system_configs_by_prefix(self, *, prefix: str, tx: object) -> list[object]:
        """List SystemConfig rows whose key starts with `prefix`."""
        ...

    async def list_system_config_keys_like(self, *, pattern: str, tx: object) -> list[str]:
        """List SystemConfig keys matching SQL LIKE `pattern`."""
        ...

    async def list_closed_paper_trades(
        self,
        *,
        symbol: Optional[str] = None,
        exit_reasons: Optional[list[str]] = None,
        since: Optional[datetime] = None,
        limit: Optional[int] = None,
        order_desc: bool = False,
        tx: object,
    ) -> list[object]:
        """List closed PaperTradeRecord rows with optional filters."""
        ...

    async def get_latest_vix(self, *, tx: object) -> Optional[object]:
        """Fetch the most recent VIXData record."""
        ...

    async def get_latest_indicator(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        tx: object,
    ) -> Optional[object]:
        """Fetch the latest TechnicalIndicator row for a symbol/timeframe/name."""
        ...

    async def list_open_positions(
        self,
        *,
        is_paper: Optional[bool] = None,
        tx: object,
    ) -> list[object]:
        """List currently open positions with optional paper-mode filter."""
        ...

    async def list_trade_outcomes_since(self, *, since: datetime, tx: object) -> list[object]:
        """List TradeOutcome rows closed on or after `since`."""
        ...

    async def list_high_impact_events(
        self,
        *,
        start: datetime,
        end: datetime,
        tx: object,
    ) -> list[object]:
        """List high-impact EconomicCalendar rows within `[start, end]`."""
        ...

    async def list_cycle_performances(
        self,
        *,
        since: datetime,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]:
        """List CyclePerformance rows recorded on or after `since`."""
        ...

    def add_cycle_performance(self, *, record: Mapping[str, object], tx: object) -> None:
        """Stage a new CyclePerformance row on `tx`."""
        ...

    async def list_recent_actionable_analyses(self, *, limit: int = 3, tx: object) -> list[object]:
        """List recent buy/sell AssetAnalysis rows ordered newest first."""
        ...

    async def has_recent_actionable_analysis(self, *, since: datetime, tx: object) -> bool:
        """Return True if any buy/sell AssetAnalysis exists since `since`."""
        ...

    async def count_price_bars_since(self, *, timeframe: str, since: datetime, tx: object) -> int:
        """Count PriceOHLCV rows for `timeframe` on or after `since`."""
        ...

    async def list_pending_ground_truth_analyses(self, *, cutoff: datetime, tx: object) -> list[object]:
        """List buy/sell analyses older than `cutoff` missing 4h/24h ground truth."""
        ...

    async def list_price_bars_in_window(
        self,
        *,
        symbol: str,
        timeframes: list[str],
        start: datetime,
        end: datetime,
        tx: object,
    ) -> list[object]:
        """List PriceOHLCV bars for `symbol` and `timeframes` within `[start, end]`."""
        ...

    async def list_closed_papers_with_missing_ground_truth(
        self,
        *,
        tx: object,
    ) -> list[tuple[object, object]]:
        """List `(paper, analysis)` pairs for closed SL/TP paper trades lacking entry price."""
        ...

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[object]:
        """Fetch the most recent FundamentalBrief row."""
        ...

    async def create_database_backup(self, *, settings: Mapping[str, object]) -> dict[str, object]:
        """Execute a database backup and return raw result payload."""
        ...

    async def cleanup_old_records(self, *, settings: Mapping[str, object], tx: object) -> None:
        """Run database data retention cleanup on `tx`."""
        ...

    async def run_post_cleanup_maintenance(self) -> None:
        """Run autocommit post-cleanup maintenance."""
        ...

    async def list_active_user_intel_for_cleanup(
        self,
        *,
        now: datetime,
        tx: object,
    ) -> tuple[list[object], list[object]]:
        """Return `(next_cycle_only_rows, expired_rows)` for active UserMarketIntel cleanup."""
        ...


__all__ = ["SchedulerCycleStorePort"]
