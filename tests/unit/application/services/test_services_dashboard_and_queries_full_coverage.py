from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncGenerator, Mapping, Optional, Sequence

import pytest

from monika.application.analysis.memory import skill_crystallizer as sc_mod
from monika.application.analysis.memory.playbook_ledger import PlaybookLedger
from monika.application.analysis.tools.handlers.trade_intel import performance as ti_perf
from monika.application.analytics import analysis_tracker as at_mod
from monika.application.analytics import paper_tracker as pt_mod
from monika.application.analytics import trade_autopsy as ta_mod
from monika.application.backtest import point_in_time_engine as pit_mod
from monika.application.services import benchmark_query_service as bq_mod
from monika.application.services import observability_query_service as oq_mod
from monika.application.services.backtest_service import BacktestService
from monika.application.services.benchmark_query_service import BenchmarkQueryService, _safe_json as _bq_safe_json
from monika.application.services.dashboard_analysis_service import DashboardAnalysisService, _safe_json as _da_safe_json
from monika.application.services.dashboard_query_service import DashboardQueryService, parse_iso_datetime
from monika.application.services.dashboard_trading_service import DashboardTradingService
from monika.application.services.intelligence_query_service import IntelligenceQueryService
from monika.application.services.memory_query_service import MemoryQueryService
from monika.application.services.observability_query_service import ObservabilityQueryService
from monika.application.services.trading_service import TradingService
from monika.core import paths as core_paths
from monika.core.config import strategy_profiles as sp_mod
from monika.core.container import get_container
from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator
from monika.core.telemetry.trading_cycle_event_log import get_cycle_event_log
from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity
from monika.domain.ports.service_dashboard_store_port import (
    ServiceDashboardQueryStorePort,
    ServiceDashboardTradingStorePort,
)
from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort
from monika.domain.risk import correlation_matrix as cm_mod


