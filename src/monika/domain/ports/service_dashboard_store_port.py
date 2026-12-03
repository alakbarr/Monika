# ==============================================================================
# File: domain/ports/service_dashboard_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Ports for Dashboard Query, Analysis, Intelligence,
Memory, Observability, and Trading Services (PR R3.2 Wave A).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class ServiceDashboardQueryStorePort(Protocol):
    """Typed store port for DashboardQueryService, MemoryQueryService, and ObservabilityQueryService."""

    async def record_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> None: ...

    async def probe_engine_health(self) -> bool: ...

    async def fetch_health_diagnostics_bundle(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def get_llm_quota_usage(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def list_vix_history(
        self,
        *,
        limit: int = 30,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def get_latest_brief(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def list_briefs(
        self,
        *,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def get_overview_db_snapshot(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def list_recent_activity(
        self,
        *,
        limit: int = 50,
        category: Optional[str] = None,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_edge_metrics_records(
        self,
        *,
        since: datetime,
        tx: object,
    ) -> list[dict[str, object]]: ...

    async def fetch_analysis_quality_raw(
        self,
        *,
        since: datetime,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def fetch_ssvp_health_configs(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> tuple[Optional[str], Optional[str]]: ...

    async def list_memory_reflections(
        self,
        *,
        symbol: Optional[str] = None,
        limit: int = 50,
        profitable_only: Optional[bool] = None,
        whatif_only: Optional[bool] = None,
        search: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_memory_lessons(
        self,
        *,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_memory_playbooks(
        self,
        *,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def search_memory_db_records(
        self,
        *,
        term: str,
        limit: int = 50,
        symbol: Optional[str] = None,
        include_reflections: bool = True,
        tx: object,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]: ...

    def get_context_tracker_summary(self) -> dict[str, object]: ...

    async def list_playbook_tree_rows(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_prompt_cache_token_rows(
        self,
        *,
        limit: int = 200,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_closed_paper_trade_models(
        self,
        *,
        symbol: Optional[str] = None,
        limit: int = 200,
        tx: object,
    ) -> list[object]: ...


@runtime_checkable
class ServiceDashboardIntelStorePort(Protocol):
    """Typed store port for DashboardAnalysisService and IntelligenceQueryService."""

    async def list_analyses(
        self,
        *,
        limit: int = 20,
        symbol: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def fetch_decision_dossier_bundle(
        self,
        *,
        analysis_id: str,
        ticket: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def get_decision_distribution_rows(
        self,
        *,
        since: datetime,
        tx_opener: Optional[object] = None,
    ) -> list[tuple[str, str, int]]: ...

    async def list_debate_outcomes(
        self,
        *,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_broker_signals(
        self,
        *,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_trade_triggers(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_calendar_events(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
        currency: Optional[str] = None,
        impact: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_cot_reports(
        self,
        *,
        market_code: Optional[str] = None,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_classified_news(
        self,
        *,
        since: datetime,
        symbol: Optional[str] = None,
        sentiment: Optional[str] = None,
        impact: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_recent_sentiment_news(
        self,
        *,
        since: datetime,
        tx_opener: Optional[object] = None,
    ) -> list[tuple[Optional[str], Optional[str]]]: ...

    async def list_tearsheet_trade_models(
        self,
        *,
        limit: int = 200,
        tx_opener: Optional[object] = None,
    ) -> list[object]: ...

    async def fetch_fedwatch_and_cb_rows(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]: ...

    async def fetch_yields_and_bonds_rows(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]: ...

    async def get_config_value_by_key(
        self,
        key: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[str]: ...

    async def get_config_map_by_keys(
        self,
        keys: Sequence[str],
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, str]: ...

    async def get_config_map_by_prefix(
        self,
        prefix: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, str]: ...

    async def mark_skill_attribution_deprecated(
        self,
        clean_name: str,
        reason: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> None: ...


@runtime_checkable
class ServiceDashboardTradingStorePort(Protocol):
    """Typed store port for DashboardTradingService."""

    async def list_recent_positions(
        self,
        *,
        limit: int = 50,
        status: str = "open",
        tx_opener: Optional[object] = None,
    ) -> list[object]: ...

    async def get_position_by_id(
        self,
        position_id: int,
        *,
        tx: object,
    ) -> Optional[object]: ...

    async def get_position_by_ticket(
        self,
        ticket: int,
        *,
        open_only: bool = False,
        tx: object,
    ) -> Optional[object]: ...

    async def list_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        tx: object,
    ) -> list[object]: ...

    async def fetch_risk_overview_records(
        self,
        *,
        today_start: datetime,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def record_tactical_directive(
        self,
        *,
        title: str,
        summary: str,
        target_cycle: str,
        affected_symbols: str,
        created_at: datetime,
        activity_category: Optional[str] = None,
        activity_description: Optional[str] = None,
        activity_actor: str = "operator",
        tx_opener: Optional[object] = None,
    ) -> None: ...

    async def get_trade_trigger_by_id(
        self,
        trade_id: int,
        *,
        tx: object,
    ) -> Optional[object]: ...

    async def get_asset_analysis_by_id(
        self,
        trade_id: int,
        *,
        tx: object,
    ) -> Optional[object]: ...

    async def finalize_trigger_approval(
        self,
        *,
        trigger: object,
        new_status: str,
        fired_at: datetime,
        trade_id: int,
        tx: object,
    ) -> None: ...


__all__ = [
    "ServiceDashboardIntelStorePort",
    "ServiceDashboardQueryStorePort",
    "ServiceDashboardTradingStorePort",
]
