# ==============================================================================
# File: domain/ports/service_trading_store_port.py
# ==============================================================================

"""
Typed Domain Persistence & Runtime Ports for TradingService, TelegramCommandService,
and TelegramQueryService (PR R3.2 Wave A).
"""

from __future__ import annotations

from datetime import datetime
from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.ports.repository import (
    ActivityLogRepositoryPort,
    PositionRepositoryPort,
    SystemConfigRepositoryPort,
)


@runtime_checkable
class ServiceTradingStorePort(Protocol):
    """Typed store port for TradingService and TelegramCommandService."""

    def resolve_position_store(self, tx: object) -> PositionRepositoryPort: ...

    def resolve_activity_store(self, tx: object) -> ActivityLogRepositoryPort: ...

    def resolve_config_store(self, tx: object) -> SystemConfigRepositoryPort: ...

    async def get_latest_analysis_for_symbol(
        self,
        symbol: str,
        *,
        tx: object,
    ) -> Optional[object]: ...

    def record_breakeven_order_logs(
        self,
        *,
        tx: object,
        entries: Sequence[Mapping[str, object]],
        actor: str,
    ) -> None: ...

    async def get_cost_report(
        self,
        settings: Mapping[str, object],
    ) -> tuple[dict[str, object], dict[str, object]]: ...

    async def clear_budget_pause(self, *, tx: object) -> None: ...

    async def get_audit_trail(self, ticket: Optional[int] = None) -> dict[str, object]: ...

    async def list_tearsheet_trades_since(self, since: datetime) -> list[object]: ...

    def get_broker_pending_orders(self) -> list[dict[str, object]]: ...

    async def find_position_for_partial_close(self, ticket: int) -> Optional[dict[str, object]]: ...

    async def reject_trade_proposal(self, analysis_id_str: str, *, description: str) -> None: ...

    async def record_system_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
    ) -> None: ...

    def get_runtime_model_registry(self) -> object: ...

    async def create_voice_analysis_record(
        self,
        *,
        symbol: str,
        direction: str,
        sl: float,
        tp: Optional[float],
        entry_zone_json: str,
        transcript: str,
        tx: object,
    ) -> object: ...

    async def export_user_chat(self, user_id: str, limit: int) -> list[dict[str, str]]: ...

    async def delete_recent_user_chat_messages(self, user_id: str, *, limit: int = 2) -> int: ...

    def get_session_wal_if_exists(self) -> Optional[object]: ...

    async def create_db_backup(self, settings: Mapping[str, object], *, force: bool = True) -> dict[str, object]: ...

    async def search_memory_reflections(self, query: str) -> list[object]: ...

    async def list_playbook_attributions(self, *, limit: int = 10) -> list[object]: ...

    async def get_ohlcv_and_smc_data(
        self,
        sym: str,
        tf: str,
        *,
        include_smc: bool = False,
        limit: int = 80,
    ) -> dict[str, object]: ...

    async def list_active_market_intel(self, *, now: datetime) -> list[object]: ...

    async def archive_market_intel(self, intel_id: int, user_id_str: str) -> str: ...

    async def get_vix_and_brief_snapshot(self, *, tx: object) -> tuple[Optional[float], str]: ...

    async def list_upcoming_calendar_36h(self, currency: Optional[str]) -> list[object]: ...


@runtime_checkable
class ServiceTelegramQueryStorePort(Protocol):
    """Typed read-only store port for TelegramQueryService."""

    async def get_status_db_snapshot(self, *, tx: object, today: datetime) -> dict[str, object]: ...

    async def list_open_positions(self) -> list[object]: ...

    async def get_latest_brief(self) -> Optional[object]: ...

    async def get_latest_analysis(self, symbol: str) -> Optional[object]: ...

    async def list_recent_activity(self, *, limit: int = 10) -> list[object]: ...

    async def get_today_risk_state(self, *, tx: object, today: datetime) -> Optional[object]: ...

    async def get_latest_analysis_time(self) -> Optional[datetime]: ...

    async def list_open_trailing_positions(self) -> list[dict[str, object]]: ...

    async def get_fedwatch_data(self) -> dict[str, object]: ...

    async def get_yields_data(self) -> dict[str, object]: ...

    async def get_fear_greed_data(self) -> dict[str, object]: ...

    async def list_cot_data(self, market_code: Optional[str] = None) -> list[dict[str, object]]: ...

    async def list_vix_recent(self, *, limit: int = 5) -> list[object]: ...

    async def get_credit_report(self) -> dict[str, object]: ...

    async def get_weekly_report_db_bundle(self, *, week_ago: datetime) -> dict[str, object]: ...


__all__ = [
    "ServiceTelegramQueryStorePort",
    "ServiceTradingStorePort",
]