class _FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class _FakeOperatorStore:
    def __init__(self) -> None:
        self.session = _FakeSession()
        self.activities: list[tuple[str, str, str]] = []

    @asynccontextmanager
    async def open_tx(self, *, tx_opener: Optional[object] = None) -> AsyncGenerator[object, None]:
        yield self.session

    @asynccontextmanager
    async def open_write_tx(self) -> AsyncGenerator[object, None]:
        yield self.session

    def get_tx_factory(self) -> object:
        return lambda: self.open_tx()

    async def stream_db_dependency(self) -> AsyncGenerator[object, None]:
        yield self.session

    async def init_storage(self) -> None:
        return None

    async def close_storage(self) -> None:
        return None

    def get_storage_models(self) -> object:
        return object()

    def get_storage_backend(self) -> object:
        return object()

    def get_pty_manager(self) -> object:
        return object()

    def run_storage_repair_ledger(self) -> None:
        return None

    async def test_database_connectivity(self, db_url: str) -> Optional[str]:
        assert isinstance(db_url, str)
        return None

    def probe_broker_terminal_connection(
        self, account: str, password: str, server: str, path: str
    ) -> dict[str, object]:
        return {"ok": True}

    def detect_subscription_provider_flags(self, env: Optional[dict[str, str]] = None) -> dict[str, bool]:
        return {}

    def configure_llm_rate_limiters(self, settings: Mapping[str, object]) -> None:
        return None

    async def ensure_runtime_sidecars(self, settings: Mapping[str, object]) -> None:
        return None

    async def shutdown_runtime_sidecars(self) -> None:
        return None

    async def run_mcp_stdio(self, settings: Mapping[str, object]) -> None:
        return None

    def get_mcp_dispatcher_factory(self) -> object:
        return lambda: {"dispatcher": "fake"}

    async def persist_kill_switch_activation(
        self, *, actor: str, reason: str, tx_opener: Optional[object] = None
    ) -> None:
        return None

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        return None

    async def set_system_config_value(self, key: str, value: str, *, description: str, tx: object) -> None:
        return None

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
        commit: bool = True,
    ) -> None:
        self.activities.append((category, description, actor))

    def invalidate_cost_tracker_cache(self) -> None:
        return None

    async def list_closed_paper_trade_pnl(self, *, tx: object) -> list[tuple[Optional[float], Optional[float]]]:
        return []

    async def record_config_update_audit(
        self,
        *,
        actor: str,
        reason: str,
        override_audit_note: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> None:
        return None

    def create_webhook_nonce_store(self, db_path: object) -> object:
        return object()

    async def record_webhook_intel(
        self,
        *,
        symbol: str,
        intel_text: str,
        created_at: datetime,
        expires_at: datetime,
        audit_description: str,
        tx_opener: Optional[object] = None,
    ) -> None:
        return None

    async def create_webhook_trade_trigger(
        self,
        *,
        condition_json: str,
        created_at: datetime,
        direction: str,
        symbol: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[int]:
        return 1

    async def list_conversation_sessions(
        self,
        *,
        source: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return []

    async def list_session_messages(
        self, *, session_id: str, limit: int = 100, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return []

    async def rename_conversation_session(
        self, *, session_id: str, title: str, tx_opener: Optional[object] = None
    ) -> bool:
        return False

    async def delete_conversation_session(
        self, *, session_id: str, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"existed": False, "deleted_messages": 0}

    async def list_tui_active_sessions(
        self, *, limit: int = 5, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return []

    async def get_topic_binding_session_id(
        self, chat_id: int, topic_id: int, *, tx_opener: Optional[object] = None
    ) -> Optional[str]:
        return None

    async def create_or_update_topic_binding(
        self,
        chat_id: int,
        topic_id: int,
        topic_name: str,
        default_session_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> str:
        return default_session_id

    async def delete_topic_binding(self, chat_id: int, topic_id: int, *, tx_opener: Optional[object] = None) -> None:
        return None

    async def list_topic_bindings(self, chat_id: int, *, tx_opener: Optional[object] = None) -> list[object]:
        return []


class _FakeBenchmarkStore:
    def __init__(self) -> None:
        self.run_detail: Optional[dict[str, object]] = {"run": {"id": 1}, "results": []}

    async def list_backtest_runs(
        self, *, limit: int = 20, offset: int = 0, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"runs": [{"id": 1}], "total": 1}

    async def get_backtest_run_details(
        self, *, run_id: int, limit: Optional[int] = None, offset: int = 0, tx_opener: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        return {"run": {"id": run_id}, "trades": []} if run_id > 0 else None

    async def list_custom_strategies(
        self, *, active_only: bool = False, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return []

    async def get_custom_strategy(
        self, strategy_id: str, *, tx_opener: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        return None

    async def create_custom_strategy(
        self, payload: Mapping[str, object], *, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"id": "fake"}

    async def update_custom_strategy(
        self, strategy_id: str, payload: Mapping[str, object], *, tx_opener: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        return None

    async def delete_custom_strategy(self, strategy_id: str, *, tx_opener: Optional[object] = None) -> bool:
        return True

    async def update_custom_strategy_validation(
        self,
        strategy_id: str,
        *,
        status: str,
        error: Optional[str] = None,
        compiled_code: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        return None

    async def save_custom_backtest_result(
        self,
        *,
        strategy_id: str,
        start_date: datetime,
        end_date: datetime,
        step_hours: int,
        initial_equity: float,
        final_equity: float,
        total_trades: int,
        win_rate: float,
        profit_factor: float,
        sharpe_ratio: float,
        max_drawdown_pct: float,
        settings_snapshot: Mapping[str, object],
        trades: Sequence[Mapping[str, object]],
        tx_opener: Optional[object] = None,
    ) -> int:
        return 1

    def get_runtime_model_registry_bundle(self) -> dict[str, object]:
        return {"candidates": ["m1"], "tiers": {"fast": ["m1"]}}

    def list_candidate_models_and_router_matrix(
        self, settings: Mapping[str, object]
    ) -> tuple[list[str], dict[str, list[str]]]:
        return ["m1", "m2"], {"direct": ["m1"], "or": ["openrouter:m2"]}

    def get_tier_models(self, tier: str, settings: Mapping[str, object]) -> list[str]:
        return ["tier-model"]

    async def list_benchmark_runs(
        self, *, limit: int = 20, offset: int = 0, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"runs": [], "total": 0}

    async def get_benchmark_run_detail_rows(
        self, *, run_id: int, tx_opener: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        return self.run_detail if run_id > 0 else None

    async def compare_benchmark_task(
        self, *, task_id: str, limit: int = 50, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"task_id": task_id, "items": []}

    async def get_benchmark_quadrant(self, *, run_id: int, tx_opener: Optional[object] = None) -> dict[str, object]:
        return {"run_id": run_id, "points": []}

    async def get_benchmark_leaderboard(
        self, *, run_id: Optional[int] = None, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"leaders": []}


class _FakeDashboardQueryStore:
    def __init__(self) -> None:
        self.raise_activity = False
        self.db_healthy = True
        self.raise_playbook_tree = False
        self.raise_cache = False
        self.overview_snap: dict[str, object] = {}
        self.edge_records: dict[int, list[dict[str, object]]] = {}
        self.analysis_quality: dict[str, object] = {"analyses": [], "closed_exit_reasons": []}
        self.ssvp_pair: tuple[Optional[str], Optional[str]] = (None, None)
        self.latest_brief: Optional[dict[str, object]] = {"id": 1}

    async def record_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> None:
        if self.raise_activity:
            raise RuntimeError("activity write err")

    async def probe_engine_health(self) -> bool:
        return self.db_healthy

    async def fetch_health_diagnostics_bundle(self, *, tx_opener: Optional[object] = None) -> dict[str, object]:
        return {"db_ok": self.db_healthy, "api_cost": 1.23456, "dead_letter_count": 2}

    async def get_llm_quota_usage(self, *, tx_opener: Optional[object] = None) -> dict[str, object]:
        return {
            "slots": {
                "gemini:flash": {"provider": "gemini", "tier": "flash", "used": 5, "max_rpd": 100},
                "gemini:flash_lite": {"provider": "gemini", "tier": "flash_lite", "used": 0, "max_rpd": 0},
                "bad_slot": "ignored",
            }
        }

    async def list_vix_history(self, *, limit: int = 30, tx_opener: Optional[object] = None) -> list[dict[str, object]]:
        return [{"close": 18.5}]

    async def get_latest_brief(self, *, tx_opener: Optional[object] = None) -> Optional[dict[str, object]]:
        return dict(self.latest_brief) if self.latest_brief else None

    async def list_briefs(self, *, limit: int = 20, tx_opener: Optional[object] = None) -> list[dict[str, object]]:
        _ = limit, tx_opener
        return [dict(self.latest_brief)] if self.latest_brief else []

    async def get_overview_db_snapshot(self, *, tx_opener: Optional[object] = None) -> dict[str, object]:
        return dict(self.overview_snap)

    async def list_recent_activity(
        self, *, limit: int = 50, category: Optional[str] = None, offset: int = 0, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return [{"id": 1, "category": category or "system"}]

    async def list_edge_metrics_records(self, *, since: datetime, tx: object) -> list[dict[str, object]]:
        days = max(1, round((datetime.now(UTC) - since).total_seconds() / 86400))
        return list(self.edge_records.get(days, self.edge_records.get(0, [])))

    async def fetch_analysis_quality_raw(
        self, *, since: datetime, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return dict(self.analysis_quality)

    async def fetch_ssvp_health_configs(
        self, *, tx_opener: Optional[object] = None
    ) -> tuple[Optional[str], Optional[str]]:
        return self.ssvp_pair

    async def list_memory_reflections(
        self,
        *,
        symbol: Optional[str] = None,
        limit: int = 50,
        profitable_only: Optional[bool] = None,
        whatif_only: Optional[bool] = None,
        search: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return [{"id": 1, "symbol": symbol or "EURUSD"}]

    async def list_memory_lessons(
        self,
        *,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return [{"id": 2}]

    async def list_memory_playbooks(
        self, *, limit: int = 50, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return [{"name": "pb1"}]

    async def search_memory_db_records(
        self, *, term: str, limit: int = 50, symbol: Optional[str] = None, include_reflections: bool = True, tx: object
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        return ([{"id": 10}] if include_reflections else [], [{"id": 20}])

    def get_context_tracker_summary(self) -> dict[str, object]:
        return {"tokens": 100}

    async def list_playbook_tree_rows(self, *, tx_opener: Optional[object] = None) -> list[dict[str, object]]:
        if self.raise_playbook_tree:
            raise RuntimeError("tree db err")
        return [
            {"id": 1, "symbol": "XAUUSD", "rule_hash": "abcdef1234", "status": "active", "rule_text": "Buy dips"},
            {"id": 2, "symbol": "XAUUSD", "rule_hash": "9988776655", "status": "active", "rule_text": "Sell spikes"},
        ]

    async def list_prompt_cache_token_rows(
        self, *, limit: int = 200, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        if self.raise_cache:
            raise RuntimeError("cache db err")
        return [
            {
                "cycle_id": "c1",
                "timestamp_iso": "2026-01-01T00:00:00Z",
                "cached_tokens": 50,
                "input_tokens": 100,
                "cache_creation_tokens": 10,
                "output_tokens": 20,
            },
            {
                "cycle_id": "c1",
                "timestamp_iso": "2026-01-01T00:00:00Z",
                "cached_tokens": 50,
                "input_tokens": 100,
                "cache_creation_tokens": 0,
                "output_tokens": 5,
            },
            {
                "timestamp_bucket": "b2",
                "timestamp_iso": "2026-01-01T01:00:00Z",
                "cached_tokens": 0,
                "input_tokens": 0,
                "cache_creation_tokens": 0,
                "output_tokens": 0,
            },
        ]

    async def list_closed_paper_trade_models(
        self, *, symbol: Optional[str] = None, limit: int = 200, tx: object
    ) -> list[object]:
        return []


class _FakeDashboardIntelStore:
    def __init__(self) -> None:
        self.dossier_bundle: Optional[dict[str, object]] = None
        self.fedwatch: tuple[list[dict[str, object]], list[dict[str, object]]] = ([], [])
        self.yields: tuple[list[dict[str, object]], list[dict[str, object]]] = ([], [])
        self.config_vals: dict[str, str] = {}
        self.config_prefix: dict[str, str] = {}
        self.sentiment_items: list[tuple[Optional[str], Optional[str]]] = []

    async def list_analyses(
        self, *, limit: int = 20, symbol: Optional[str] = None, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return [{"id": 1}]

    async def fetch_decision_dossier_bundle(
        self, *, analysis_id: str, ticket: Optional[int] = None, tx_opener: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        return self.dossier_bundle

    async def get_decision_distribution_rows(
        self, *, since: datetime, tx_opener: Optional[object] = None
    ) -> list[tuple[str, str, int]]:
        return [("EURUSD", "buy", 3), ("EURUSD", "wait", 1), ("GBPUSD", "custom", 2)]

    async def list_debate_outcomes(
        self, *, limit: int = 20, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return [{"id": 1}]

    async def list_broker_signals(
        self, *, limit: int = 50, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return [{"id": 1, "status": "EXECUTED"}, {"id": 2, "status": "PENDING"}]

    async def list_trade_triggers(
        self, *, status: Optional[str] = None, limit: int = 50, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return [{"id": 1, "status": status or "pending"}]

    async def list_calendar_events(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
        currency: Optional[str] = None,
        impact: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return [{"event": "CPI"}]

    async def list_cot_reports(
        self, *, market_code: Optional[str] = None, limit: int = 20, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return [
            {
                "market_code": "GC",
                "report_date": "2026-01-01",
                "dealer_long": 10,
                "dealer_short": 5,
                "asset_mgr_long": 20,
                "asset_mgr_short": 10,
                "leveraged_long": 30,
                "leveraged_short": 15,
                "net_position": 30,
            }
        ]

    async def list_classified_news(
        self,
        *,
        since: datetime,
        symbol: Optional[str] = None,
        sentiment: Optional[str] = None,
        impact: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return [{"title": "News 1"}]

    async def list_recent_sentiment_news(
        self, *, since: datetime, tx_opener: Optional[object] = None
    ) -> list[tuple[Optional[str], Optional[str]]]:
        return list(self.sentiment_items)

    async def list_tearsheet_trade_models(
        self, *, limit: int = 200, tx_opener: Optional[object] = None
    ) -> list[object]:
        return []

    async def fetch_fedwatch_and_cb_rows(
        self, *, tx_opener: Optional[object] = None
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        return self.fedwatch

    async def fetch_yields_and_bonds_rows(
        self, *, tx_opener: Optional[object] = None
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        return self.yields

    async def get_config_value_by_key(self, key: str, *, tx_opener: Optional[object] = None) -> Optional[str]:
        return self.config_vals.get(key)

    async def get_config_map_by_keys(
        self, keys: Sequence[str], *, tx_opener: Optional[object] = None
    ) -> dict[str, str]:
        return {k: self.config_vals[k] for k in keys if k in self.config_vals}

    async def get_config_map_by_prefix(self, prefix: str, *, tx_opener: Optional[object] = None) -> dict[str, str]:
        return dict(self.config_prefix)

    async def mark_skill_attribution_deprecated(
        self, clean_name: str, reason: str, *, tx_opener: Optional[object] = None
    ) -> None:
        return None


class _FakeDashboardTradingStore:
    def __init__(self) -> None:
        self.recent_positions: list[object] = []
        self.pos_by_id: dict[int, object] = {}
        self.pos_by_ticket: dict[int, object] = {}
        self.open_positions: list[object] = []
        self.risk_overview: dict[str, object] = {}
        self.triggers: dict[int, object] = {}
        self.analyses: dict[int, object] = {}
        self.drop_analysis_on_second_fetch = False
        self._analysis_fetches = 0

    async def list_recent_positions(
        self, *, limit: int = 50, status: str = "open", tx_opener: Optional[object] = None
    ) -> list[object]:
        return list(self.recent_positions)

    async def get_position_by_id(self, position_id: int, *, tx: object) -> Optional[object]:
        return self.pos_by_id.get(position_id)

    async def get_position_by_ticket(self, ticket: int, *, open_only: bool = False, tx: object) -> Optional[object]:
        return self.pos_by_ticket.get(ticket)

    async def list_open_positions(self, *, symbol: Optional[str] = None, tx: object) -> list[object]:
        return list(self.open_positions)

    async def fetch_risk_overview_records(
        self, *, today_start: datetime, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return dict(self.risk_overview)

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
    ) -> None:
        return None

    async def get_trade_trigger_by_id(self, trade_id: int, *, tx: object) -> Optional[object]:
        return self.triggers.get(trade_id)

    async def get_asset_analysis_by_id(self, trade_id: int, *, tx: object) -> Optional[object]:
        self._analysis_fetches += 1
        if self.drop_analysis_on_second_fetch and self._analysis_fetches >= 2:
            return None
        return self.analyses.get(trade_id)

    async def finalize_trigger_approval(
        self, *, trigger: object, new_status: str, fired_at: datetime, trade_id: int, tx: object
    ) -> None:
        setattr(trigger, "status", new_status)


class _FakeMarketStoreMinimal:
    async def probe_db_connectivity(self, *, tx: Optional[object] = None) -> bool:
        return True

    async def get_open_positions(
        self, *, symbol: Optional[str] = None, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> list[PositionEntity]:
        return [PositionEntity(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=True)]

    async def get_closed_positions(
        self,
        *,
        limit: int = 50,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionEntity]:
        return []

    async def get_portfolio_metrics(
        self, *, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> dict[str, object]:
        return {}

    async def get_active_orders(
        self, *, symbol: Optional[str] = None, limit: int = 50, tx: Optional[object] = None
    ) -> list[OrderEntity]:
        return []

    async def get_recent_order_logs(
        self, *, limit: int = 50, action: Optional[str] = None, tx: Optional[object] = None
    ) -> list[object]:
        return []

    async def list_ohlcv_bars(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int = 100,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return []

    async def list_upcoming_calendar_events(
        self,
        *,
        as_of: datetime,
        currencies: Optional[Sequence[str]] = None,
        impact_levels: Optional[Sequence[str]] = None,
        limit: int = 20,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return []

    async def fetch_dom_books_for_client(self, symbol: str, *, broker_client: object) -> list[object]:
        return []

    async def get_latest_order_flow_json(
        self, symbol: str, *, as_of: Optional[datetime] = None, tx: Optional[object] = None
    ) -> Optional[str]:
        return None

    async def get_technical_indicators_snapshot_rows(
        self, symbol: str, timeframe: str, *, limit: int = 20, tx_opener: Optional[object] = None
    ) -> tuple[dict[str, object], bool]:
        return {}, False

    async def get_market_structure_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        include_liquidity: bool = False,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        return {}

    async def get_chart_workspace_bundle(
        self, *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {}

    async def resolve_chart_workspace_config(
        self, symbol: str, *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {}

    async def save_chart_workspace_preference(
        self, key: str, config: Mapping[str, object], *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> None:
        return None

    async def delete_chart_workspace_preference(
        self, key: str, *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> None:
        return None

    async def load_chart_workspace_db_bundle(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        fetch_count: int = 470,
        need_candles: bool = True,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        return {}


class _FakeTradingStoreMinimal:
    def __init__(self, logs: list[object]) -> None:
        self._logs = logs

    def resolve_position_store(self, tx: object) -> Any:
        logs = self._logs

        class _PR:
            async def get_recent_order_logs(self, *, limit: int = 50, action: Optional[str] = None) -> list[object]:
                return logs

        return _PR()

    def resolve_activity_store(self, tx: object) -> Any:
        return object()

    def resolve_config_store(self, tx: object) -> Any:
        return object()

    async def get_latest_analysis_for_symbol(self, symbol: str, *, tx: object) -> Optional[object]:
        return None

    def record_breakeven_order_logs(self, *, tx: object, entries: Sequence[Mapping[str, object]], actor: str) -> None:
        return None

    async def get_cost_report(self, settings: Mapping[str, object]) -> tuple[dict[str, object], dict[str, object]]:
        return {}, {}

    async def clear_budget_pause(self, *, tx: object) -> None:
        return None

    async def get_audit_trail(self, ticket: Optional[int] = None) -> dict[str, object]:
        return {}

    async def list_tearsheet_trades_since(self, since: datetime) -> list[object]:
        return []

    def get_broker_pending_orders(self) -> list[dict[str, object]]:
        return []

    async def find_position_for_partial_close(self, ticket: int) -> Optional[dict[str, object]]:
        return None

    async def reject_trade_proposal(self, analysis_id_str: str, *, description: str) -> None:
        return None

    async def record_system_activity(self, *, category: str, description: str, actor: str) -> None:
        return None

    def get_runtime_model_registry(self) -> object:
        return object()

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
    ) -> object:
        return object()

    async def export_user_chat(self, user_id: str, limit: int) -> list[dict[str, str]]:
        return []

    async def delete_recent_user_chat_messages(self, user_id: str, *, limit: int = 2) -> int:
        return 0

    def get_session_wal_if_exists(self) -> Optional[object]:
        return None

    async def create_db_backup(self, settings: Mapping[str, object], *, force: bool = True) -> dict[str, object]:
        return {}

    async def search_memory_reflections(self, query: str) -> list[object]:
        return []

    async def list_playbook_attributions(self, *, limit: int = 10) -> list[object]:
        return []

    async def get_ohlcv_and_smc_data(
        self, sym: str, tf: str, *, include_smc: bool = False, limit: int = 80
    ) -> dict[str, object]:
        return {}

    async def list_active_market_intel(self, *, now: datetime) -> list[object]:
        return []

    async def archive_market_intel(self, intel_id: int, user_id_str: str) -> str:
        return ""

    async def get_vix_and_brief_snapshot(self, *, tx: object) -> tuple[Optional[float], str]:
        return None, ""

    async def list_upcoming_calendar_36h(self, currency: Optional[str]) -> list[object]:
        return []


@pytest.mark.asyncio
async def test_backtest_and_benchmark_query_services_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    b_store = _FakeBenchmarkStore()
    container.register_instance("service_benchmark_store", b_store)
    assert isinstance(b_store, ServiceBenchmarkStorePort)

    try:
        # 1. BacktestService
        assert (await BacktestService.list_runs())["total"] == 1
        assert (await BacktestService.get_run_details(run_id=5))["run"]["id"] == 5
        assert await BacktestService.get_run_details(run_id=0) is None

        engine_modes: list[str] = []

        class _FakePitEngine:
            def __init__(self, *, mode: str, **kwargs: Any) -> None:
                engine_modes.append(mode)
                self.run_record = SimpleNamespace(id=99) if mode != "replay" else None

            async def run(self) -> None:
                return None

        monkeypatch.setattr(pit_mod, "PointInTimeBacktestEngine", _FakePitEngine)
        monkeypatch.setattr(
            sp_mod.StrategyProfileService,
            "build_settings_patch",
            staticmethod(
                lambda p, decision_mode_override=None: {
                    "trading": {"decision_mode": decision_mode_override or "ai_only"}
                }
            ),
        )

        assert (
            await BacktestService.execute_backtest(
                days=7,
                mode="full",
                initial_equity=10000.0,
                step_hours=4,
                strategy_profile="profile_a_conservative",
                decision_mode="quant_profile",
            )
            == 99
        )
        assert (
            await BacktestService.execute_backtest(
                days=7,
                mode="langgraph_parity",
                initial_equity=10000.0,
                step_hours=4,
                strategy_profile="profile_a_conservative",
                decision_mode="hybrid",
            )
            == 99
        )
        assert (
            await BacktestService.execute_backtest(
                days=7,
                mode="graph",
                initial_equity=10000.0,
                step_hours=4,
                strategy_profile="profile_a_conservative",
                decision_mode="ai_only",
            )
            == 99
        )
        assert (
            await BacktestService.execute_backtest(
                days=7,
                mode="replay",
                initial_equity=10000.0,
                step_hours=4,
                strategy_profile="profile_a_conservative",
                decision_mode="invalid",
            )
            is None
        )
        assert (
            await BacktestService.execute_backtest(days=7, mode="other", initial_equity=10000.0, step_hours=4) is None
        )
        assert engine_modes == ["full", "langgraph_parity", "graph", "replay", "replay"]

        # 2. BenchmarkQueryService
        assert _bq_safe_json(None, default="d") == "d"
        assert _bq_safe_json('{"a": 1}') == {"a": 1}
        assert _bq_safe_json("{bad", default="fallback") == "fallback"
        assert _bq_safe_json("{bad") == "{bad"

        assert BenchmarkQueryService.list_tasks()["total"] > 0
        assert "candidates" in BenchmarkQueryService.list_models()
        assert "tiers" in BenchmarkQueryService.get_candidate_models_and_tiers()
        assert (await BenchmarkQueryService.list_runs())["total"] == 0

        async def _fake_build_report(run_id: int) -> str:
            return f"# Report {run_id}"

        monkeypatch.setattr(bq_mod, "build_report", _fake_build_report)
        assert await BenchmarkQueryService.get_run_detail(run_id=0) is None
        assert (await BenchmarkQueryService.get_run_detail(run_id=1))["report_markdown"] == "# Report 1"
        assert (await BenchmarkQueryService.compare_task(task_id="t1"))["task_id"] == "t1"
        assert (await BenchmarkQueryService.get_quadrant(run_id=2))["run_id"] == 2
        assert "leaders" in await BenchmarkQueryService.get_leaderboard()

        p1 = BenchmarkQueryService.prepare_run_params(
            tasks=None,
            task_id="t1",
            models=["m1", "openrouter:m3"],
            provider_route="openrouter",
            tier=None,
            compare_routers=False,
            judge_model="j1",
            reference_model="r1",
            use_fixtures=True,
        )
        assert p1["models"] == ["openrouter:m1", "openrouter:m3"] and p1["tasks"] == ["t1"]
        p2 = BenchmarkQueryService.prepare_run_params(
            tasks=["t2"],
            task_id=None,
            models=None,
            provider_route=None,
            tier=None,
            compare_routers=True,
            judge_model=None,
            reference_model=None,
            use_fixtures=None,
        )
        assert "m1" in p2["models"]
        monkeypatch.setattr(
            bq_mod, "load_all_config", lambda: {"benchmark": {"tiers": {"fast": {"target_tasks": ["t_fast"]}}}}
        )
        p3 = BenchmarkQueryService.prepare_run_params(
            tasks=None,
            task_id=None,
            models=None,
            provider_route="direct",
            tier="fast",
            compare_routers=False,
            judge_model=None,
            reference_model=None,
            use_fixtures=None,
        )
        assert p3["models"] == ["tier-model"] and p3["tasks"] == ["t_fast"]
        monkeypatch.setattr(
            bq_mod,
            "load_all_config",
            lambda: {"benchmark": {"tiers": {"decision_model": {"target_tasks": ["jev_news_realtime"]}}}},
        )
        p3_legacy_tier = BenchmarkQueryService.prepare_run_params(
            tasks=None,
            task_id=None,
            models=None,
            provider_route=None,
            tier="system_one",
            compare_routers=False,
            judge_model=None,
            reference_model=None,
            use_fixtures=None,
        )
        assert p3_legacy_tier["models"] == ["tier-model"] and p3_legacy_tier["tasks"] == ["decision_news_realtime"]
        p4 = BenchmarkQueryService.prepare_run_params(
            tasks=None,
            task_id=None,
            models=None,
            provider_route=None,
            tier=None,
            compare_routers=False,
            judge_model=None,
            reference_model=None,
            use_fixtures=False,
        )
        assert p4["models"] == ["m1", "m2"] and len(p4["tasks"]) > 0
        p5 = BenchmarkQueryService.prepare_run_params(
            tasks=["t1"],
            task_id=None,
            models=["m1"],
            provider_route=None,
            tier="fast",
            compare_routers=False,
            judge_model=None,
            reference_model=None,
            use_fixtures=None,
        )
        assert p5["models"] == ["m1"] and p5["tasks"] == ["t1"]

        events: list[str] = []

        async def _fake_broadcast(ev: str, payload: dict[str, Any]) -> None:
            events.append(ev)

        async def _fake_run_bench_ok(**kwargs: Any) -> int:
            return 77

        async def _fake_run_bench_err(**kwargs: Any) -> int:
            raise RuntimeError("bench crash")

        monkeypatch.setattr(bq_mod, "broadcast_live_event", _fake_broadcast)
        monkeypatch.setattr(bq_mod, "run_benchmark", _fake_run_bench_ok)
        await BenchmarkQueryService.execute_benchmark(
            task_ids=["t1"],
            model_names=["m1"],
            symbols=None,
            judge_model="j",
            reference_model="r",
            concurrency=1,
            judge_models=None,
            use_fixtures=True,
        )
        monkeypatch.setattr(bq_mod, "run_benchmark", _fake_run_bench_err)
        await BenchmarkQueryService.execute_benchmark(
            task_ids=["t1"],
            model_names=["m1"],
            symbols=None,
            judge_model="j",
            reference_model="r",
            concurrency=1,
            judge_models=None,
            use_fixtures=True,
        )
        assert events == ["benchmark_started", "benchmark_completed", "benchmark_started", "benchmark_failed"]
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_memory_and_observability_query_services_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = get_container()
    q_store = _FakeDashboardQueryStore()
    op_store = _FakeOperatorStore()
    container.register_instance("service_dashboard_query_store", q_store)
    container.register_instance("service_operator_store", op_store)
    assert isinstance(q_store, ServiceDashboardQueryStorePort)
    assert isinstance(op_store, ServiceOperatorStorePort)

    try:
        # 1. MemoryQueryService + PlaybookLedger
        assert len(await MemoryQueryService.get_reflections()) == 1
        assert len(await MemoryQueryService.get_lessons()) == 1
        assert len(await MemoryQueryService.get_playbooks()) == 1

        class _SearchHit:
            async def hybrid_search(self, **kwargs: Any) -> list[dict[str, Any]]:
                return [{"id": 99}]

        class _SearchEmpty:
            async def hybrid_search(self, **kwargs: Any) -> list[dict[str, Any]]:
                return []

        class _SearchErr:
            async def hybrid_search(self, **kwargs: Any) -> list[dict[str, Any]]:
                raise RuntimeError("hybrid fail")

        res_hit = await MemoryQueryService.search_memory(query="gold", search_engine=_SearchHit())
        assert res_hit["reflections"] == [{"id": 99}] and res_hit["total_matches"] == 2
        res_empty = await MemoryQueryService.search_memory(query="gold", search_engine=_SearchEmpty())
        assert res_empty["reflections"] == [{"id": 10}]
        res_err = await MemoryQueryService.search_memory(query="gold", search_engine=_SearchErr())
        assert res_err["reflections"] == [{"id": 10}]
        assert (await MemoryQueryService.search_memory(query="gold", search_engine=None))["reflections"] == [{"id": 10}]

        pb_dir = tmp_path / "pb_dir"
        monkeypatch.setattr(core_paths, "get_runtime_playbooks_dir", lambda: pb_dir)
        ledger = PlaybookLedger(str(pb_dir))
        h1 = ledger.record_mutation("xau_pb", "v1 content")
        ledger.record_mutation("xau_pb", "v2 content")
        assert len(MemoryQueryService.get_playbook_history("xau_pb")) == 2
        assert MemoryQueryService.rollback_playbook("xau_pb", target_hash=h1) is True

        # 2. ObservabilityQueryService
        monkeypatch.setattr(oq_mod, "ensure_infra_ports_registered", lambda: None)
        ObservabilityQueryService.reset_mcp_dispatcher()
        d1 = ObservabilityQueryService.get_mcp_dispatcher()
        d2 = ObservabilityQueryService.get_mcp_dispatcher()
        assert d1 is d2
        ObservabilityQueryService.reset_mcp_dispatcher()

        assert ObservabilityQueryService.get_context_tracker_summary()["tokens"] == 100

        skills_root = tmp_path / "skills_root"
        pb_tree_dir = skills_root / "skills" / "trading" / "playbooks"
        (pb_tree_dir / "xauusd_folder").mkdir(parents=True)
        (pb_tree_dir / "xauusd_folder" / "SKILL.md").write_text("[STATUS: STALE]\nRule", encoding="utf-8")
        (pb_tree_dir / "eurusd_guide.md").write_text("Active guide", encoding="utf-8")
        (pb_tree_dir / "unreadable.md").mkdir()  # triggers read_text OSError cleanly
        (pb_tree_dir / "archive").mkdir()
        (pb_tree_dir / "archive" / "old.md").write_text("archived", encoding="utf-8")
        (pb_tree_dir / "archive" / "old2.md").write_text("archived2", encoding="utf-8")

        tree_full = await ObservabilityQueryService.get_playbook_tree(skills_base_dir=skills_root)
        assert len(tree_full["children"]) >= 3

        no_arch_root = tmp_path / "no_arch"
        (no_arch_root / "skills" / "trading" / "playbooks").mkdir(parents=True)
        await ObservabilityQueryService.get_playbook_tree(skills_base_dir=no_arch_root)

        q_store.raise_playbook_tree = True
        empty_skills = tmp_path / "no_skills"
        tree_err = await ObservabilityQueryService.get_playbook_tree(skills_base_dir=empty_skills)
        assert tree_err["children"] == []
        q_store.raise_playbook_tree = False

        metrics = await ObservabilityQueryService.get_prompt_cache_metrics()
        assert len(metrics["cycles"]) == 2 and metrics["overall_hit_rate_pct"] == 50.0
        q_store.raise_cache = True
        assert (await ObservabilityQueryService.get_prompt_cache_metrics())["cycles"] == []
        q_store.raise_cache = False

        async def _fake_dq_rep(args: dict[str, Any], session: Any = None) -> dict[str, Any]:
            return {"score": 90}

        @dataclass
        class _Behavioral:
            total_trades: int = 0

        monkeypatch.setattr(ti_perf, "handle_get_decision_quality_report", _fake_dq_rep)
        monkeypatch.setattr(ta_mod, "diagnose_behavioral_biases", lambda trades: _Behavioral())
        dq_res = await ObservabilityQueryService.get_decision_quality_and_behavioral(days_back=14, symbol="EURUSD")
        assert dq_res["decision_quality"]["score"] == 90
    finally:
        ObservabilityQueryService.reset_mcp_dispatcher()
        container.reset()


@pytest.mark.asyncio
async def test_dashboard_analysis_and_query_services_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = get_container()
    i_store = _FakeDashboardIntelStore()
    q_store = _FakeDashboardQueryStore()
    op_store = _FakeOperatorStore()
    container.register_instance("service_dashboard_intel_store", i_store)
    container.register_instance("service_dashboard_query_store", q_store)
    container.register_instance("service_operator_store", op_store)

    try:
        # 1. DashboardAnalysisService
        assert _da_safe_json(None) is None
        assert _da_safe_json('{"k": 1}') == {"k": 1}
        assert _da_safe_json("plain") == "plain"
        assert len(await DashboardAnalysisService.get_analysis()) == 1

        i_store.dossier_bundle = None
        assert await DashboardAnalysisService.get_decision_dossier(analysis_id="missing") is None

        now = datetime.now(UTC)
        log = get_cycle_event_log()
        log.record_event("cycle-dossier-1", "stage1", {"ok": True})
        analysis_full = SimpleNamespace(
            id=1,
            symbol="XAUUSD",
            decision="buy",
            confidence=0.85,
            generated_at=now,
            market_regime_at_analysis="trending",
            price_at_analysis=2000.0,
            stop_loss=1990.0,
            take_profit=2020.0,
            invalidation_price=1985.0,
            invalidation="break low",
            rationale="strong setup",
            brief_id=5,
            brief_age_at_analysis_hours=1.5,
            confluence_score=9,
            priced_in_score=2,
            priced_in_override_justification="none",
            entry_zone='{"type":"limit"}',
            reevaluation_trigger='{"p":2010}',
            confluence_factors_json='["FVG","BOS"]',
            specialist_biases_json='{"macro":"bull"}',
            adr_at_analysis=20.0,
            ssvp_cds_score_at_analysis=0.75,
            debate_bull_thesis='"bull"',
            debate_bear_dissent='"bear"',
            debate_verdict=json.dumps({"verdict": "buy", "judge_reason": "aligned", "modified": True}),
            debate_reason="override reason",
            was_debate_modified=True,
            arbitration_reason="consensus",
            execution_status=None,
            execution_notes="ok",
            risk_multiplier=1.0,
            was_ssvp_suppressed=False,
            decision_source="hybrid",
            context_snapshot_id="cycle-dossier-1",
        )
        i_store.dossier_bundle = {
            "analysis": analysis_full,
            "brief": SimpleNamespace(
                id=5,
                risk_sentiment="risk_on",
                volatility_regime="low",
                structured_json='{"dxy_bias":"bearish"}',
                content_markdown="md",
                generated_at=now,
            ),
            "position": SimpleNamespace(
                id=2,
                mt5_ticket=123,
                direction="buy",
                volume=0.1,
                entry_price=2000.0,
                sl=1990.0,
                tp=2020.0,
                slippage_pips=0.2,
                pnl=50.0,
                status="open",
                opened_at=now,
            ),
            "paper": SimpleNamespace(
                id=3, direction="buy", entry_price=2000.0, pnl_pct=1.2, exit_reason="tp_hit", opened_at=now
            ),
            "triggers": [
                SimpleNamespace(
                    id=4, trigger_type="limit", status="pending", condition_json="{}", created_at=now, fired_at=now
                )
            ],
            "signals": [
                SimpleNamespace(
                    id=6,
                    action="BUY",
                    status="executed",
                    mt5_ticket=123,
                    error_message=None,
                    created_at=now,
                    executed_at=now,
                )
            ],
        }
        dos1 = await DashboardAnalysisService.get_decision_dossier(analysis_id="1")
        assert dos1 is not None and dos1["stage3_debate"]["judge_verdict"] == "buy"

        # Minimal dossier with bad debate_verdict JSON & None optional fields
        analysis_min = SimpleNamespace(
            id=2,
            symbol="EURUSD",
            decision="wait",
            confidence=0.0,
            generated_at=None,
            market_regime_at_analysis=None,
            price_at_analysis=1.1,
            stop_loss=None,
            take_profit=None,
            invalidation_price=None,
            invalidation=None,
            rationale=None,
            brief_id=None,
            brief_age_at_analysis_hours=None,
            confluence_score=None,
            priced_in_score=None,
            priced_in_override_justification=None,
            entry_zone=None,
            reevaluation_trigger=None,
            confluence_factors_json='"not-list"',
            specialist_biases_json='"not-dict"',
            adr_at_analysis=None,
            ssvp_cds_score_at_analysis=None,
            debate_bull_thesis=None,
            debate_bear_dissent=None,
            debate_verdict="raw_verdict_not_json",
            debate_reason=None,
            was_debate_modified=False,
            arbitration_reason=None,
            execution_status=None,
            execution_notes=None,
            risk_multiplier=None,
            was_ssvp_suppressed=False,
            decision_source=None,
            context_snapshot_id=None,
        )
        i_store.dossier_bundle = {
            "analysis": analysis_min,
            "brief": None,
            "position": None,
            "paper": None,
            "triggers": [],
            "signals": [],
        }
        dos2 = await DashboardAnalysisService.get_decision_dossier(analysis_id="2")
        assert (
            dos2 is not None
            and dos2["stage5_execution"]["position"] is None
            and dos2["stage3_debate"]["judge_verdict"] == "raw_verdict_not_json"
        )

        analysis_dict_verdict = SimpleNamespace(**{**vars(analysis_min), "debate_verdict": {"verdict": "sell"}})
        i_store.dossier_bundle = {
            "analysis": analysis_dict_verdict,
            "brief": None,
            "position": None,
            "paper": None,
            "triggers": [],
            "signals": [],
        }
        dos3 = await DashboardAnalysisService.get_decision_dossier(analysis_id="3")
        assert dos3 is not None and dos3["stage3_debate"]["judge_verdict"] == "sell"

        dist = await DashboardAnalysisService.get_decision_distribution()
        assert dist["EURUSD"]["total"] == 4
        assert (await DashboardAnalysisService.get_debate_outcomes())["total"] == 1
        assert (await DashboardAnalysisService.get_mt5_signals())["executed_count"] == 1
        assert (await DashboardAnalysisService.get_trade_triggers())["total"] == 1

        # 2. DashboardQueryService
        assert parse_iso_datetime(None) is None
        assert parse_iso_datetime(now).tzinfo is not None
        assert parse_iso_datetime(now.replace(tzinfo=None)).tzinfo is not None
        assert parse_iso_datetime(date(2026, 1, 1)).year == 2026
        assert parse_iso_datetime("2026-01-01T00:00:00Z").tzinfo is not None
        assert parse_iso_datetime("2026-01-01T00:00:00").tzinfo is not None
        assert parse_iso_datetime("not-iso") is None
        assert parse_iso_datetime(123) is None

        await DashboardQueryService.record_activity(category="c", description="d", actor="a")
        q_store.raise_activity = True
        await DashboardQueryService.record_activity(category="c", description="d", actor="a")
        q_store.raise_activity = False

        hb_dir = tmp_path / "mt5_common"
        hb_dir.mkdir()
        hb_file = hb_dir / "ea_heartbeat.txt"
        hb_file.write_text(f"{int(now.timestamp())}|ok", encoding="utf-8")
        monkeypatch.setenv("MT5_COMMON_FILES_PATH", str(hb_dir))
        assert (await DashboardQueryService.get_health(start_time=now.timestamp() - 10))["mt5_connected"] is True

        hb_file.write_text("bad-ts", encoding="utf-8")
        q_store.db_healthy = False
        assert (await DashboardQueryService.get_health(start_time=now.timestamp() - 10))["status"] == "degraded"

        # Also exercise get_health on missing MT5_COMMON_FILES_PATH (both nt & non-nt branches) & diagnostics heartbeat
        monkeypatch.delenv("MT5_COMMON_FILES_PATH", raising=False)
        diag_appdata = tmp_path / "appdata"
        diag_common = diag_appdata / "MetaQuotes" / "Terminal" / "Common" / "Files"
        diag_common.mkdir(parents=True)
        (diag_common / "ea_heartbeat.txt").write_text(f"{int(now.timestamp())}|diag", encoding="utf-8")
        monkeypatch.setenv("APPDATA", str(diag_appdata))
        import os as _os

        if _os.name != "nt":
            monkeypatch.setattr(
                "monika.application.services.dashboard_query_service.os",
                SimpleNamespace(
                    name="nt",
                    getenv=_os.getenv,
                    path=SimpleNamespace(
                        expandvars=lambda s: s.replace("%APPDATA%", str(diag_appdata)).replace("\\", "/")
                    ),
                ),
            )
        await DashboardQueryService.get_health(start_time=now.timestamp() - 5)
        for env_k in (
            "GEMINI_API_KEY",
            "GEMINI_PAID_API_KEY",
            "GEMINI_API_KEYS",
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "OPENROUTER_API_KEY",
            "OPENROUTER_PAID_API_KEY",
            "OPENROUTER_FREE_API_KEYS",
            "OPENROUTER_API_KEYS",
            "DEEPSEEK_API_KEY",
            "GROQ_API_KEY",
            "GROQ_API_KEYS",
            "XAI_API_KEY",
            "TYPESAFE_API_KEY",
            "TYPESAFE_API_KEYS",
            "NINEROUTER_API_KEY",
            "ZAI_API_KEY",
            "OPENCODE_API_KEY",
            "OPENCODE_ZEN_API_KEY",
            "ANTIGRAVITY_API_KEY",
            "ANTIGRAVITY_GEMINI_API_KEY",
            "OLLAMA_BASE_URL",
        ):
            monkeypatch.delenv(env_k, raising=False)
        from monika.core.models.store import ModelCatalogStore

        for _pspec in ModelCatalogStore.get_instance().get_snapshot().document.providers.values():
            for _env_n in (_pspec.api_key_env, *_pspec.fallback_api_key_envs, _pspec.base_url_env):
                if _env_n:
                    monkeypatch.delenv(_env_n, raising=False)
        monkeypatch.setenv("GEMINI_API_KEYS", "your_gemini_api_key_here")
        assert (await DashboardQueryService.get_health_diagnostics(start_time=now.timestamp() - 5))[
            "llm_api_available"
        ] is False
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-real-key")
        monkeypatch.setenv("GEMINI_API_KEYS", "your_gemini_api_key_here,real-gem-key")
        diag = await DashboardQueryService.get_health_diagnostics(start_time=now.timestamp() - 5)
        assert diag["mt5_connected"] is True and diag["api_cost_ytd_usd"] == 1.2346
        assert diag["llm_api_available"] is True
        assert "anthropic" in diag["active_llm_providers"] and "gemini" in diag["active_llm_providers"]
        (diag_common / "ea_heartbeat.txt").write_text("corrupt", encoding="utf-8")
        await DashboardQueryService.get_health_diagnostics(start_time=now.timestamp() - 5)
        (diag_common / "ea_heartbeat.txt").unlink()
        diag_no_hb = await DashboardQueryService.get_health_diagnostics(start_time=now.timestamp() - 5)
        assert diag_no_hb["mt5_connected"] is False

        monkeypatch.setattr(
            "monika.application.services.dashboard_query_service.os",
            SimpleNamespace(name="posix", getenv=_os.getenv, path=_os.path),
        )
        await DashboardQueryService.get_health(start_time=now.timestamp() - 5)

        summary0 = await DashboardQueryService.get_llm_quota_summary()
        assert summary0["slots"]["gemini:flash"]["pct_used"] == 5.0
        assert "bad_slot" not in summary0["slots"]
        orig_gq = q_store.get_llm_quota_usage

        async def _rich_gq(*, tx_opener: Optional[object] = None) -> dict[str, object]:
            base = await orig_gq(tx_opener=tx_opener)
            models_payload: dict[str, object] = {
                "gemini-3.5-flash-lite": {"used": 400, "remaining": 11600, "max_rpd": 12000},
                "bad_entry": "ignored",
            }
            base["models"] = models_payload
            base["pool"] = {"total_keys": 25, "healthy_keys": 24, "forbidden_keys": 1, "date_pt": "2026-11-30"}
            return base

        monkeypatch.setattr(q_store, "get_llm_quota_usage", _rich_gq)
        rich_summary = await DashboardQueryService.get_llm_quota_summary()
        assert rich_summary["models"]["gemini-3.5-flash-lite"]["pct_used"] == 3.3
        assert "bad_entry" not in rich_summary["models"]
        assert rich_summary["pool"]["healthy_keys"] == 24

        # Empty/non-dict slots branch
        async def _empty_gq(*, tx_opener: Optional[object] = None) -> dict[str, object]:
            return {"slots": None, "models": None}

        monkeypatch.setattr(q_store, "get_llm_quota_usage", _empty_gq)
        empty_summary = await DashboardQueryService.get_llm_quota_summary()
        assert empty_summary["slots"] == {} and empty_summary["models"] == {}
        monkeypatch.setattr(q_store, "get_llm_quota_usage", orig_gq)
        assert len(await DashboardQueryService.get_vix_history()) == 1
        assert (await DashboardQueryService.get_latest_brief())["brief"] is not None
        q_store.latest_brief = None
        assert (await DashboardQueryService.get_latest_brief())["brief"] is None

        # get_overview variations
        class _Mt5AcctOk:
            async def get_account_info(self) -> dict[str, float]:
                return {"equity": 10500.0, "balance": 10000.0}

        class _Mt5AcctZero:
            async def get_account_info(self) -> dict[str, float]:
                return {"equity": 0.0, "balance": 0.0}

        class _Mt5AcctNotDict:
            async def get_account_info(self) -> str:
                return "not-dict"

        class _Mt5AcctErr:
            async def get_account_info(self) -> dict[str, float]:
                raise RuntimeError("acct boom")

        monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
        (tmp_path / "kill_switch.flag").write_text("1", encoding="utf-8")
        q_store.overview_snap = {
            "balance_cfg": "bad",
            "risk": {"starting_balance": "bad", "daily_pnl": None, "current_drawdown": None, "trading_paused": False},
            "pos_count": 2,
        }
        ov1 = await DashboardQueryService.get_overview(
            mt5_client=_Mt5AcctOk(), settings={"trading": {"paper_trading": {"enabled": False}}}
        )
        assert ov1["agent_status"] == "halted" and ov1["is_live"] is True and ov1["account_balance"] == 10000.0

        q_store.overview_snap = {
            "balance_cfg": None,
            "risk": {"starting_balance": -5.0, "daily_pnl": None, "current_drawdown": None},
        }
        await DashboardQueryService.get_overview(
            mt5_client=_Mt5AcctNotDict(), settings={"paper_trading": {"enabled": True}}
        )
        await DashboardQueryService.get_overview(
            mt5_client=_Mt5AcctZero(), settings={"paper_trading": {"enabled": True}}
        )
        q_store.overview_snap = {"balance_cfg": "5000", "risk": None}
        await DashboardQueryService.get_overview(mt5_client=_Mt5AcctOk(), settings={"paper_trading": {"enabled": True}})

        (tmp_path / "kill_switch.flag").unlink()
        q_store.overview_snap = {
            "balance_cfg": "5000",
            "risk": {"starting_balance": "5000", "daily_pnl": 50.0, "current_drawdown": 10.0, "trading_paused": True},
            "sys_paused_cfg": False,
        }
        ov2 = await DashboardQueryService.get_overview(mt5_client=_Mt5AcctErr(), settings=None)
        assert ov2["agent_status"] == "paused" and ov2["account_equity"] == 5050.0

        q_store.overview_snap = {
            "balance_cfg": None,
            "risk": {"starting_balance": "4000", "daily_pnl": 10.0, "current_drawdown": 0.0},
        }
        ov3 = await DashboardQueryService.get_overview(mt5_client=None, settings={"paper_trading": {"enabled": True}})
        assert ov3["agent_status"] == "active" and ov3["account_balance"] == 4000.0

        monkeypatch.setattr(
            "monika.core.config.settings.load_settings", lambda: (_ for _ in ()).throw(RuntimeError("cfg boom"))
        )
        await DashboardQueryService.get_overview(mt5_client=None, settings=None)

        async def _fake_stats(sess: Any) -> dict[str, Any]:
            return {"total": 5}

        async def _fake_factors(sess: Any, days_back: int = 60) -> dict[str, Any]:
            return {"f": 1}

        monkeypatch.setattr(pt_mod.PaperTracker, "get_statistics", lambda self, s: _fake_stats(s))
        monkeypatch.setattr(at_mod, "compute_factor_effectiveness", _fake_factors)
        assert (await DashboardQueryService.get_paper_trading_stats())["total"] == 5
        assert len(await DashboardQueryService.get_activity()) == 1
        assert (await DashboardQueryService.get_factor_analysis())["f"] == 1

        q_store.edge_records = {
            7: [],
            14: [
                {
                    "entry_price": 100.0,
                    "stop_loss": 90.0,
                    "exit_price": 120.0,
                    "exit_reason": "tp_hit",
                    "direction": "buy",
                    "holding_hours": 4.0,
                },
                {
                    "entry_price": 100.0,
                    "stop_loss": 110.0,
                    "exit_price": 80.0,
                    "exit_reason": "tp_hit",
                    "direction": "sell",
                    "holding_hours": None,
                },
                {
                    "entry_price": 100.0,
                    "stop_loss": 100.0,
                    "exit_price": 100.0,
                    "exit_reason": "tp_hit",
                    "direction": "buy",
                },
                {
                    "entry_price": None,
                    "stop_loss": None,
                    "exit_price": None,
                    "exit_reason": "sl_hit",
                    "direction": "buy",
                },
            ],
            30: [
                {
                    "entry_price": 100.0,
                    "stop_loss": 90.0,
                    "exit_price": 90.0,
                    "exit_reason": "sl_hit",
                    "direction": "buy",
                },
            ],
        }
        edge = await DashboardQueryService.get_edge_metrics()
        assert edge["alert"] is True and edge["edge_metrics"]["7d"]["insufficient_data"] is True

        q_store.analysis_quality = {
            "analyses": [
                {"confluence_score": None, "priced_in_score": None},
                {"confluence_score": 11, "priced_in_score": 2},
                {"confluence_score": 8, "priced_in_score": 3},
                {"confluence_score": 5, "priced_in_score": 4},
            ],
            "closed_exit_reasons": ["tp_hit", "sl_hit"],
        }
        aq1 = await DashboardQueryService.get_analysis_quality_realtime()
        assert aq1["win_rate_pct"] == 50.0 and aq1["confluence_score_distribution"] == {
            "high": 1,
            "medium": 1,
            "low": 1,
        }
        q_store.analysis_quality = {"analyses": "bad", "closed_exit_reasons": "bad"}
        aq2 = await DashboardQueryService.get_analysis_quality_realtime()
        assert aq2["win_rate_pct"] is None

        q_store.ssvp_pair = ('{"result": {"is_cds_predictive": false}}', '{"thr": 0.5}')
        assert (await DashboardQueryService.get_ssvp_health())["status"] == "warning"
        q_store.ssvp_pair = ("{bad", "{bad")
        assert (await DashboardQueryService.get_ssvp_health())["status"] == "healthy"
        q_store.ssvp_pair = (None, None)
        assert (await DashboardQueryService.get_ssvp_health())["status"] == "healthy"
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_intelligence_query_service_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    i_store = _FakeDashboardIntelStore()
    op_store = _FakeOperatorStore()
    container.register_instance("service_dashboard_intel_store", i_store)
    container.register_instance("service_operator_store", op_store)

    try:
        assert len(await IntelligenceQueryService.get_calendar_events()) == 1
        assert len(await IntelligenceQueryService.get_upcoming_events()) == 1
        assert len(await IntelligenceQueryService.get_cot_reports()) == 1
        assert len(await IntelligenceQueryService.get_classified_news()) == 1

        i_store.sentiment_items = [
            ("USD, EUR", "Bullish outlook"),
            ("EUR", "Negative pressure"),
            ("JPY", "Neutral wait"),
            (None, None),
        ]
        sent = await IntelligenceQueryService.get_aggregated_sentiment()
        assert sent["currencies"]["USD"]["bullish"] == 1 and sent["currencies"]["EUR"]["bearish"] == 1

        monkeypatch.setattr(
            QuantTearsheetGenerator,
            "generate_from_trades",
            staticmethod(
                lambda trades, initial_equity=10000.0: SimpleNamespace(
                    initial_equity=10000.0,
                    final_equity=10500.0,
                    total_net_pnl=500.0,
                    total_return_pct=5.0,
                    annualized_return_pct=12.0,
                    annualized_sharpe=1.5,
                    annualized_sortino=2.0,
                    calmar_ratio=1.2,
                    gain_to_pain_ratio=1.8,
                    max_drawdown_pct=3.0,
                    current_drawdown_pct=0.5,
                    total_trades=10,
                    winning_trades=7,
                    losing_trades=3,
                    win_rate_pct=70.0,
                    profit_factor=2.1,
                    payoff_ratio=1.4,
                    expectancy_r=0.5,
                    expectancy_usd=50.0,
                    generated_at="2026-01-01T00:00:00Z",
                )
            ),
        )
        assert (await IntelligenceQueryService.get_latest_tearsheet())["total_trades"] == 10

        i_store.fedwatch = (
            [
                {
                    "id": 1,
                    "meeting_date": "2026-06",
                    "probabilities_json": '{"current_rate_ref": 0.0525}',
                    "fetched_at": "t",
                },
                {
                    "id": 2,
                    "meeting_date": "2026-07",
                    "probabilities_json": '{"current_rate_ref": null}',
                    "fetched_at": "t",
                },
                {
                    "id": 3,
                    "meeting_date": "2026-08",
                    "probabilities_json": '{"current_rate_ref": 4.25}',
                    "fetched_at": "t",
                },
                {"id": 4, "meeting_date": "2026-09", "probabilities_json": "{bad", "fetched_at": "t"},
                {"id": 5, "meeting_date": "2026-10", "probabilities_json": None, "fetched_at": "t"},
            ],
            [{"bank": "FED", "current_rate": "4.5"}],
        )
        fw = await IntelligenceQueryService.get_market_fedwatch()
        assert fw["fedwatch"][0]["probabilities"]["current_rate_ref"] == 5.25
        assert fw["fedwatch"][1]["probabilities"]["current_rate_ref"] == 4.5
        assert fw["fedwatch"][2]["probabilities"]["current_rate_ref"] == 4.25

        i_store.yields = (
            [
                {"tenor": "10Y", "yield_percent": 3.8, "date": "2026-01-01"},
                {"tenor": "10Y", "yield_percent": 3.9, "date": "2026-01-01"},
                {"tenor": "2Y", "yield_percent": 4.2, "date": "2026-01-01"},
                {"tenor": "CUSTOM", "yield_percent": 4.0, "date": "2026-01-01"},
            ],
            [{"country": "US", "yield": 4.0}],
        )
        yld = await IntelligenceQueryService.get_market_yields()
        assert yld["is_inverted"] is True and yld["spread_2s10s"] == -0.4

        i_store.yields = ([{"tenor": "10Y", "yield_percent": 4.0, "date": "2026-01-01"}], [])
        assert (await IntelligenceQueryService.get_market_yields())["spread_2s10s"] is None

        i_store.config_vals["fear_greed_latest"] = '{"current_value": 72}'
        assert (await IntelligenceQueryService.get_market_fear_greed())["current_value"] == 72
        i_store.config_vals["fear_greed_latest"] = "[1, 2]"
        assert (await IntelligenceQueryService.get_market_fear_greed())["current_value"] == 50
        i_store.config_vals["fear_greed_latest"] = "{bad"
        assert (await IntelligenceQueryService.get_market_fear_greed())["current_value"] == 50
        del i_store.config_vals["fear_greed_latest"]
        assert (await IntelligenceQueryService.get_market_fear_greed())["current_value"] == 50

        i_store.config_vals["binance_sentiment_latest"] = json.dumps(
            {"ratios": {"BTC": {"long_percent": 60, "short_percent": 40}, "NONE": {"x": 1}, "BAD": "x"}}
        )
        i_store.config_vals["myfxbook_sentiment_latest"] = json.dumps(
            {"ratios": {"EUR": {"long_pct": 55, "short_pct": 45}}}
        )
        i_store.config_vals["fxssi_sentiment_latest"] = "{bad"
        comp = await IntelligenceQueryService.get_market_sentiment_composite()
        assert comp["crypto"]["ratios"]["BTC"]["long_pct"] == 60
        assert comp["forex_myfxbook"]["ratios"]["EUR"]["long_percent"] == 55
        assert comp["forex_fxssi"] is None
        del i_store.config_vals["fxssi_sentiment_latest"]
        i_store.config_vals["binance_sentiment_latest"] = json.dumps({"ratios": "not-dict"})
        assert (await IntelligenceQueryService.get_market_sentiment_composite())["forex_fxssi"] is None

        skills_dir = tmp_path / "cryst_skills"
        monkeypatch.setattr(sc_mod.SkillCrystallizer, "SKILLS_DIR", skills_dir)
        skills_dir.mkdir(parents=True)
        (skills_dir / "crystallized_xauusd_breakout.md").write_text(
            "---\nname: xau_brk\nwin_count: 3\n---\nBody", encoding="utf-8"
        )
        (skills_dir / "crystallized_eurusd_plain.md").write_text("No frontmatter", encoding="utf-8")
        (skills_dir / "crystallized_gbpusd_open.md").write_text("---\nname: unclosed", encoding="utf-8")
        (skills_dir / "bad_dir.md").mkdir()  # triggers read_text OSError cleanly
        i_store.config_prefix = {
            "skill_attribution_crystallized_xauusd_breakout": '{"status": "deprecated"}',
            "skill_attribution_bad": "{bad",
        }
        cryst = await IntelligenceQueryService.get_crystallized_skills()
        assert cryst["total"] == 3

        skills_missing = tmp_path / "missing_skills_dir"
        monkeypatch.setattr(sc_mod.SkillCrystallizer, "SKILLS_DIR", skills_missing)

        # Note __init__ creates SKILLS_DIR; test missing by monkeypatching Path.exists via non-created subclass/dir removal after init? Better: unlink/rmdir in monkeypatched init!
        class _MissingDirCryst:
            SKILLS_DIR = tmp_path / "never_created"

        monkeypatch.setattr(sc_mod, "SkillCrystallizer", _MissingDirCryst)
        assert (await IntelligenceQueryService.get_crystallized_skills())["total"] == 0

        i_store.config_vals["skill_attribution_s1"] = '{"wins_count": 4}'
        assert (await IntelligenceQueryService.get_skill_stats("s1"))["wins_count"] == 4
        i_store.config_vals["skill_attribution_s1"] = "[]"
        assert (await IntelligenceQueryService.get_skill_stats("s1"))["skill_name"] == "s1"
        i_store.config_vals["skill_attribution_s1"] = "{bad"
        assert (await IntelligenceQueryService.get_skill_stats("s1"))["skill_name"] == "s1"
        assert (await IntelligenceQueryService.get_skill_stats("missing"))["skill_name"] == "missing"

        class _LiveCryst:
            def __init__(self) -> None:
                self.dep_ret = True

            async def curate_and_prune_skills(self, session: Any) -> list[str]:
                return ["old_skill"]

            def deprecate_skill(self, clean_name: str, reason: str = "") -> bool:
                return clean_name == "ok_skill"

            async def evaluate_and_crystallize(
                self, session: Any, symbol: Optional[str] = None
            ) -> list[dict[str, Any]]:
                return [{"name": "new_skill"}]

        monkeypatch.setattr(sc_mod, "SkillCrystallizer", _LiveCryst)
        monkeypatch.setattr(
            "monika.application.services.intelligence_query_service.broadcast_live_event", lambda ev, pl: _noop_coro()
        )
        assert (await IntelligenceQueryService.curate_crystallized_skills())["pruned_count"] == 1
        assert (await IntelligenceQueryService.deprecate_crystallized_skill("ok_skill", "stale"))[
            "status"
        ] == "deprecated"
        assert (await IntelligenceQueryService.deprecate_crystallized_skill("miss_skill", ""))["status"] == "failed"
        assert (await IntelligenceQueryService.crystallize_skills_now("XAUUSD"))["count"] == 1
    finally:
        container.reset()


async def _noop_coro() -> None:
    return None


@pytest.mark.asyncio
async def test_dashboard_trading_service_and_risk_approvals_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    dt_store = _FakeDashboardTradingStore()
    op_store = _FakeOperatorStore()
    m_store = _FakeMarketStoreMinimal()
    t_store = _FakeTradingStoreMinimal(
        [
            SimpleNamespace(
                id=1,
                action="BUY",
                symbol="EURUSD",
                params_json='{"is_paper": true}',
                requested_by="op",
                approved_by="rg",
                result='{"strategy_id": "s1"}',
                timestamp=datetime.now(UTC),
            ),
            SimpleNamespace(
                id=2,
                action="SELL",
                symbol="XAUUSD",
                params_json='{"source_strategy_id": "s2"}',
                requested_by="op",
                approved_by="rg",
                result='{"is_paper": false}',
                timestamp=None,
            ),
            SimpleNamespace(
                id=3,
                action="HOLD",
                symbol="GBPUSD",
                params_json="{bad",
                requested_by="op",
                approved_by=None,
                result="plain",
                timestamp=None,
            ),
            SimpleNamespace(
                id=4,
                action="NONE",
                symbol="USDJPY",
                params_json=None,
                requested_by="op",
                approved_by=None,
                result=None,
                timestamp=None,
            ),
        ]
    )
    container.register_instance("service_dashboard_trading_store", dt_store)
    container.register_instance("service_operator_store", op_store)
    container.register_instance("service_market_store", m_store)
    container.register_instance("service_trading_store", t_store)
    assert isinstance(dt_store, ServiceDashboardTradingStorePort)

    try:
        now = datetime.now(UTC)

        class _Mt5Quotes:
            async def get_current_price(self, sym: str) -> Optional[dict[str, float]]:
                if sym == "ERR":
                    raise RuntimeError("quote err")
                if sym == "GBPUSD":
                    return None
                return {"bid": 1.12, "ask": 1.13}

        dt_store.recent_positions = [
            SimpleNamespace(
                id=1,
                mt5_ticket=101,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                initial_volume=0.1,
                entry_price=1.10,
                sl=1.09,
                tp=1.15,
                opened_at=now,
                closed_at=None,
                status="open",
                pnl=15.0,
                is_paper=True,
                source_strategy_id="s1",
                decision_source="ai",
                pair_group_id=None,
                trailing_override_json='{"enabled": true}',
                mae_pips=2.0,
                mfe_pips=5.0,
                slippage_pips=0.1,
            ),
            SimpleNamespace(
                id=2,
                mt5_ticket=102,
                symbol="ERR",
                direction="sell",
                volume=0.2,
                initial_volume=0.2,
                entry_price=1.20,
                sl=None,
                tp=None,
                opened_at=None,
                closed_at=now,
                status="open",
                pnl=None,
                is_paper=False,
                pair_group_id="g1",
                trailing_override_json="{bad",
                mae_pips=None,
                mfe_pips=None,
                slippage_pips=0.0,
            ),
            SimpleNamespace(
                id=3,
                mt5_ticket=103,
                symbol="GBPUSD",
                direction="buy",
                volume=0.1,
                initial_volume=0.1,
                entry_price=1.25,
                sl=None,
                tp=None,
                opened_at=None,
                closed_at=None,
                status="open",
                pnl=0.0,
                is_paper=True,
                pair_group_id=None,
                trailing_override_json=None,
                mae_pips=None,
                mfe_pips=None,
                slippage_pips=0.0,
            ),
        ]
        pos_list = await DashboardTradingService.get_positions(status="open", mt5_client=_Mt5Quotes())
        assert (
            len(pos_list) == 3
            and pos_list[0]["price_current"] == 1.12
            and pos_list[1]["trailing_override"] == "{bad"
            and pos_list[2]["trailing_override"] is None
        )
        await DashboardTradingService.get_positions(status="closed", mt5_client=None)

        # close_position variants
        assert (
            await DashboardTradingService.close_position(
                ticket=None, position_id=None, volume=None, percentage=None, reason="r"
            )
        )[0] == 400
        assert (
            await DashboardTradingService.close_position(
                ticket=None, position_id=999, volume=None, percentage=None, reason="r"
            )
        )[0] == 404

        paper_pos = SimpleNamespace(id=10, mt5_ticket=None, symbol="EURUSD", volume=0.02, is_paper=True)
        dt_store.pos_by_id[10] = paper_pos
        dt_store.pos_by_id[12] = SimpleNamespace(id=12, mt5_ticket=200, symbol="EURUSD", volume=0.02, is_paper=False)

        class _ExecSvc:
            def __init__(self, reject: bool = False) -> None:
                self.reject = reject

            async def close_paper_position(self, session: Any, pos: Any, **kwargs: Any) -> dict[str, Any]:
                return {"success": True}

            async def close_position_by_ticket(self, **kwargs: Any) -> dict[str, Any]:
                return {"success": not self.reject}

            async def modify_position_sl_tp(self, **kwargs: Any) -> Any:
                return {"success": False, "error": "not found here"} if self.reject else {"success": True}

            async def apply_immediate_breakeven(self, **kwargs: Any) -> dict[str, Any]:
                return {"moved": 1}

            async def close_positions_batch(self, **kwargs: Any) -> dict[str, Any]:
                return {"closed": len(kwargs["tickets"])}

            async def execute_by_analysis_id(self, aid: int) -> Any:
                return SimpleNamespace(
                    executed=not self.reject, mt5_ticket=555, risk_rejection_reasons=["risk halt"], mt5_error="err"
                )

            async def execute_analysis(self, session: Any, analysis: Any) -> Any:
                return SimpleNamespace(
                    executed=True, mt5_ticket=777, executed_price=1.1, executed_lots=0.1, mt5_error=None
                )

        assert (
            await DashboardTradingService.close_position(
                ticket=None, position_id=10, volume=None, percentage=10.0, reason="small"
            )
        )[0] == 422
        assert (
            await DashboardTradingService.close_position(
                ticket=None, position_id=10, volume=None, percentage=50.0, reason="half", exec_svc=_ExecSvc()
            )
        )[0] == 200
        assert (
            await DashboardTradingService.close_position(
                ticket=None, position_id=10, volume=0.01, percentage=None, reason="paper_fixed", exec_svc=_ExecSvc()
            )
        )[0] == 200
        assert (
            await DashboardTradingService.close_position(
                ticket=None, position_id=12, volume=None, percentage=None, reason="live_id", exec_svc=_ExecSvc()
            )
        )[0] == 200

        dt_store.pos_by_ticket[200] = SimpleNamespace(
            id=11, mt5_ticket=200, symbol="EURUSD", volume=0.02, is_paper=True
        )
        assert (
            await DashboardTradingService.close_position(
                ticket=200, position_id=None, volume=None, percentage=10.0, reason="small"
            )
        )[0] == 422
        assert (
            await DashboardTradingService.close_position(
                ticket=200, position_id=None, volume=None, percentage=50.0, reason="exec", exec_svc=_ExecSvc()
            )
        )[0] == 200
        assert (
            await DashboardTradingService.close_position(
                ticket=200, position_id=None, volume=None, percentage=None, reason="exec_no_vol", exec_svc=_ExecSvc()
            )
        )[0] == 200
        assert (
            await DashboardTradingService.close_position(
                ticket=998, position_id=None, volume=None, percentage=50.0, reason="no_pos_pct", exec_svc=_ExecSvc()
            )
        )[0] == 200

        monkeypatch.setattr(
            TradingService, "close_position", classmethod(lambda cls, **kw: _ret_coro(kw["ticket"] == 200))
        )
        assert (
            await DashboardTradingService.close_position(
                ticket=200, position_id=None, volume=0.01, percentage=None, reason="ok"
            )
        )[0] == 200
        assert (
            await DashboardTradingService.close_position(
                ticket=201, position_id=None, volume=None, percentage=None, reason="miss"
            )
        )[0] == 404

        # breakeven_position & bulk_breakeven & set_trailing_override
        assert (await DashboardTradingService.breakeven_position(ticket=999))[0] == 404
        dt_store.pos_by_ticket[301] = SimpleNamespace(entry_price=1.10, sl=1.12, tp=1.20, direction="buy")
        assert (await DashboardTradingService.breakeven_position(ticket=301))[1]["body"]["status"] == "skipped"
        dt_store.pos_by_ticket[302] = SimpleNamespace(entry_price=1.10, sl=1.08, tp=1.20, direction="sell")
        assert (await DashboardTradingService.breakeven_position(ticket=302))[1]["body"]["status"] == "skipped"
        dt_store.pos_by_ticket[303] = SimpleNamespace(entry_price=1.10, sl=1.05, tp=1.20, direction="buy")
        assert (await DashboardTradingService.breakeven_position(ticket=303, exec_svc=_ExecSvc(reject=True)))[0] == 400
        assert (await DashboardTradingService.breakeven_position(ticket=303, exec_svc=_ExecSvc(reject=False)))[0] == 200
        monkeypatch.setattr(
            TradingService, "modify_position", classmethod(lambda cls, **kw: _ret_coro(kw["sl"] is not None))
        )
        assert (await DashboardTradingService.breakeven_position(ticket=303))[0] == 200
        dt_store.pos_by_ticket[304] = SimpleNamespace(entry_price=0.0, sl=None, tp=None, direction="buy")
        monkeypatch.setattr(TradingService, "modify_position", classmethod(lambda cls, **kw: _ret_coro(False)))
        assert (await DashboardTradingService.breakeven_position(ticket=304))[0] == 400

        assert (await DashboardTradingService.bulk_breakeven(only_profit=True, symbol="EURUSD", exec_svc=_ExecSvc()))[
            "moved"
        ] == 1
        assert (await DashboardTradingService.bulk_breakeven(only_profit=False, symbol=None, guardian=_ExecSvc()))[
            "moved"
        ] == 1
        monkeypatch.setattr(TradingService, "bulk_breakeven", classmethod(lambda cls, **kw: _ret_coro({"moved": 2})))
        assert (await DashboardTradingService.bulk_breakeven(only_profit=False, symbol=None))["moved"] == 2
        monkeypatch.setattr(TradingService, "set_trailing_override", classmethod(lambda cls, **kw: _ret_coro(True)))
        assert (
            await DashboardTradingService.set_trailing_override(
                ticket=1, override_data={"enabled": True}, reset_to_default=False
            )
            is True
        )

        # close_batch
        assert (await DashboardTradingService.close_batch(tickets=None, symbol=None, filter_type="bogus", reason=""))[
            0
        ] == 422

        class _Mt5BatchQuotes:
            async def get_current_price(self, sym: str) -> Optional[dict[str, float]]:
                if sym == "ERR":
                    raise RuntimeError("quote err")
                if sym == "NONEQ":
                    return None
                if sym == "NOPX":
                    return {"other": 1.0}
                return {"bid": 1.12, "ask": 1.13}

        dt_store.open_positions = [
            SimpleNamespace(mt5_ticket=1, symbol="EURUSD", direction="buy", entry_price=1.10, pnl=10.0),
            SimpleNamespace(mt5_ticket=2, symbol="EURUSD", direction="sell", entry_price=1.15, pnl=None),
            SimpleNamespace(mt5_ticket=3, symbol="NOPX", direction="buy", entry_price=1.20, pnl=None),
            SimpleNamespace(mt5_ticket=None, symbol="GBPUSD", direction="buy", entry_price=1.20, pnl=-5.0),
            SimpleNamespace(mt5_ticket=4, symbol="ERR", direction="buy", entry_price=1.20, pnl=None),
            SimpleNamespace(mt5_ticket=5, symbol="NONEQ", direction="buy", entry_price=1.20, pnl=None),
        ]
        assert (
            await DashboardTradingService.close_batch(
                tickets=None,
                symbol="EURUSD",
                filter_type="profit",
                reason="r",
                mt5_client=_Mt5BatchQuotes(),
                emergency=_ExecSvc(),
            )
        )[1]["tickets"] == [1, 2]
        assert (
            await DashboardTradingService.close_batch(
                tickets=None, symbol=None, filter_type="loss", reason="r", mt5_client=None
            )
        )[0] == 400
        assert (
            await DashboardTradingService.close_batch(
                tickets=None, symbol=None, filter_type="all", reason="r", emergency=_ExecSvc()
            )
        )[1]["tickets"] == [1, 2, 3, 4, 5]
        monkeypatch.setattr(
            TradingService, "close_positions_batch", classmethod(lambda cls, **kw: _ret_coro({"ok": True}))
        )
        assert (
            await DashboardTradingService.close_batch(tickets=[10, 11], symbol=None, filter_type="all", reason="r")
        )[0] == 200

        # modify_position
        assert (
            await DashboardTradingService.modify_position(ticket=1, sl=1.0, tp=1.2, exec_svc=_ExecSvc(reject=True))
        )[0] == 404
        assert (
            await DashboardTradingService.modify_position(
                ticket=1, sl=1.0, tp=1.2, exec_svc=SimpleNamespace(modify_position_sl_tp=lambda **kw: _ret_coro("bad"))
            )
        )[0] == 400
        assert (
            await DashboardTradingService.modify_position(ticket=1, sl=1.0, tp=1.2, exec_svc=_ExecSvc(reject=False))
        )[0] == 200
        assert (await DashboardTradingService.modify_position(ticket=1, sl=1.0, tp=1.2))[0] == 400
        monkeypatch.setattr(TradingService, "modify_position", classmethod(lambda cls, **kw: _ret_coro(True)))
        assert (await DashboardTradingService.modify_position(ticket=1, sl=1.0, tp=1.2))[0] == 200

        # get_orders / preview_manual_order / submit_manual_order
        orders = await DashboardTradingService.get_orders()
        assert len(orders) == 4 and orders[0]["is_paper"] is True and orders[1]["is_paper"] is False
        monkeypatch.setattr(
            TradingService,
            "preview_manual_order",
            classmethod(
                lambda cls, **kw: _ret_coro(
                    SimpleNamespace(
                        symbol="EURUSD",
                        action="BUY",
                        entry_price=1.1,
                        stop_loss=1.09,
                        take_profit=1.12,
                        volume=0.1,
                        sl_distance_pips=10.0,
                        tp_distance_pips=20.0,
                        estimated_risk_usd=10.0,
                        estimated_reward_usd=20.0,
                        risk_reward_ratio=2.0,
                        margin_required=50.0,
                        risk_gate_allowed=True,
                        risk_gate_reason="ok",
                        preview_token="tok",
                        expires_at=9999.0,
                        is_paper=True,
                    )
                )
            ),
        )
        assert (
            await DashboardTradingService.preview_manual_order(
                symbol="EURUSD", direction="BUY", volume=0.1, entry_price=1.1, sl=1.09, tp=1.12, is_paper=True
            )
        )["preview_token"] == "tok"
        monkeypatch.setattr(TradingService, "submit_order", classmethod(lambda cls, **kw: _ret_coro({"ok": True})))
        assert (
            await DashboardTradingService.submit_manual_order(
                symbol="EURUSD",
                direction="BUY",
                volume=0.1,
                entry_price=1.1,
                sl=1.09,
                tp=1.12,
                is_paper=True,
                preview_token="tok",
                token_expires_at=9999.0,
            )
        )["ok"] is True

        # get_risk branches (no risk, with risk + open positions valid/missing spec/invalid metrics)
        class _Mt5AcctInfo:
            def __init__(self, fail: bool = False) -> None:
                self.fail = fail

            async def get_account_info(self) -> dict[str, float]:
                if self.fail:
                    raise RuntimeError("no acct")
                return {
                    "equity": 10000.0,
                    "balance": 10000.0,
                    "margin": 200.0,
                    "margin_free": 9800.0,
                    "margin_level": 5000.0,
                }

        dt_store.risk_overview = {
            "risk": None,
            "recent_closed": [("sl_hit", -1.0), ("tp_hit", 1.5)],
            "open_positions": [
                SimpleNamespace(symbol="EURUSD", direction="buy", entry_price=1.10, sl=1.09, volume=0.1)
            ],
        }
        rk_no = await DashboardTradingService.get_risk(mt5_client=_Mt5AcctInfo())
        assert rk_no["trading_paused"] is True and rk_no["consecutive_losses"] == 1

        dt_store.risk_overview = {
            "risk": SimpleNamespace(
                date=now,
                daily_pnl=50.0,
                daily_pnl_pct=None,
                starting_balance=5000.0,
                current_drawdown=10.0,
                trading_paused=False,
                reason=None,
            ),
            "recent_closed": [],
            "open_positions": [
                SimpleNamespace(symbol="UNKNOWN_XYZ", direction="buy", entry_price=1.10, sl=1.09, volume=0.1)
            ],
        }
        rk_yes = await DashboardTradingService.get_risk(mt5_client=_Mt5AcctInfo(fail=True))
        assert rk_yes["total_open_risk_pct"] is None and rk_yes["account_balance"] == 5000.0

        from monika.application.services import _dashboard_risk_approvals as dra_mod

        dt_store.risk_overview["risk"] = SimpleNamespace(
            date=None,
            daily_pnl=0.0,
            daily_pnl_pct=1.25,
            starting_balance=5000.0,
            current_drawdown=0.0,
            trading_paused=False,
            reason=None,
        )
        dt_store.risk_overview["open_positions"] = [
            SimpleNamespace(symbol="EURUSD", direction="buy", entry_price=1.10, sl=1.10, volume=0.1)
        ]
        rk_eq = await dra_mod.get_risk()
        assert rk_eq["date"] is None and rk_eq["total_open_risk_pct"] is None and rk_eq["daily_pnl_pct"] == 1.25

        dt_store.risk_overview["risk"] = SimpleNamespace(
            date=None,
            daily_pnl=0.0,
            daily_pnl_pct=None,
            starting_balance=0.0,
            current_drawdown=0.0,
            trading_paused=False,
            reason=None,
        )
        rk_none_eq = await dra_mod.get_risk(mt5_client=None)
        assert rk_none_eq["total_open_risk_pct"] is None and rk_none_eq["daily_pnl_pct"] == 0.0

        dt_store.risk_overview["open_positions"] = []
        assert (await DashboardTradingService.get_risk())["total_open_risk_pct"] == 0.0
        with monkeypatch.context() as mp:
            mp.setattr("monika.core.security.estop.is_estop_active", lambda: True)
            rk_estop = await DashboardTradingService.get_risk()
            assert rk_estop["trading_paused"] is True and "kill" in str(rk_estop["reason"]).lower()

        # scorecard, correlation matrix, tactical directive, unsuspend, approve_trade
        fake_gate = SimpleNamespace(
            get_current_scorecard=lambda session=None, symbol="": _ret_coro({"symbol": symbol, "allowed": True}),
            is_trading_paused=lambda s: _ret_coro(True),
        )
        from monika.application.services import portfolio_service as ps_mod

        assert (await DashboardTradingService.get_risk_scorecard(symbol="eurusd", risk_gate=fake_gate))[
            "symbol"
        ] == "EURUSD"
        assert (
            await DashboardTradingService.get_risk_scorecard(
                symbol=None,
                settings={"trading": {"asset_universe": ["US500", "XAUUSD"]}},
                risk_gate=fake_gate,
            )
        )["symbol"] == "EURUSD"

        orig_get_open = ps_mod.PortfolioService.get_open_positions
        monkeypatch.setattr(ps_mod.PortfolioService, "get_open_positions", lambda _s: _ret_coro([]))
        assert (
            await DashboardTradingService.get_risk_scorecard(
                symbol=None,
                settings={"trading": {"asset_universe": ["US500", "US500", "", "XAUUSD"]}},
                risk_gate=fake_gate,
            )
        )["symbol"] == "US500"
        assert (
            await DashboardTradingService.get_risk_scorecard(
                symbol=None,
                settings={"trading": {"asset_universe": "not-a-list"}},
                risk_gate=fake_gate,
            )
        )["symbol"] == "EURUSD"

        assert dra_mod._resolve_configured_universe(None) == []
        assert (
            dra_mod._resolve_default_risk_symbol({}, [SimpleNamespace(symbol=""), SimpleNamespace(symbol="GBPJPY")])
            == "GBPJPY"
        )
        assert dra_mod._resolve_correlation_symbols(
            {"trading": {"symbols": ["DE30", "UK100", "EU50", "FR40", "AU200", "US500"]}},
            [SimpleNamespace(symbol=""), SimpleNamespace(symbol="US500")],
        ) == ["US500", "DE30", "UK100", "EU50", "FR40"]

        async def _fake_get_matrix(
            self: Any, session: Any, symbols: list[str], as_of: Any = None
        ) -> dict[str, dict[str, float]]:
            return {symbols[0]: {symbols[0]: 1.0}}

        monkeypatch.setattr(cm_mod.DynamicCorrelationMatrix, "get_matrix", _fake_get_matrix)
        assert "matrix" in await DashboardTradingService.get_risk_correlation_matrix(
            settings={"trading": {"asset_universe": ["US500", "XAUUSD", "BTCUSD", "US100", "EURJPY"]}}
        )
        corr_empty = await DashboardTradingService.get_risk_correlation_matrix(settings={"trading": {}})
        assert "EURUSD" in corr_empty["symbols"]

        monkeypatch.setattr(
            ps_mod.PortfolioService,
            "get_open_positions",
            lambda _s: _ret_coro([SimpleNamespace(symbol="XAGUSD", direction="buy", volume=0.1)]),
        )
        assert (
            await DashboardTradingService.get_risk_scorecard(
                symbol=None,
                settings={"trading": {"asset_universe": ["US500"]}},
                risk_gate=fake_gate,
            )
        )["symbol"] == "XAGUSD"
        monkeypatch.setattr(ps_mod.PortfolioService, "get_open_positions", orig_get_open)

        await DashboardTradingService.record_tactical_directive(
            title="T", summary="S", target_cycle="H4", affected_symbols="EURUSD"
        )

        monkeypatch.setattr(pt_mod.PaperTracker, "unsuspend_all", lambda self, s: _ret_coro(["EURUSD"]))
        monkeypatch.setattr(pt_mod.PaperTracker, "unsuspend_symbol", lambda self, s, sym: _ret_coro(sym == "EURUSD"))
        assert await DashboardTradingService.unsuspend_symbols(symbol="ALL") == ["EURUSD"]
        assert await DashboardTradingService.unsuspend_symbols(symbol="EURUSD") == ["EURUSD"]
        assert await DashboardTradingService.unsuspend_symbols(symbol="GBPUSD") == []

        dt_store.triggers[1] = SimpleNamespace(status="fired")
        assert (await DashboardTradingService.approve_trade(trade_id=1))[0] == 409
        dt_store.triggers[2] = SimpleNamespace(status="pending", asset_analysis_id=5)
        assert (await DashboardTradingService.approve_trade(trade_id=2, risk_gate=fake_gate))[0] == 400
        assert (await DashboardTradingService.approve_trade(trade_id=2, exec_svc=_ExecSvc(reject=True)))[0] == 400
        assert (await DashboardTradingService.approve_trade(trade_id=2, exec_svc=_ExecSvc(reject=False)))[1]["body"][
            "type"
        ] == "TradeTrigger"
        dt_store.triggers[3] = SimpleNamespace(status="pending", asset_analysis_id=None)
        assert (await DashboardTradingService.approve_trade(trade_id=3))[1]["event_payload"]["status"] == "approved"

        assert (await DashboardTradingService.approve_trade(trade_id=999))[0] == 404
        dt_store.analyses[10] = SimpleNamespace(decision="wait", execution_status=None)
        assert (await DashboardTradingService.approve_trade(trade_id=10))[0] == 400
        dt_store.analyses[11] = SimpleNamespace(decision="buy", execution_status=None)
        assert (await DashboardTradingService.approve_trade(trade_id=11, exec_svc=_ExecSvc()))[1]["body"]["execution"][
            "executed"
        ] is True
        assert (await DashboardTradingService.approve_trade(trade_id=11))[1]["body"]["execution"]["executed"] is False
        dt_store._analysis_fetches = 0
        dt_store.drop_analysis_on_second_fetch = True
        assert (await DashboardTradingService.approve_trade(trade_id=11))[0] == 404
    finally:
        container.reset()


async def _ret_coro(val: Any) -> Any:
    return val
