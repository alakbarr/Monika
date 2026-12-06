# ==============================================================================
# File: domain/ports/tool_trade_intel_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for Trade Intelligence, Position, Analytical Query,
Database Inspection, Behavioral Alert, and Spill Reader Tools (PR R3.4 Slice C).
"""

from __future__ import annotations

from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class ToolTradeIntelStorePort(Protocol):
    """Typed store port backing trade intelligence, position, DB inspection, and spill tools."""

    # ------------------------------------------------------------------
    # Transaction lifecycle
    # ------------------------------------------------------------------
    def open_tx(self) -> AsyncContextManager[object]:
        """Open a managed async persistence transaction context."""
        ...

    async def commit_tx(self, *, tx: object) -> None:
        """Commit the active persistence transaction."""
        ...

    # ------------------------------------------------------------------
    # Behavioral alerts & activity audit
    # ------------------------------------------------------------------
    async def create_behavioral_quarantine_preference(
        self,
        *,
        tx: object,
        user_id: str,
        category: str,
        key: str,
        value_json: str,
        created_at: datetime,
    ) -> None:
        """Persist a behavioral quarantine preference record and safely commit."""
        ...

    async def log_activity(
        self,
        *,
        tx: object,
        category: str,
        description: str,
        actor: str,
        timestamp: datetime,
        commit: bool = True,
    ) -> None:
        """Record an activity log entry inside `tx`."""
        ...

    async def list_activity_logs(
        self,
        *,
        tx: object,
        limit: int = 10,
        categories: Optional[Sequence[str]] = None,
        search: Optional[str] = None,
    ) -> list[object]:
        """List recent activity log records with optional category and substring filters."""
        ...

    # ------------------------------------------------------------------
    # Positions, paper trades, orders & price lookups
    # ------------------------------------------------------------------
    async def list_open_positions(
        self,
        *,
        tx: object,
        broker_ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> list[object]:
        """Return open positions optionally filtered by broker ticket, symbol, and paper flag."""
        ...

    async def list_pending_paper_orders(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
    ) -> list[dict[str, object]]:
        """Return pending paper orders and triggers persisted in the store."""
        ...

    async def list_open_paper_trades(self, *, tx: object) -> list[object]:
        """Return all currently open paper trade records."""
        ...

    async def get_latest_price_close(self, *, tx: object, symbol: str) -> Optional[float]:
        """Return the latest stored OHLCV close price for `symbol`, if any."""
        ...

    async def get_closed_paper_pnl_pct_sum(self, *, tx: object) -> Optional[float]:
        """Return cumulative PnL percentage across all closed paper trades."""
        ...

    async def list_order_slippage_samples(
        self,
        *,
        tx: object,
        symbol: str,
        cutoff: datetime,
    ) -> list[float]:
        """Return non-null order slippage samples (in pips) for `symbol` since `cutoff`."""
        ...

    async def cancel_stale_paper_orders(
        self,
        *,
        tx: object,
        cutoff: datetime,
    ) -> list[object]:
        """Mark pending paper orders created on or before `cutoff` as cancelled."""
        ...

    async def close_open_positions_batch(
        self,
        *,
        tx: object,
        filter_type: str,
        closed_at: datetime,
        is_paper: Optional[bool] = None,
    ) -> int:
        """Close open positions matching `filter_type` ('profit', 'loss', 'all', 'any') and optional `is_paper`."""
        ...

    async def list_paper_trade_history(
        self,
        *,
        tx: object,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        opened_since: Optional[datetime] = None,
        limit: int = 10,
    ) -> list[object]:
        """List paper trade history ordered by `opened_at` descending."""
        ...

    async def list_position_history(
        self,
        *,
        tx: object,
        status: Optional[str] = None,
        is_paper: Optional[bool] = None,
        symbol: Optional[str] = None,
        opened_since: Optional[datetime] = None,
        closed_since: Optional[datetime] = None,
        order_by_closed: bool = False,
        limit: Optional[int] = None,
    ) -> list[object]:
        """List position history with flexible status, paper flag, symbol, and time filters."""
        ...

    async def list_closed_paper_trades(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[object]:
        """List closed paper trade records ordered by `closed_at` descending when limited."""
        ...

    async def get_latest_paper_trade(self, *, tx: object) -> Optional[object]:
        """Return the most recently created paper trade record."""
        ...

    async def get_paper_trade_by_id(self, *, tx: object, trade_id: int) -> Optional[object]:
        """Return a paper trade record by primary key ID."""
        ...

    async def get_position_by_id_or_ticket(
        self,
        *,
        tx: object,
        trade_id: int,
        is_paper: Optional[bool] = None,
    ) -> Optional[object]:
        """Return a position matching primary key ID or broker ticket."""
        ...

    async def aggregate_closed_position_pnl(
        self,
        *,
        tx: object,
        is_paper: bool,
        closed_since: datetime,
    ) -> tuple[float, int, int]:
        """Return `(total_pnl, total_trades, win_trades)` for closed positions since `closed_since`."""
        ...

    async def count_unreconciled_closed_positions(
        self,
        *,
        tx: object,
        is_paper: bool,
        closed_since: datetime,
    ) -> int:
        """Return count of closed positions missing verified PnL since `closed_since`."""
        ...

    async def list_trade_outcomes_by_position_ids(
        self,
        *,
        tx: object,
        position_ids: Sequence[int],
    ) -> list[object]:
        """Return TradeOutcome records matching any of `position_ids`."""
        ...

    async def list_paper_positions_by_analysis_ids(
        self,
        *,
        tx: object,
        analysis_ids: Sequence[int],
    ) -> list[object]:
        """Return paper Position records matching any of `analysis_ids`."""
        ...

    async def list_forward_ohlcv_bars(
        self,
        *,
        tx: object,
        symbol: str,
        timeframe: str,
        after_ts: datetime,
        limit: int = 24,
    ) -> list[object]:
        """Return ascending OHLCV bars strictly after `after_ts` for decision quality evaluation."""
        ...

    # ------------------------------------------------------------------
    # Analytical queries & order logs
    # ------------------------------------------------------------------
    async def list_closed_trade_outcomes(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> list[object]:
        """List closed trade outcome records on or after `cutoff`."""
        ...

    async def list_closed_positions_since(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = False,
    ) -> list[object]:
        """List closed position records with non-null `closed_at >= cutoff`."""
        ...

    async def list_order_logs_since(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> list[object]:
        """List order log records on or after `cutoff`, newest first."""
        ...

    async def list_rejected_order_logs(
        self,
        *,
        tx: object,
        cutoff: datetime,
        limit: int,
        symbol: Optional[str] = None,
    ) -> list[object]:
        """List rejected/failed order log records since `cutoff`, newest first."""
        ...

    # ------------------------------------------------------------------
    # Market intelligence, chronicles, debates, analyses & triggers
    # ------------------------------------------------------------------
    async def create_market_intelligence(
        self,
        *,
        tx: object,
        telegram_user_id: str,
        intel_type: str,
        title: str,
        summary: str,
        full_content: Optional[str],
        affected_symbols: str,
        directive: str,
        target_cycle: str,
        created_at: datetime,
        expires_at: datetime,
        metadata_json: Optional[str],
        chronicle_entry: Optional[Mapping[str, object]],
        activity_description: str,
    ) -> object:
        """Persist a market intelligence directive, optional chronicle milestone, and audit log."""
        ...

    async def list_active_market_intelligence(
        self,
        *,
        tx: object,
        now_utc: datetime,
    ) -> list[object]:
        """List active, non-expired market intelligence directives newest first."""
        ...

    async def archive_market_intelligence(
        self,
        *,
        tx: object,
        intel_id: int,
        archived_at: datetime,
        activity_description: str,
    ) -> Optional[object]:
        """Deactivate a market intelligence directive and log the archival."""
        ...

    async def list_debate_analyses_since(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[object]:
        """List asset analyses with debate verdicts since `cutoff`, newest first."""
        ...

    async def list_market_chronicles(
        self,
        *,
        tx: object,
        limit: int,
        start_dt: Optional[datetime] = None,
        end_dt: Optional[datetime] = None,
        category: Optional[str] = None,
    ) -> list[object]:
        """List market chronicles ordered by `event_date` descending."""
        ...

    async def list_pending_decision_reflections(
        self,
        *,
        tx: object,
        since: datetime,
        limit: int = 20,
    ) -> list[object]:
        """List pending decision reflections created on or after `since`."""
        ...

    async def get_latest_decision_reflection(
        self,
        *,
        tx: object,
        symbol: str,
        analysis_id: Optional[int] = None,
    ) -> Optional[object]:
        """Return the latest decision reflection matching `symbol` or `analysis_id`."""
        ...

    async def get_asset_analysis_by_id(self, *, tx: object, analysis_id: object) -> Optional[object]:
        """Return an asset analysis record by primary key ID."""
        ...

    async def list_asset_analyses(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        before_dt: Optional[datetime] = None,
        since_dt: Optional[datetime] = None,
        limit: int = 1,
    ) -> list[object]:
        """List asset analysis records with optional symbol and timestamp window filters."""
        ...

    async def list_signal_performance_pairs(
        self,
        *,
        tx: object,
        cutoff: datetime,
        min_confidence: float,
        max_confidence: float,
        outcome: str,
        symbol: Optional[str] = None,
        limit: int = 20,
    ) -> list[tuple[object, Optional[object]]]:
        """Return `(analysis, optional_paper_trade)` pairs matching performance query filters."""
        ...

    async def create_price_alert_trigger(
        self,
        *,
        tx: object,
        condition_json: str,
        created_at: datetime,
        trigger_type: str = "price_level",
        asset_analysis_id: Optional[int] = None,
    ) -> object:
        """Create and commit a standalone pending alert/event trade trigger."""
        ...

    async def list_active_trade_triggers(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        limit: int = 20,
    ) -> list[tuple[object, Optional[object]]]:
        """List pending trade triggers left-joined with their optional asset analysis."""
        ...

    async def list_recent_conversations(
        self,
        *,
        tx: object,
        limit: int = 10,
    ) -> list[object]:
        """List recent conversation rows ordered by timestamp descending."""
        ...

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[object]:
        """Return the most recently generated fundamental brief record."""
        ...

    # ------------------------------------------------------------------
    # Journals, dataset export & context spill store
    # ------------------------------------------------------------------
    async def export_named_dataset_rows(
        self,
        *,
        tx: object,
        table_name: str,
        limit: int = 2000,
    ) -> list[dict[str, object]]:
        """Export rows from a supported analytical dataset table as plain dictionaries."""
        ...

    async def create_journal_entry(
        self,
        *,
        tx: object,
        user_id: str,
        content: str,
        symbol: Optional[str],
        sentiment_tag: str,
        broker_ticket_ref: Optional[int],
    ) -> object:
        """Create and commit a qualitative trader journal entry."""
        ...

    async def list_journal_entries(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        sentiment_tag: Optional[str] = None,
        limit: int = 20,
    ) -> list[object]:
        """List trader journal entries ordered by timestamp descending."""
        ...

    async def get_spilled_blob_payload(self, *, tx: object, blob_id: str) -> Optional[str]:
        """Retrieve spilled text payload by `blob_id` from persistent storage."""
        ...

    # ------------------------------------------------------------------
    # Admin database inspection, bounded queries & backups
    # ------------------------------------------------------------------
    def get_table_model_map(self) -> dict[str, type]:
        """Return mapping of database table names to ORM model classes."""
        ...

    def serialize_table_row(
        self,
        *,
        row: object,
        columns: Optional[Sequence[str]] = None,
    ) -> dict[str, object]:
        """Serialize a persistence row into a JSON-safe dict with secret columns masked."""
        ...

    def inspect_database_schema(
        self,
        *,
        table_filter: Optional[str] = None,
    ) -> dict[str, object]:
        """Inspect single-table column metadata or summary overview of all tables."""
        ...

    async def read_table_records(
        self,
        *,
        tx: object,
        table_name: str,
        filters: Optional[Mapping[str, object]] = None,
        order_by: Optional[str] = None,
        limit: int = 10,
        offset: int = 0,
        columns: Optional[Sequence[str]] = None,
    ) -> dict[str, object]:
        """Execute a bounded, parameterized ORM table read with secret masking."""
        ...

    async def execute_readonly_sql(
        self,
        *,
        tx: object,
        sql: str,
    ) -> dict[str, object]:
        """Execute a validated read-only SQL statement and serialize masked result rows."""
        ...

    async def create_database_backup(
        self,
        *,
        settings: Mapping[str, object],
        force: bool = True,
    ) -> dict[str, object]:
        """Trigger an on-demand database backup and return its raw outcome payload."""
        ...


__all__ = ["ToolTradeIntelStorePort"]
