# ==============================================================================
# File: domain/ports/scheduler_trigger_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for TriggerChecker (PR R3.3 Wave B3 — Cluster S4a).
"""

from __future__ import annotations

from datetime import datetime
from typing import AsyncContextManager, Collection, Mapping, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class SchedulerTriggerStorePort(Protocol):
    """Typed persistence port backing TradeTrigger evaluation, firing, invalidation, and TTL cancels."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]: ...

    async def commit_tx(self, tx: object, *, label: str = "") -> None: ...

    async def update_trigger_status(
        self,
        *,
        trigger_id: int,
        status: str,
        fired_at: Optional[datetime] = None,
        tx: object,
    ) -> None: ...

    async def expire_stale_triggers(
        self,
        *,
        cutoff_time: datetime,
        trigger_types: Sequence[str],
        tx: object,
    ) -> int: ...

    async def list_pending_triggers_with_analysis(self, *, tx: object) -> list[object]: ...

    async def get_asset_analysis_by_id(self, *, analysis_id: int, tx: object) -> Optional[object]: ...

    async def get_latest_price_bar(
        self,
        *,
        symbols: Collection[str],
        timeframes: Optional[Sequence[str]] = None,
        before_or_at: Optional[datetime] = None,
        tx: object,
    ) -> Optional[object]: ...

    async def get_latest_indicator_row(
        self,
        *,
        symbols: Collection[str],
        timeframe: str,
        indicator_name: str,
        tx: object,
    ) -> Optional[object]: ...

    async def list_open_positions(
        self,
        *,
        is_paper: Optional[bool] = None,
        analysis_id: Optional[int] = None,
        status: str = "open",
        tx: object,
    ) -> list[object]: ...

    async def list_paper_trades_for_analysis(
        self,
        *,
        analysis_id: int,
        status: str,
        tx: object,
    ) -> list[object]: ...

    async def get_latest_actionable_analysis_before(
        self,
        *,
        symbol: str,
        opened_at: Optional[datetime],
        tx: object,
    ) -> Optional[object]: ...

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]: ...

    async def upsert_system_config(
        self,
        *,
        key: str,
        value: str,
        tx: object,
        commit: bool = True,
    ) -> None: ...

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        tx: object,
    ) -> None: ...

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None: ...


__all__ = ["SchedulerTriggerStorePort"]
