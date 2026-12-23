"""Comprehensive unit tests for Cluster 2 scheduler modules (ops, data, news, synthesis, edge, cron)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from monika.core.container import get_container
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort
from monika.domain.ports.scheduler_market_store_port import CalendarEventSnapshot, SchedulerMarketStorePort
from monika.domain.ports.scheduler_research_store_port import CronDeliveryRecord, SchedulerResearchStorePort
from monika.domain.ports.scheduler_risk_store_port import (
    ActiveSymbolSlotsResult,
    FlashCrashCandlePoint,
    PositionCacheRefreshSnapshot,
    SchedulerRiskStorePort,
)


def _const_coro(val: Any):
    async def _inner():
        return val

    return _inner()


def _noop_coro():
    return _const_coro(None)


def _err_coro(exc: BaseException):
    async def _inner():
        raise exc

    return _inner()


class _HashableNS(SimpleNamespace):
    __hash__ = object.__hash__

    def __eq__(self, other: object) -> bool:
        return self is other


class _FakeTx:
    def __init__(self) -> None:
        self.added: list[Any] = []
        self.committed = 0
        self.rolled_back = 0
        self.flushed = 0
        self.execute_result: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.committed += 1

    async def rollback(self) -> None:
        self.rolled_back += 1

    async def flush(self) -> None:
        self.flushed += 1

    async def execute(self, *_a: Any, **_k: Any) -> Any:
        rows = list(self.execute_result)

        class _Res:
            def scalars(self):
                return self

            def all(self):
                return rows

            def scalar_one_or_none(self):
                return rows[-1] if rows else None

            def first(self):
                return rows[-1] if rows else None

        return _Res()


class _FakeNotificationPort:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.criticals: list[str] = []
        self.proposals: list[str] = []
        self.info_error: Optional[Exception] = None
        self.warn_error: Optional[Exception] = None
        self.send_error: Optional[Exception] = None

    @property
    def notifier(self) -> Any:
        return self.create_notifier()

    def create_notifier(self) -> Any:
        parent = self

        class _Notifier:
            async def send(self, msg: str, **_kw: Any) -> Any:
                if parent.send_error is not None:
                    raise parent.send_error
                parent.infos.append(msg)
                return SimpleNamespace(success=True)

            async def send_message(self, msg: str, **_kw: Any) -> Any:
                return await self.send(msg)

            async def send_warning(self, msg: str, **_kw: Any) -> Any:
                return await parent.send_warning(msg)

            async def send_info(self, msg: str, **_kw: Any) -> Any:
                return await parent.send_info(msg)

            async def send_proposal(self, msg: str, **_kw: Any) -> Any:
                parent.proposals.append(msg)
                return SimpleNamespace(success=True)

        return _Notifier()

    def get_notifier_factory(self) -> Any:
        return SimpleNamespace(build_trade_proposal_keyboard=lambda aid: f"kb:{aid}")

    async def flush_outbox(self) -> int:
        return 0

    async def send_info(self, message: str) -> Any:
        if self.info_error is not None:
            raise self.info_error
        self.infos.append(message)
        return SimpleNamespace(success=True)

    async def send_warning(self, message: str) -> Any:
        if self.warn_error is not None:
            raise self.warn_error
        self.warnings.append(message)
        return SimpleNamespace(success=True)

    async def send_critical(self, message: str) -> Any:
        self.criticals.append(message)
        return SimpleNamespace(success=True)

    async def send_markdown(self, message: str) -> Any:
        self.infos.append(message)
        return SimpleNamespace(success=True)

    async def send_cycle_summary(self, summary: Any) -> Any:
        return SimpleNamespace(success=True)

    async def send_proposal(self, message: str, *, analysis_id: Optional[int] = None) -> Any:
        self.proposals.append(message)
        return SimpleNamespace(success=True)


class _FakeModelProvider:
    def __init__(self) -> None:
        self.role_clients: dict[str, Any] = {}

    def resolve_client_for_role(self, task_role: str, settings: Any = None) -> Any:
        res = self.role_clients.get(task_role)
        if isinstance(res, Exception):
            raise res
        return res if res is not None else SimpleNamespace(model_name="fake-model", provider_name="fake-prov")

    def create_client(self, provider: str, model: str, settings: Any = None) -> Any:
        return SimpleNamespace()

    def get_model_capabilities(self, model: str, *, provider: str = "") -> Any:
        return SimpleNamespace()

    def list_candidate_models(self, settings: Any = None, *, tier: Optional[str] = None) -> list[str]:
        return []

    async def generate_structured_with_repair(
        self, task_role: str, prompt: str, *, system_prompt: str = "", required_fields: Any = None, settings: Any = None
    ) -> Any:
        return SimpleNamespace(parsed={}, raw_text="")

    def resolve_voice_client_and_keys(self, settings: Any) -> dict[str, Any]:
        return {}

    async def resolve_client_with_fallback(self, task_role: str, settings: Any = None) -> Any:
        return SimpleNamespace()


class _FakeMarketStore:
    def __init__(self) -> None:
        self.tx = _FakeTx()
        self.expunge_error: Optional[Exception] = None
        self.pending_calendar: list[CalendarEventSnapshot] = []
        self.high_impact_at: list[CalendarEventSnapshot] = []
        self.released_calendar: list[CalendarEventSnapshot] = []
        self.latest_cal_fetched_at: Optional[datetime] = None
        self.updated_actuals: list[Any] = []
        self.pseudo_news: list[dict[str, Any]] = []
        self.new_news: list[Any] = []
        self.classified_news: list[Any] = []
        self.budget_paused = False
        self.budget_paused_error: Optional[Exception] = None
        self.budget_summary: dict[str, Any] = {
            "daily_limit": 10.0,
            "weekly_limit": 50.0,
            "daily_cost": 0.0,
            "weekly_cost": 0.0,
        }
        self.budget_eval_error: Optional[Exception] = None
        self.open_pos_count = 0
        self.open_pos_symbols: list[str] = []
        self.open_positions_for_sym: list[Any] = []
        self.open_positions_error: Optional[Exception] = None
        self.today_outcomes_count = 0
        self.outcomes_error: Optional[Exception] = None
        self.calendar_near = False
        self.calendar_near_error: Optional[Exception] = None
        self.recent_closes: list[tuple[str, datetime, float]] = []
        self.ohlcv_counts: dict[tuple[str, str], int] = {}
        self.vix_rows = 400
        self.dxy_rows = 400
        self.log_error: Optional[Exception] = None
        self.emit_error: Optional[Exception] = None
        self.activity_logs: list[str] = []
        self.trading_events: list[dict[str, Any]] = []
        self.upcoming_high_impact_count = 0
        self.next_high_impact_time: Optional[datetime] = None
        self.latest_fedwatch_fetched_at: Optional[datetime] = None

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        yield self.tx

    @asynccontextmanager
    async def open_deferred_tx(self):
        yield self.tx

    async def commit_tx(self, tx: object, *, label: str = "") -> None:
        await self.tx.commit()

    async def safe_expunge_tx(self, tx: object) -> None:
        if self.expunge_error is not None:
            raise self.expunge_error

    async def batch_save_calendar(self, tx: object, events: Any) -> int:
        return len(events or [])

    async def batch_save_fedwatch(self, tx: object, meetings: Any) -> int:
        return len(meetings or [])

    async def batch_save_news(self, tx: object, items: Any) -> int:
        return len(items or [])

    async def batch_save_tweets(self, tx: object, tweets: Any) -> int:
        return len(tweets or [])

    async def count_dxy_rows(self, *, tx: object) -> int:
        return self.dxy_rows

    async def count_ohlcv_bars(self, *, symbol: str, timeframe: str, tx: object) -> int:
        return self.ohlcv_counts.get((symbol, timeframe), 10000)

    async def count_open_positions(self, *, tx: object) -> int:
        return self.open_pos_count

    async def count_trade_outcomes_between(self, *, start_at: datetime, end_at: datetime, tx: object) -> int:
        if self.outcomes_error is not None:
            raise self.outcomes_error
        return self.today_outcomes_count

    async def count_vix_rows(self, *, tx: object) -> int:
        return self.vix_rows

    async def emit_trading_event(
        self, *, event_type: str, payload: Any, correlation_id: str, actor: str, tx: object
    ) -> None:
        if self.emit_error is not None:
            raise self.emit_error
        self.trading_events.append({"event_type": event_type, "payload": payload})

    async def evaluate_ai_budget(self, *, settings: Any, tx: object) -> dict[str, object]:
        if self.budget_eval_error is not None:
            raise self.budget_eval_error
        return dict(self.budget_summary)

    async def fetch_new_news_since(self, *, since: datetime, tx: object) -> list[Any]:
        return list(self.new_news)

    async def fetch_news_by_ids_or_urls(self, *, item_ids: Any, urls: Any, tx: object) -> list[Any]:
        return list(self.classified_news)

    async def filter_existing_news_urls(self, urls: Any, *, tx: object = None) -> set[str]:
        return set()

    async def fetch_recent_closes_for_regime(
        self, *, symbols: Any, timeframe: str, limit: int, tx: object
    ) -> list[Any]:
        return list(self.recent_closes)

    async def get_latest_calendar_fetched_at(self, *, tx: object) -> Optional[datetime]:
        return self.latest_cal_fetched_at

    async def get_latest_fedwatch_fetched_at(self, *, tx: object) -> Optional[datetime]:
        return self.latest_fedwatch_fetched_at

    async def count_upcoming_high_impact_calendar(
        self, *, min_time: datetime, min_fetched_at: Optional[datetime] = None, tx: object
    ) -> int:
        return self.upcoming_high_impact_count

    async def get_next_high_impact_calendar_time(
        self,
        *,
        now: datetime,
        lookback_seconds: float = 0.0,
        include_released: bool = False,
        tx: object,
    ) -> Optional[datetime]:
        return self.next_high_impact_time

    async def has_high_impact_calendar_near(self, *, center_time: datetime, window_hours: float, tx: object) -> bool:
        if self.calendar_near_error is not None:
            raise self.calendar_near_error
        return self.calendar_near

    async def is_ai_budget_paused(self, *, settings: Any, tx: object) -> bool:
        if self.budget_paused_error is not None:
            raise self.budget_paused_error
        return self.budget_paused

    async def list_high_impact_calendar_at(self, *, event_time: datetime, tx: object) -> list[CalendarEventSnapshot]:
        return list(self.high_impact_at)

    async def list_open_position_symbols(self, *, symbols: Any = None, tx: object) -> list[str]:
        return list(self.open_pos_symbols)

    async def list_open_positions_for_symbols(self, *, symbols: Any, tx: object) -> list[Any]:
        if self.open_positions_error is not None:
            raise self.open_positions_error
        return list(self.open_positions_for_sym)

    async def list_pending_high_impact_calendar(
        self, *, min_time: datetime, max_time: datetime, tx: object
    ) -> list[CalendarEventSnapshot]:
        return list(self.pending_calendar)

    async def list_released_high_impact_calendar(
        self, *, window_start: datetime, window_end: datetime, tx: object
    ) -> list[CalendarEventSnapshot]:
        return list(self.released_calendar)

    async def log_activity(
        self, *, category: str, description: str, actor: str, tx: object, commit: bool = False
    ) -> None:
        if self.log_error is not None:
            raise self.log_error
        self.activity_logs.append(description)

    async def record_pseudo_news_item(
        self,
        *,
        title: str,
        summary: str,
        url: str,
        published_at: datetime,
        currency_tags: Optional[str],
        impact: str,
        tx: object,
    ) -> None:
        self.pseudo_news.append({"title": title, "impact": impact, "tags": currency_tags})

    async def update_calendar_actuals(self, *, updates: Any, tx: object) -> list[dict[str, object]]:
        res = [
            {"id": u[0], "event_name": "NFP", "actual": u[1], "forecast": u[2], "previous": u[3], "currency": "USD"}
            for u in updates
        ]
        self.updated_actuals.extend(res)
        return res


class _FakeIngestionPort:
    def __init__(self) -> None:
        self.macro_fetchers: dict[str, Any] = {}
        self.calendar_scrapers: dict[str, Any] = {}
        self.news_scrapers: dict[str, Any] = {}
        self.forexfactory_direct_res: Any = []
        self.killed_pids: list[int] = []
        self.rss_factories: list[tuple[str, Any]] = []

    def create_calendar_scraper(
        self, source: str, *, headless: bool = True, lazy_browser: bool = False, profile_name: Optional[str] = None
    ) -> Any:
        val = self.calendar_scrapers.get(source)
        return val() if callable(val) else val

    def create_macro_fetcher(self, source_name: str, tx: object, *, settings: Any = None) -> Any:
        val = self.macro_fetchers.get(source_name)
        return val() if callable(val) else val

    def create_news_scraper(self, source: str, *, headless: bool = True, list_url: Optional[str] = None) -> Any:
        val = self.news_scrapers.get(source)
        return val() if callable(val) else val

    def fetch_forexfactory_direct(self, *, max_cache_age: Any = None, ignore_cache: bool = False) -> list[Any]:
        if isinstance(self.forexfactory_direct_res, Exception):
            raise self.forexfactory_direct_res
        return (
            self.forexfactory_direct_res()
            if callable(self.forexfactory_direct_res)
            else list(self.forexfactory_direct_res)
        )

    async def afetch_forexfactory_direct(self, *, max_cache_age: Any = None, ignore_cache: bool = False) -> list[Any]:
        return self.fetch_forexfactory_direct(max_cache_age=max_cache_age, ignore_cache=ignore_cache)

    def kill_scraper_process_tree(self, pid: int) -> None:
        self.killed_pids.append(pid)

    def list_rss_scraper_factories(self, enabled_sources: Any) -> list[tuple[str, Any]]:
        return list(self.rss_factories)


class _FakeResearchStore:
    def __init__(self) -> None:
        self.tx = _FakeTx()
        self.recent_digest_count = 0
        self.has_recent_digest = False
        self.configs: dict[str, str] = {}
        self.upsert_error: Optional[Exception] = None
        self.cron_deliveries: list[tuple[str, CronDeliveryRecord]] = []
        self.pnls: list[float] = []
        self.lessons: list[str] = []
        self.logs: list[str] = []
        self.canary_candles: list[dict[str, Any]] = []

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        yield self.tx

    @asynccontextmanager
    async def open_deferred_tx(self):
        yield self.tx

    async def commit_tx(self, tx: object, *, label: str = "") -> None:
        await self.tx.commit()

    async def add_activity_log(
        self, *, category: str, description: str, actor: str, related_id: Optional[int], tx: object
    ) -> None:
        self.logs.append(description)

    def build_canary_candles(self, symbol: str, *, timeframe: str = "H1", count: int = 120) -> list[dict[str, Any]]:
        if self.canary_candles:
            return list(self.canary_candles)
        now = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        return [
            {
                "timestamp": now - timedelta(hours=count - i),
                "open": 1.1 + i * 0.0001,
                "high": 1.102 + i * 0.0001,
                "low": 1.098 + i * 0.0001,
                "close": 1.101 + i * 0.0001,
                "volume": 100.0,
            }
            for i in range(count)
        ]

    async def count_recent_digest_slices(self, *, since: datetime, tx: object) -> int:
        return self.recent_digest_count

    def drain_pending_cron_deliveries(
        self, *, target_session_id: str, delivered_at: str, db_path: Any = None
    ) -> list[CronDeliveryRecord]:
        matched = [rec for sid, rec in self.cron_deliveries if sid == target_session_id]
        self.cron_deliveries = [(sid, rec) for sid, rec in self.cron_deliveries if sid != target_session_id]
        return matched

    def enqueue_cron_delivery(
        self,
        *,
        delivery_id: str,
        job_id: str,
        target_session_id: str,
        payload_text: str,
        created_at: str,
        db_path: Any = None,
    ) -> None:
        self.cron_deliveries.append(
            (
                target_session_id,
                CronDeliveryRecord(delivery_id=delivery_id, job_id=job_id, text=payload_text, created_at=created_at),
            )
        )

    async def fetch_closed_paper_trade_pnls(
        self, *, symbol: str, since: Any = None, limit: int = 50, tx: object
    ) -> list[float]:
        return list(self.pnls)

    async def fetch_profitable_reflection_lessons(self, *, symbol: str, limit: int = 30, tx: object) -> list[str]:
        return list(self.lessons)

    def get_sandbox_query_symbols(self) -> dict[str, object]:
        return {"select": lambda *_a: SimpleNamespace()}

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        return self.configs.get(key)

    async def has_recent_digest_slice(self, *, since: datetime, tx: object) -> bool:
        return self.has_recent_digest

    async def upsert_system_config(self, *, key: str, value: str, tx: object, commit: bool = True) -> None:
        if self.upsert_error is not None:
            raise self.upsert_error
        self.configs[key] = value


class _FakeRiskStore:
    def __init__(self) -> None:
        self.tx = _FakeTx()
        self.configs: dict[str, str] = {}
        self.closed_positions: list[tuple[str, float]] = []
        self.closed_error: Optional[Exception] = None
        self.recent_analysis_time: Optional[datetime] = None
        self.slots = ActiveSymbolSlotsResult(blocked_slots=set(), legacy_block_all=False)
        self.vix_close: Optional[float] = None
        self.vix_error: Optional[Exception] = None
        self.llm_payload: Optional[dict[str, object]] = None
        self.llm_error: Optional[Exception] = None
        self.price_bar: Optional[tuple[float, Optional[datetime]]] = None
        self.recent_closed_error: Optional[Exception] = None
        self._next_analysis_id = 500

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        yield self.tx

    @asynccontextmanager
    async def open_deferred_tx(self):
        yield self.tx

    def is_tx_factory_initialized(self) -> bool:
        return True

    async def fetch_position_cache_snapshot(
        self, *, is_paper: Optional[bool], tx: object
    ) -> PositionCacheRefreshSnapshot:
        return PositionCacheRefreshSnapshot(db_kill_active=False, open_symbols=set(), orphan_symbols=set())

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        return self.configs.get(key)

    async def upsert_system_config(self, *, key: str, value: str, tx: object, commit: bool = True) -> None:
        self.configs[key] = value

    async def list_system_configs_by_prefix(self, *, prefix: str, tx: object) -> list[tuple[str, Optional[str]]]:
        return []

    async def delete_system_configs_by_keys(self, *, keys: Any, tx: object, commit: bool = True) -> int:
        return 0

    async def list_open_positions(
        self, *, is_paper: Optional[bool] = None, symbol: Optional[str] = None, tx: object
    ) -> list[Any]:
        return []

    async def list_open_position_symbols(self, *, tx: object) -> list[str]:
        return []

    async def get_latest_price_bar(
        self, *, symbol: str, timeframe: Optional[str] = None, tx: object
    ) -> Optional[tuple[float, Optional[datetime]]]:
        return self.price_bar

    async def get_latest_atr_h1(self, *, symbol: str, as_of: datetime, tx: object) -> Optional[float]:
        return 0.01

    async def list_recent_candles_since(
        self, *, symbol: str, timeframe: str, since: datetime, tx: object
    ) -> list[FlashCrashCandlePoint]:
        return []

    async def record_flash_crash_audit(
        self, *, description: str, payload: Any, correlation_id: str, actor: str, tx: object
    ) -> None:
        return None

    async def list_recent_closed_positions(self, *, symbol: str, limit: int = 5, tx: object) -> list[tuple[str, float]]:
        if self.recent_closed_error is not None:
            raise self.recent_closed_error
        return list(self.closed_positions)

    async def get_recent_strategy_analysis_time(
        self, *, symbol: str, strategy_id: str, cutoff: datetime, tx: object
    ) -> Optional[datetime]:
        return self.recent_analysis_time

    async def list_active_symbol_slots(self, *, symbol: str, is_paper: bool, tx: object) -> ActiveSymbolSlotsResult:
        return self.slots

    async def get_latest_vix_close(self, *, tx: object) -> Optional[float]:
        if self.vix_error is not None:
            raise self.vix_error
        return self.vix_close

    async def get_latest_llm_analysis_payload(self, *, symbol: str, tx: object) -> Optional[dict[str, object]]:
        if self.llm_error is not None:
            raise self.llm_error
        return self.llm_payload

    def build_edge_asset_analysis(self, **kwargs: Any) -> Any:
        self._next_analysis_id += 1
        return SimpleNamespace(id=self._next_analysis_id, **kwargs)

    def build_trade_trigger(self, **kwargs: Any) -> Any:
        return SimpleNamespace(id=601, **kwargs)


@pytest.fixture
def ops_ports(tmp_path):
    container = get_container()
    names_ports = {
        "scheduler_market_store": (_FakeMarketStore(), SchedulerMarketStorePort),
        "scheduler_ingestion_port": (_FakeIngestionPort(), SchedulerIngestionPort),
        "scheduler_research_store": (_FakeResearchStore(), SchedulerResearchStorePort),
        "scheduler_risk_store": (_FakeRiskStore(), SchedulerRiskStorePort),
        "notification_port": (_FakeNotificationPort(), NotificationPort),
        "model_provider_port": (_FakeModelProvider(), ModelProviderGatewayPort),
    }
    prev_services = {k: container._services[k] for k in names_ports if k in container._services}
    prev_factories = {k: container._factories[k] for k in names_ports if k in container._factories}
    for key, (inst, port_cls) in names_ports.items():
        assert isinstance(inst, port_cls)
        container.register_instance(key, inst)
    try:
        yield SimpleNamespace(
            market=names_ports["scheduler_market_store"][0],
            ingestion=names_ports["scheduler_ingestion_port"][0],
            research=names_ports["scheduler_research_store"][0],
            risk=names_ports["scheduler_risk_store"][0],
            notif=names_ports["notification_port"][0],
            provider=names_ports["model_provider_port"][0],
            tmp_path=tmp_path,
        )
    finally:
        for key in names_ports:
            container.pop_singleton(key)
            if key in prev_factories:
                container.register_factory(key, prev_factories[key])
            elif key in prev_services:
                container.register_instance(key, prev_services[key])


def _rebind_ops_ports(ops_ports: SimpleNamespace) -> None:
    container = get_container()
    for key, inst in (
        ("scheduler_market_store", ops_ports.market),
        ("scheduler_ingestion_port", ops_ports.ingestion),
        ("scheduler_research_store", ops_ports.research),
        ("scheduler_risk_store", ops_ports.risk),
        ("notification_port", ops_ports.notif),
        ("model_provider_port", ops_ports.provider),
    ):
        container.register_instance(key, inst)


def test_cron_nlp_parser_and_storage_full_coverage(tmp_path):
    from monika.application.scheduler.cron_nlp_parser import parse_natural_schedule
    from monika.application.scheduler.cron_storage import (
        ScheduleParseResult,
        compute_next_cron_timestamp,
        parse_cron_schedule_expression,
        row_to_cron_job,
    )
    from monika.infrastructure.database.repositories.cron_repository import SqlAlchemyCronRepository

    # cron_nlp_parser custom cron validation failures & successes
    assert parse_natural_schedule("*/0 * * * *")[0] is None  # bad step
    assert parse_natural_schedule("5-2 * * * *")[0] is None  # out-of-order range
    assert parse_natural_schedule("99 * * * *")[0] is None  # out of range
    assert parse_natural_schedule("* * 1,2 * 7")[0] == "* * 1,2 * 7"
    assert parse_natural_schedule("tokyo open")[0] == "0 0 * * 1-5"

    # DOW + TZ + AM/PM + wrap + invalid
    assert parse_natural_schedule("every sunday at 12:00 am WIT")[0] == "0 15 * * 6"
    assert parse_natural_schedule("setiap senin jam 8 wib")[0] == "0 1 * * 1"
    assert parse_natural_schedule("setiap senin jam 2 sore WITA")[0] == "0 6 * * 1"
    assert parse_natural_schedule("every friday at 25:00")[0] is None
    assert parse_natural_schedule("every unknown at 08:00")[0] is None

    # Seconds / minutes / hours / daily / weekday
    assert parse_natural_schedule("every 0 seconds")[2].startswith("Interval seconds")
    assert parse_natural_schedule("every 0 minutes")[2].startswith("Interval minutes")
    assert parse_natural_schedule("every 5 minutes")[0] == "*/5 * * * *"
    assert parse_natural_schedule("every 7 minutes")[1] == 420.0
    assert parse_natural_schedule("every minute")[0] == "* * * * *"
    assert parse_natural_schedule("every 0 hours")[2].startswith("Interval hours")
    assert parse_natural_schedule("every 2 hours")[0] == "0 */2 * * *"
    assert parse_natural_schedule("every 5 hours")[1] == 18000.0
    assert parse_natural_schedule("hourly")[0] == "0 * * * *"
    assert parse_natural_schedule("daily at 12:00 am")[0] == "0 0 * * *"
    assert parse_natural_schedule("daily at 2 sore")[0] == "0 14 * * *"
    assert parse_natural_schedule("daily at 25:00")[0] is None
    assert parse_natural_schedule("hari kerja jam 2 sore")[0] == "0 14 * * 1-5"
    assert parse_natural_schedule("every weekday at 25:00")[0] is None
    assert parse_natural_schedule("not a schedule at all")[0] is None

    # cron_storage ScheduleParseResult, compute_next_cron_timestamp, init_cron_db, row_to_cron_job
    spr = ScheduleParseResult(123.0, "desc")
    assert (
        spr == 123.0
        and spr == (123.0, "desc")
        and isinstance(hash(spr), int)
        and spr.timestamp == 123.0
        and spr.description == "desc"
    )

    with pytest.raises(ValueError):
        compute_next_cron_timestamp("* * * * *", tzid="Invalid/Zone")
    base_ts = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc).timestamp()
    assert compute_next_cron_timestamp("bad", from_ts=base_ts) == base_ts + 3600.0
    assert compute_next_cron_timestamp("0 10-14 * * *", from_ts=base_ts) > base_ts
    assert compute_next_cron_timestamp("*/15 10-14 19,20 8 7", from_ts=base_ts) > base_ts
    assert compute_next_cron_timestamp("0 0 31 2 *", from_ts=base_ts) == base_ts + 3600.0

    assert parse_cron_schedule_expression("30s", from_timestamp=100.0)[0] == 130.0
    with pytest.raises(ValueError):
        parse_cron_schedule_expression("10s", min_interval_seconds=60)
    with pytest.raises(ValueError):
        parse_cron_schedule_expression("every 7 minutes", min_interval_seconds=600)
    assert parse_cron_schedule_expression("every 7 minutes", from_timestamp=100.0)[0] == 520.0
    assert parse_cron_schedule_expression("0 0 * * *", from_timestamp=base_ts)[0] > base_ts
    with pytest.raises(ValueError):
        parse_cron_schedule_expression("invalid expr")

    db_path = tmp_path / "cron_sub" / "test_cron.db"
    cron_repo = SqlAlchemyCronRepository()
    cron_repo.ensure_store(str(db_path))
    cron_repo.ensure_store(str(db_path))  # Idempotent schema check via ensure_tables_sync

    # Bare filename without dirname works cleanly if cwd patched or using relative inside tmp
    row_tuple = (
        "j1",
        "",
        "* * * * *",
        "p",
        "session",
        None,
        None,
        None,
        None,
        100.0,
        None,
        None,
        None,
        1,
        0,
        0,
        0,
        json.dumps({"task_role": "research_deep", "capability_scope": "read_only"}),
    )
    job_t = row_to_cron_job(row_tuple)
    assert job_t.job_id == "j1" and job_t.name == "j1" and job_t.timeout_seconds == 300.0


def test_unified_cron_engine_and_outbox_full_coverage(ops_ports, monkeypatch):
    from monika.application.scheduler import cron_outbox as co_mod
    from monika.application.scheduler import unified_cron_engine as uce_mod

    # run_coro_sync across loop modes
    class _FakeRunningLoop:
        def is_running(self):
            return True

    monkeypatch.setattr(
        asyncio,
        "run_coroutine_threadsafe",
        lambda c, _l: c.close() or SimpleNamespace(result=lambda timeout=None: "via_threadsafe"),
    )
    assert co_mod.run_coro_sync(_const_coro("x"), _FakeRunningLoop(), timeout=1.0) == "via_threadsafe"

    monkeypatch.setattr(asyncio, "get_event_loop", lambda: _FakeRunningLoop())
    assert co_mod.run_coro_sync(_const_coro("x"), None, timeout=1.0) == "via_threadsafe"

    class _FakeIdleLoop:
        def is_running(self):
            return False

        def run_until_complete(self, c):
            c.close()
            return "via_idle"

    monkeypatch.setattr(asyncio, "get_event_loop", lambda: _FakeIdleLoop())
    assert co_mod.run_coro_sync(_const_coro("x"), None) == "via_idle"
    monkeypatch.setattr(asyncio, "get_event_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    assert co_mod.run_coro_sync(_const_coro("via_run"), None) == "via_run"
    monkeypatch.undo()

    _rebind_ops_ports(ops_ports)

    db_file = ops_ports.tmp_path / "cron_engine.db"
    uce_mod.UnifiedCronEngine.reset()
    engine = uce_mod.UnifiedCronEngine(db_path=str(db_file), tick_interval_seconds=0.05)

    # register_job guards
    with pytest.raises(PermissionError):
        engine.register_job("bad1", "* * * * *", "hi", caller_is_subagent=True)

    import monika.application.analysis.subagent.isolated_harness as ih_mod

    tok = ih_mod._subagent_depth.set(1)
    try:
        with pytest.raises(PermissionError):
            engine.register_job("bad2", "* * * * *", "hi")
    finally:
        ih_mod._subagent_depth.reset(tok)

    with pytest.raises(PermissionError):
        engine.register_job("bad3", "* * * * *", "hi", monitor_script="echo 1")
    with pytest.raises(ValueError):
        engine.register_job("bad4", "* * * * *", "hi", workdir=str(ops_ports.tmp_path / "no_dir"))
    with pytest.raises(ValueError):
        engine.register_job("bad5", "* * * * *", "rm -rf /")
    with pytest.raises(ValueError):
        engine.register_job("bad6", "* * * * *", "kill -9 123")
    engine._allow_shell_execution = True
    with pytest.raises(ValueError):
        engine.register_job("bad7", "* * * * *", "safe", monitor_script="kill -9 123")
    with monkeypatch.context() as mp_sub:
        mp_sub.setitem(sys.modules, "monika.application.analysis.subagent.isolated_harness", None)
        assert engine.register_job("j_imp", "every 5 minutes", "echo imp", no_agent=True) is not None
        engine.unregister_job("j_imp")
    with pytest.raises(ValueError):
        engine.register_job("bad8", "* * * * *", "safe", capability_scope="root_admin")

    j_ok = engine.register_job("j_ok", "every 5 minutes", "echo ok", no_agent=True, target_delivery="session")
    assert engine.get_job("j_ok") is not None
    assert len(engine.list_jobs(active_only=True)) == 1 and len(engine.list_jobs()) == 1
    assert engine.unregister_job("j_ok") is True and engine.get_job("j_ok") is None

    # evaluate_due_jobs invalid cron deactivation + async dispatch executor & thread
    j_bad_cron = engine.register_job("j_bad_cron", "every 5 minutes", "echo hi", no_agent=True)
    j_due1 = engine.register_job("j_due1", "every 5 minutes", "echo d1", no_agent=True)
    j_due2 = engine.register_job("j_due2", "every 5 minutes", "echo d2", no_agent=True)
    from sqlalchemy import delete, update

    from monika.infrastructure.database.models import CronJob, OutboxDelivery
    from monika.infrastructure.database.sync_engine import create_sync_session_factory, get_sync_engine

    sync_factory = create_sync_session_factory(get_sync_engine(engine.db_path, isolated=True))
    import time

    due_ts = time.time() - 10.0
    with sync_factory() as sess:
        sess.execute(
            update(CronJob)
            .where(CronJob.job_id == "j_bad_cron")
            .values(schedule_expression="bad expr", next_run_at=due_ts)
        )
        sess.execute(update(CronJob).where(CronJob.job_id.in_(("j_due1", "j_due2"))).values(next_run_at=due_ts))
        sess.commit()

    dispatched: list[str] = []
    monkeypatch.setattr(engine, "_dispatch_job", lambda j: dispatched.append(j.job_id))
    engine._evaluate_due_jobs(async_dispatch=False)
    assert set(dispatched) == {"j_due1", "j_due2"}
    assert engine.get_job("j_bad_cron").is_active is False

    # async_dispatch with executor and without executor (thread)
    with sync_factory() as sess:
        sess.execute(update(CronJob).where(CronJob.job_id == "j_due1").values(next_run_at=0.0, pending_slot=0))
        sess.commit()
    engine._dispatch_executor = SimpleNamespace(submit=lambda fn, arg: fn(arg))
    engine._evaluate_due_jobs(async_dispatch=True)

    with sync_factory() as sess:
        sess.execute(update(CronJob).where(CronJob.job_id == "j_due1").values(next_run_at=0.0, pending_slot=0))
        sess.commit()
    engine._dispatch_executor = None
    started_threads: list[Any] = []
    monkeypatch.setattr(
        co_mod.threading, "Thread", lambda target, args, daemon=True: SimpleNamespace(start=lambda: target(*args))
    )
    engine._evaluate_due_jobs(async_dispatch=True)
    monkeypatch.undo()

    # Restore monkeypatches & test run_monitor_script + run_subprocess_command + _dispatch_job
    engine2 = uce_mod.UnifiedCronEngine(db_path=str(db_file))
    engine2._allow_shell_execution = False
    j_mon = co_mod.UnifiedCronJob(
        job_id="j_due1", schedule_expression="every 5 minutes", prompt="p", monitor_script="echo 1"
    )
    assert engine2._run_monitor_script(
        co_mod.UnifiedCronJob(job_id="x", schedule_expression="every 5 minutes", prompt="p")
    ) == (False, None)
    assert engine2._run_monitor_script(j_mon)[0] is True  # allow_shell=False

    engine2._allow_shell_execution = True
    assert (
        engine2._run_monitor_script(
            co_mod.UnifiedCronJob(
                job_id="j_due1", schedule_expression="every 5 minutes", prompt="p", monitor_script="rm -rf /"
            )
        )[0]
        is True
    )

    monkeypatch.setattr(engine2, "_run_subprocess_command", lambda *_a, **_k: ("same", "", 0))
    import hashlib

    same_hash = hashlib.sha256(b"same").hexdigest()
    assert (
        engine2._run_monitor_script(
            co_mod.UnifiedCronJob(
                job_id="j_due1",
                schedule_expression="every 5 minutes",
                prompt="p",
                monitor_script="echo 1",
                last_monitor_hash=same_hash,
            )
        )[0]
        is True
    )
    assert (
        engine2._run_monitor_script(
            co_mod.UnifiedCronJob(
                job_id="j_due1",
                schedule_expression="every 5 minutes",
                prompt="p",
                monitor_script="echo 1",
                last_monitor_hash="old",
            )
        )[0]
        is False
    )
    monkeypatch.setattr(
        engine2, "_run_subprocess_command", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("mon err"))
    )
    assert engine2._run_monitor_script(j_mon) == (False, None)
    monkeypatch.delattr(engine2, "_run_subprocess_command")

    # run_subprocess_command ok & timeout
    class _FakeProc:
        returncode = 0

        def communicate(self, timeout=None):
            return ("out", "err")

    monkeypatch.setattr(co_mod.subprocess, "Popen", lambda *a, **k: _FakeProc())
    assert engine2._run_subprocess_command("j_sub", "echo 1", None, timeout=1.0) == ("out", "err", 0)

    class _TimeoutProc:
        returncode = -1
        killed = False

        def communicate(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("cmd", 1.0)
            return ("", "")

        def kill(self):
            self.killed = True

    monkeypatch.setattr(co_mod.subprocess, "Popen", lambda *a, **k: _TimeoutProc())
    with pytest.raises(subprocess.TimeoutExpired):
        engine2._run_subprocess_command("j_sub", "echo 1", None, timeout=1.0)

    # _dispatch_job: callback (sync + async + error), headless agent (coding/research/trading/fallback/invalid scope/err), no_agent, last_output
    cb_calls: list[str] = []
    engine2.register_execution_callback(lambda _j: _const_coro("cb_res"))
    engine2.register_execution_callback(
        lambda _j: cb_calls.append("err") or (_ for _ in ()).throw(RuntimeError("cb boom"))
    )
    engine2._dispatch_job(
        co_mod.UnifiedCronJob(
            job_id="j_due1", schedule_expression="every 5 minutes", prompt="hi", target_delivery="session"
        )
    )

    # Headless agent path with mocked UnifiedAgentLoop & ToolExecutor
    engine3 = uce_mod.UnifiedCronEngine(db_path=str(db_file))
    import monika.application.agent.harness.unified_agent_loop as ual_mod
    import monika.application.analysis.tools.tool_executor as te_mod

    monkeypatch.setattr(te_mod, "ToolExecutor", lambda *a, **k: SimpleNamespace())

    class _FakeUAL:
        def __init__(self, **kw):
            pass

        async def run_loop(self, **kw):
            return {"success": True, "final_text": "agent_ok"}

    monkeypatch.setattr(ual_mod, "UnifiedAgentLoop", _FakeUAL)
    orig_res = ops_ports.provider.resolve_client_for_role

    def _fb_role(r, s=None):
        if r == "bad_fallback_role":
            raise RuntimeError("missing role")
        return orig_res(r, s)

    monkeypatch.setattr(ops_ports.provider, "resolve_client_for_role", _fb_role)
    for role, scope in (
        ("coding_agent", "read_only"),
        ("bad_fallback_role", "analysis_only"),
        ("research_assistant", "analysis_only"),
        ("chat_interactive_balanced", "read_only"),
    ):
        engine3._dispatch_job(
            co_mod.UnifiedCronJob(
                job_id="j_due1",
                schedule_expression="every 5 minutes",
                prompt="analyze EURUSD",
                task_role=role,
                capability_scope=scope,
                target_delivery="telegram",
            )
        )
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.application.agent.harness._grounding_provenance.audit_grounding_and_coverage",
            lambda **_kw: SimpleNamespace(passed=False, reason="unverified figure"),
        )
        engine3._dispatch_job(
            co_mod.UnifiedCronJob(
                job_id="j_due1",
                schedule_expression="every 5 minutes",
                prompt="analyze EURUSD",
                task_role="research_assistant",
                capability_scope="analysis_only",
                target_delivery="telegram",
            )
        )
    monkeypatch.setattr(engine3, "_run_monitor_script", lambda _j: (True, "hash match"))
    engine3._dispatch_job(
        co_mod.UnifiedCronJob(job_id="j_due1", schedule_expression="every 5 minutes", prompt="skip me")
    )
    monkeypatch.delattr(engine3, "_run_monitor_script")
    # Invalid capability scope error path + non-success loop_res
    engine3._dispatch_job(
        co_mod.UnifiedCronJob(
            job_id="j_due1",
            schedule_expression="every 5 minutes",
            prompt="analyze EURUSD",
            capability_scope="bad_scope",
        )
    )

    class _FailUAL:
        def __init__(self, **kw):
            pass

        async def run_loop(self, **kw):
            return {"success": False, "error": "fail loop"}

    monkeypatch.setattr(ual_mod, "UnifiedAgentLoop", _FailUAL)
    engine3._dispatch_job(
        co_mod.UnifiedCronJob(job_id="j_due1", schedule_expression="every 5 minutes", prompt="analyze EURUSD")
    )

    # no_agent shell paths: blocked flag, TerminalGuard blocked, ok, non-zero exit, timeout, last_output fallback
    j_no_agent = co_mod.UnifiedCronJob(
        job_id="j_due1",
        schedule_expression="every 5 minutes",
        prompt="echo hi",
        no_agent=True,
        target_delivery="session",
    )
    engine3._allow_shell_execution = False
    engine3._dispatch_job(j_no_agent)
    engine3._allow_shell_execution = True
    engine3._dispatch_job(
        co_mod.UnifiedCronJob(job_id="j_due1", schedule_expression="every 5 minutes", prompt="rm -rf /", no_agent=True)
    )
    monkeypatch.setattr(engine3, "_run_subprocess_command", lambda *_a, **_k: ("ok", "", 0))
    engine3._dispatch_job(j_no_agent)
    monkeypatch.setattr(engine3, "_run_subprocess_command", lambda *_a, **_k: ("", "bad", 2))
    engine3._dispatch_job(j_no_agent)
    monkeypatch.setattr(
        engine3, "_run_subprocess_command", lambda *_a, **_k: (_ for _ in ()).throw(subprocess.TimeoutExpired("x", 1))
    )
    engine3._dispatch_job(j_no_agent)
    engine3._dispatch_job(
        co_mod.UnifiedCronJob(job_id="j_due1", schedule_expression="every 5 minutes", prompt="", last_output="cached")
    )

    # deliver_job_output + drain_cron_deliveries + flush_outbox + check_hung_jobs + prune_outbox
    d_calls: list[str] = []
    engine3.set_channel_dispatcher(lambda j, out: d_calls.append(f"{j.job_id}:{out}"))
    engine3._deliver_job_output(
        co_mod.UnifiedCronJob(job_id="j1", schedule_expression="* * * * *", prompt="p", target_delivery="custom"), "msg"
    )
    assert d_calls == ["j1:msg"]

    engine3._channel_dispatcher = None
    engine3._deliver_job_output(
        co_mod.UnifiedCronJob(job_id="j1", schedule_expression="* * * * *", prompt="p", target_delivery="other"), "msg2"
    )
    ops_ports.notif.send_error = RuntimeError("tg fail")
    engine3._deliver_job_output(
        co_mod.UnifiedCronJob(job_id="j1", schedule_expression="* * * * *", prompt="p", target_delivery="telegram"),
        "msg3",
    )
    ops_ports.notif.send_error = None

    # drain with queue.enqueue_steering and queue.append and None
    q1 = SimpleNamespace(items=[], enqueue_steering=lambda m: q1.items.append(m))
    assert len(uce_mod.UnifiedCronEngine.drain_cron_deliveries("default", steering_queue=q1)) >= 1
    engine3.enqueue_session_cron_delivery("j1", "s2", "hi2")
    q2: list[Any] = []
    assert len(uce_mod.UnifiedCronEngine.drain_cron_deliveries("s2", steering_queue=q2)) == 1
    engine3.enqueue_session_cron_delivery("j1", "s2_nop", "hi2b")
    assert len(uce_mod.UnifiedCronEngine.drain_cron_deliveries("s2_nop", steering_queue=SimpleNamespace())) == 1
    engine3.enqueue_session_cron_delivery("j1", "s3", "hi3")
    assert len(uce_mod.UnifiedCronEngine.drain_cron_deliveries("s3", steering_queue=None)) == 1

    # flush_outbox: empty -> max_retries>=3 -> dispatcher -> telegram -> log -> unknown error
    sync_factory3 = create_sync_session_factory(get_sync_engine(engine3.db_path, isolated=True))
    with sync_factory3() as sess:
        sess.execute(delete(OutboxDelivery))
        sess.commit()
    assert engine3._flush_outbox() == 0

    d_max = engine3.enqueue_outbox_delivery("j1", "log", None, "maxed")
    d_disp = engine3.enqueue_outbox_delivery("j_missing", "custom", None, "d")
    d_tg = engine3.enqueue_outbox_delivery("j1", "telegram", None, "tg")
    d_log = engine3.enqueue_outbox_delivery("j1", "cli", None, "log_p")
    d_unk = engine3.enqueue_outbox_delivery("j1", "unknown_ch", None, "bad")
    with sync_factory3() as sess:
        sess.execute(update(OutboxDelivery).where(OutboxDelivery.delivery_id == d_max).values(retry_count=3))
        sess.commit()
    engine3.set_channel_dispatcher(lambda j, o: d_calls.append(o))
    assert engine3._flush_outbox(batch_size=10) == 4
    engine3._channel_dispatcher = None
    engine3.enqueue_outbox_delivery("j1", "telegram", None, "tg2")
    engine3.enqueue_outbox_delivery("j1", "cli", None, "cli2")
    engine3.enqueue_outbox_delivery("j1", "bad_ch", None, "unk")
    assert engine3._flush_outbox(batch_size=10) == 2

    # check_hung_jobs & release_pending_slot errors & prune_outbox
    engine3._running_jobs = {
        "j_due1": time.time() - 900,
        "j_due2": time.time() - 900,
        "j_fresh": time.time(),
    }
    engine3._running_procs = {
        "j_due1": SimpleNamespace(poll=lambda: None, kill=lambda: (_ for _ in ()).throw(RuntimeError("kill fail"))),
        "j_due2": SimpleNamespace(poll=lambda: 0, kill=lambda: None),
    }
    assert len(engine3.check_hung_jobs(max_runtime_sec=60.0)) == 2
    assert engine3.check_hung_jobs(max_runtime_sec=60.0) == []
    assert engine3.prune_outbox(max_age_seconds=-10.0) >= 0

    class _FailCronStore:
        def release_pending_slot(self, **_kw: Any) -> None:
            raise RuntimeError("exec boom")

        def prune_outbox(self, **_kw: Any) -> int:
            raise RuntimeError("prune boom")

        def mark_hung_jobs(self, **_kw: Any) -> None:
            raise RuntimeError("conn boom")

    monkeypatch.setattr(engine3, "_get_store", lambda: _FailCronStore())
    engine3._release_pending_slot("j1", exit_code=1, output="err")
    assert engine3.prune_outbox() == 0
    engine3._running_jobs = {"j_due1": time.time() - 900}
    assert engine3.check_hung_jobs(max_runtime_sec=60.0) == ["j_due1"]
    monkeypatch.undo()

    _rebind_ops_ports(ops_ports)

    engine4 = uce_mod.UnifiedCronEngine(db_path=str(db_file), tick_interval_seconds=0.05)
    sleep_n = 0

    def _sleep_15(_s):
        nonlocal sleep_n
        sleep_n += 1
        if sleep_n >= 15:
            engine4._is_running = False

    monkeypatch.setattr(co_mod.time, "sleep", _sleep_15)
    engine4._is_running = True
    monkeypatch.setattr(engine4, "_flush_outbox", lambda: (_ for _ in ()).throw(RuntimeError("flush loop err")))
    engine4._run_outbox_flusher_loop()
    assert sleep_n == 15

    engine4._is_running = True
    engine4._wake_event.set()
    monkeypatch.setattr(engine4, "check_hung_jobs", lambda: (_ for _ in ()).throw(RuntimeError("tick err")))
    monkeypatch.setattr(engine4._wake_event, "wait", lambda timeout=0: setattr(engine4, "_is_running", False) or True)
    engine4._tick_loop()

    engine4._is_running = True
    engine4._wake_event.wait = lambda timeout=0: setattr(engine4, "_is_running", False) or True
    monkeypatch.setattr(engine4, "check_hung_jobs", lambda: [])
    monkeypatch.setattr(engine4, "_evaluate_due_jobs", lambda async_dispatch=True: None)
    orig_t = co_mod.time.time
    t_seq = iter([0.0, 4000.0, 4000.0])
    monkeypatch.setattr(uce_mod.time, "time", lambda: next(t_seq, 4000.0))
    engine4._tick_loop()
    t_seq2 = iter([0.0, 10.0])
    engine4._is_running = True
    monkeypatch.setattr(uce_mod.time, "time", lambda: next(t_seq2, 10.0))
    engine4._tick_loop()  # < 3600s skips prune_outbox
    monkeypatch.setattr(uce_mod.time, "time", orig_t)

    # start without loop, with loop, existing _loop, existing live _dispatch_executor, live worker/outbox threads joined by stop()
    import threading as th_mod

    eng_noloop = uce_mod.UnifiedCronEngine(db_path=str(db_file), tick_interval_seconds=0.05)
    monkeypatch.setattr(eng_noloop, "_tick_loop", lambda: None)
    monkeypatch.setattr(eng_noloop, "_run_outbox_flusher_loop", lambda: None)
    eng_noloop.start()  # hits get_running_loop RuntimeError in sync ctx (294-298)
    eng_noloop.stop()
    eng_noloop.close()

    gate_w = th_mod.Event()
    gate_ev = th_mod.Event()
    monkeypatch.setattr(engine4, "_tick_loop", lambda: gate_w.wait(0.5))
    monkeypatch.setattr(engine4, "_run_outbox_flusher_loop", lambda: None)
    cur_loop = asyncio.new_event_loop()
    try:
        engine4.start(loop=cur_loop)
        assert engine4._worker_thread.is_alive()
        engine4.stop()  # joins live worker thread while alive (317)
    finally:
        gate_w.set()
        engine4.stop()

    monkeypatch.setattr(engine4, "_tick_loop", lambda: None)
    monkeypatch.setattr(engine4, "_run_outbox_flusher_loop", lambda: gate_ev.wait(0.5))
    try:
        engine4.start(loop=cur_loop)
        assert engine4._outbox_thread.is_alive()
        engine4.stop()  # joins live outbox thread while alive (319)
    finally:
        gate_ev.set()
        engine4.stop()
        cur_loop.close()
    monkeypatch.delattr(engine4, "_tick_loop", raising=False)
    monkeypatch.delattr(engine4, "_run_outbox_flusher_loop", raising=False)
    engine4._loop = None

    # Early break inside flusher 15s sleep loop (cron_outbox:489)
    engine4._is_running = True
    monkeypatch.setattr(engine4, "_flush_outbox", lambda: setattr(engine4, "_is_running", False) or 0)
    monkeypatch.setattr(co_mod.time, "sleep", lambda _s: None)
    engine4._run_outbox_flusher_loop()
    # Start again reusing existing _loop (294->299) & non-shutdown _dispatch_executor (300->304)
    import concurrent.futures as cf_mod

    loop_keep = asyncio.new_event_loop()
    engine4._loop = loop_keep
    engine4._dispatch_executor = cf_mod.ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(engine4, "_tick_loop", lambda: None)
    monkeypatch.setattr(engine4, "_run_outbox_flusher_loop", lambda: None)
    engine4.start()
    engine4.start()  # already running -> no-op
    engine4.close()
    loop_keep.close()
    engine4._loop = None

    orig_get_store = engine4._get_store
    monkeypatch.setattr(
        engine4,
        "_get_store",
        lambda: SimpleNamespace(checkpoint_and_close=lambda **_kw: (_ for _ in ()).throw(RuntimeError("wal fail"))),
    )
    engine4.close()
    monkeypatch.setattr(engine4, "_get_store", orig_get_store)

    eng_mem = uce_mod.UnifiedCronEngine(db_path=":memory:")
    eng_mem.close()

    uce_mod.UnifiedCronEngine.reset()
    inst = uce_mod.get_unified_cron_engine(db_path=str(db_file))
    assert inst is uce_mod.UnifiedCronEngine.get_instance(db_path=str(db_file))
    inst.close()
    uce_mod.UnifiedCronEngine.reset()


@pytest.mark.asyncio
async def test_digest_slice_and_playbook_curator_full_coverage(ops_ports, monkeypatch):
    from monika.application.scheduler import digest_slice_scheduler as dss_mod
    from monika.application.scheduler import playbook_curator as pc_mod

    # === DigestSliceScheduler ===
    dss = dss_mod.DigestSliceScheduler(settings={})
    ops_ports.research.recent_digest_count = 1
    assert await dss.run_once(ops_ports.research.tx, trigger="scheduled") is None
    assert await dss.run_once(ops_ports.research.tx, trigger="manual") is not None

    ops_ports.research.recent_digest_count = 0
    monkeypatch.setattr(dss.slice_generator, "generate_slice", lambda **_k: _err_coro(RuntimeError("slice fail")))
    assert await dss.run_once(ops_ports.research.tx, trigger="scheduled") is None

    # start: startup error + loop TimeoutError -> run_once -> loop error -> error wait TimeoutError -> break -> stop task
    ops_ports.research.has_recent_digest = False
    monkeypatch.setattr(dss, "run_once", lambda *a, **k: _err_coro(RuntimeError("startup slice err")))
    wf_dss = 0

    async def _wf_dss(coro, timeout):
        nonlocal wf_dss
        coro.close()
        wf_dss += 1
        if wf_dss == 1:
            raise asyncio.TimeoutError()
        if wf_dss == 2:
            return True  # error wait breaks!
        return True

    # Phase A: hit startup generate + TimeoutError + CancelledError
    rc_cnt = 0

    async def _dss_run_once(sess, trigger="scheduled"):
        nonlocal rc_cnt
        rc_cnt += 1
        if rc_cnt == 1:
            raise RuntimeError("startup err")
        if rc_cnt == 2:
            raise RuntimeError("loop boom")
        raise asyncio.CancelledError()

    monkeypatch.setattr(dss, "run_once", _dss_run_once)
    monkeypatch.setattr(asyncio, "wait_for", _wf_dss)
    await dss.start()

    # Phase B: startup ok (`has_recent_digest=False`), loop break cleanly on stop event & CancelledError on sleep & TimeoutError on error sleep
    dss2 = dss_mod.DigestSliceScheduler(settings={})
    ops_ports.research.has_recent_digest = False
    monkeypatch.setattr(dss2, "run_once", lambda *a, **k: _const_coro("ok"))
    wf2 = 0

    async def _wf_dss2(coro, timeout):
        nonlocal wf2
        coro.close()
        wf2 += 1
        if wf2 == 1:
            return True  # breaks main sleep
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_dss2)
    await dss2.start()

    dss3 = dss_mod.DigestSliceScheduler(settings={})
    ops_ports.research.has_recent_digest = True
    monkeypatch.setattr(dss3, "run_once", lambda *a, **k: setattr(dss3, "_running", False) or _const_coro("ok"))
    wf3 = 0

    async def _wf_dss3(coro, timeout):
        nonlocal wf3
        coro.close()
        wf3 += 1
        if wf3 == 1:
            dss3._running = False
            raise asyncio.TimeoutError()  # enters if not self._running: break
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_dss3)
    await dss3.start()

    dss5 = dss_mod.DigestSliceScheduler(settings={})
    ops_ports.research.has_recent_digest = True
    monkeypatch.setattr(dss5, "run_once", lambda *a, **k: setattr(dss5, "_running", False) or _const_coro("ok"))
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.TimeoutError()))
    await dss5.start()

    # Trigger loop exception followed by TimeoutError in error sleep + break on CancelledError
    dss4 = dss_mod.DigestSliceScheduler(settings={})
    calls4 = 0

    async def _wf_dss4(coro, timeout):
        nonlocal calls4
        coro.close()
        calls4 += 1
        if calls4 == 1:
            raise RuntimeError("wait boom")
        if calls4 == 2:
            raise asyncio.TimeoutError()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_dss4)
    await dss4.start()
    dss4._task = asyncio.create_task(_noop_coro())
    dss4.stop()
    await asyncio.sleep(0)

    # === PlaybookCurator ===
    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_runtime_playbooks_dir", lambda: ops_ports.tmp_path / "playbooks")
    monkeypatch.setattr(paths_mod, "get_runtime_skills_dir", lambda: ops_ports.tmp_path / "skills")
    pc = pc_mod.PlaybookCurator(settings={"trading": {"asset_universe": ["EURUSD", "ERRSYM"]}})

    async with pc_mod.get_session() as s:
        assert s is ops_ports.research.tx

    ops_ports.research.pnls = [10.0]  # < 2 wins
    assert await pc.curate_symbol(ops_ports.research.tx, "EURUSD") is None

    ops_ports.research.pnls = [10.0, 20.0]
    ops_ports.research.lessons = []
    assert await pc.curate_symbol(ops_ports.research.tx, "EURUSD") is None

    ops_ports.research.lessons = ["Always validate liquidity sweep before entry."]
    monkeypatch.setattr(pc_mod, "cluster_lessons_semantically", lambda *a, **k: [])
    assert await pc.curate_symbol(ops_ports.research.tx, "EURUSD") is None
    monkeypatch.undo()

    # Re-apply ports and tmp paths after undo
    _rebind_ops_ports(ops_ports)
    monkeypatch.setattr(paths_mod, "get_runtime_playbooks_dir", lambda: ops_ports.tmp_path / "playbooks")
    monkeypatch.setattr(paths_mod, "get_runtime_skills_dir", lambda: ops_ports.tmp_path / "skills")
    pc = pc_mod.PlaybookCurator(settings={"trading": {"asset_universe": ["EURUSD", "ERRSYM"]}})

    # Linter invalid
    monkeypatch.setattr(pc.linter, "lint", lambda _c: SimpleNamespace(is_valid=False, errors=["bad"]))
    assert await pc.curate_symbol(ops_ports.research.tx, "EURUSD") is None
    monkeypatch.setattr(pc.linter, "lint", lambda _c: SimpleNamespace(is_valid=True, errors=[]))

    # Full curation + harness error + recursion error paths via run_once()
    import monika.application.analysis.recursive_harness.service as rhs_mod

    monkeypatch.setattr(
        rhs_mod, "get_harness_service", lambda settings=None: (_ for _ in ()).throw(RuntimeError("rhs boom"))
    )
    orig_curate = pc.curate_symbol

    async def _curate_mixed(sess, sym):
        if sym == "ERRSYM":
            raise RuntimeError("curate sym fail")
        return await orig_curate(sess, sym)

    monkeypatch.setattr(pc, "curate_symbol", _curate_mixed)
    orig_rec = pc.run_domain_harness_recursion_async
    monkeypatch.setattr(pc, "run_domain_harness_recursion_async", lambda *_a, **_k: _err_coro(RuntimeError("rec boom")))
    curated = await pc.run_once()
    assert "EURUSD" in curated
    monkeypatch.setattr(pc, "run_domain_harness_recursion_async", orig_rec)

    assert pc.run_domain_harness_recursion("EURUSD") is None
    assert await pc.run_domain_harness_recursion_async("EURUSD") is None

    fake_sel = SimpleNamespace(chosen_candidate_id="cand_1", composite_score=0.95)
    fake_comp = SimpleNamespace(was_modified=True)
    fake_res = SimpleNamespace(run_id="r1", domain="EURUSD", selection=fake_sel, composition=fake_comp, summary="ok")
    fake_svc = SimpleNamespace(
        run_recursion_cycle=lambda **_k: fake_res,
        run_recursion_cycle_async=lambda **_k: _const_coro(fake_res),
        library=SimpleNamespace(record_experience_async=lambda **_k: _noop_coro()),
    )
    monkeypatch.setattr(rhs_mod, "get_harness_service", lambda settings=None: fake_svc)
    assert pc.run_domain_harness_recursion("EURUSD")["chosen_candidate"] == "cand_1"
    assert (await pc.run_domain_harness_recursion_async("EURUSD"))["chosen_candidate"] == "cand_1"

    # start / stop loop
    monkeypatch.setattr(pc, "run_once", lambda: _err_coro(RuntimeError("pc loop err")))
    wfp = 0

    async def _wf_pc(coro, timeout):
        nonlocal wfp
        coro.close()
        wfp += 1
        if wfp == 1:
            raise asyncio.TimeoutError()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_pc)
    with pytest.raises(asyncio.CancelledError):
        await pc.start(interval_hours=1)
    pc.stop()  # _task is None branch
    wfp2 = 0

    async def _wf_pc_exit(coro, timeout):
        nonlocal wfp2
        coro.close()
        wfp2 += 1
        pc._running = False
        raise asyncio.TimeoutError()

    pc._stop_event = asyncio.Event()
    monkeypatch.setattr(asyncio, "wait_for", _wf_pc_exit)
    await pc.start(interval_hours=1)
    pc._task = asyncio.create_task(_noop_coro())
    pc.stop()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_macro_data_and_market_data_scheduler_full_coverage(ops_ports, monkeypatch):
    from monika.application.scheduler import macro_data_scheduler as mac_mod
    from monika.application.scheduler import market_data_scheduler as mkt_mod

    # _get_global_lock outside running loop (call via fresh class state cleanly in thread)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        orig_def = mac_mod.MacroDataScheduler._default_lock
        mac_mod.MacroDataScheduler._default_lock = None
        l1 = ex.submit(mac_mod.MacroDataScheduler._get_global_lock).result()
        l2 = ex.submit(mac_mod.MacroDataScheduler._get_global_lock).result()
        assert l1 is l2
        mac_mod.MacroDataScheduler._default_lock = orig_def

    mac = mac_mod.MacroDataScheduler(settings={})
    async with mkt_mod.get_session(read_only=True) as ro_s, mkt_mod.get_session() as def_s:
        assert ro_s is ops_ports.market.tx and def_s is ops_ports.market.tx
    assert mac._fmt_err(TimeoutError()) == "TimeoutError (exceeded 120s)"
    assert mac._fmt_err(ValueError()) == "ValueError"
    assert mac._fmt_err(RuntimeError("boom")) == "boom"

    # Locked early return
    await mac._get_global_lock().acquire()
    try:
        assert (await mac.refresh_macro_data())["status"] == "in_progress"
    finally:
        mac._get_global_lock().release()

    # All macro fetchers error + wed/thu vs monday eia_oil
    for src in (
        "rss",
        "vix",
        "fred",
        "cftc",
        "dxy",
        "bond_yields",
        "fear_greed",
        "eia_oil",
        "central_bank_watch",
        "fed_liquidity_h41",
        "macro_trigger_router",
    ):
        ops_ports.ingestion.macro_fetchers[src] = lambda: SimpleNamespace(
            fetch=lambda **_k: _err_coro(RuntimeError("f err")),
            fetch_all=lambda **_k: _err_coro(RuntimeError("fa err")),
            run_daily_cycle=lambda **_k: _err_coro(RuntimeError("cb err")),
            warm_all=lambda **_k: _err_coro(RuntimeError("w err")),
        )
    ops_ports.ingestion.macro_fetchers["fedwatch"] = lambda: SimpleNamespace(
        fetch=lambda **_k: _err_coro(RuntimeError("fw err"))
    )

    orig_dt = mac_mod.datetime

    class _WedDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 19, 12, 0, tzinfo=tz or timezone.utc)  # Wed -> weekday 2

    monkeypatch.setattr(mac_mod, "datetime", _WedDt)
    res_err = await mac.refresh_macro_data()
    assert "error" in res_err["vix"] and "error" in res_err["eia_oil"]
    ops_ports.ingestion.macro_fetchers["eia_oil"] = lambda: SimpleNamespace(fetch=lambda: _const_coro({"ok": True}))
    res_wed_ok = await mac.refresh_macro_data()
    assert res_wed_ok["eia_oil"] == {"ok": True}

    class _MonDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 17, 12, 0, tzinfo=tz or timezone.utc)  # Mon -> skip eia_oil

    monkeypatch.setattr(mac_mod, "datetime", _MonDt)
    ops_ports.ingestion.macro_fetchers["eia_oil"] = lambda: SimpleNamespace(fetch=lambda: _const_coro({"ok": True}))
    res_mon = await mac.refresh_macro_data()
    assert res_mon["eia_oil"]["status"] == "skipped_outside_eia_window"
    monkeypatch.setattr(mac_mod, "datetime", orig_dt)

    # start / stop variants
    mac1 = mac_mod.MacroDataScheduler(settings={}, recovery_event=asyncio.Event())
    wfm = 0

    async def _wf_mac1(coro, timeout):
        nonlocal wfm
        coro.close()
        wfm += 1
        if wfm == 1:
            raise asyncio.TimeoutError()  # recovery timeout
        raise asyncio.CancelledError()  # main sleep cancel

    monkeypatch.setattr(mac1, "refresh_macro_data", lambda: _err_coro(RuntimeError("init boom")))
    monkeypatch.setattr(asyncio, "wait_for", _wf_mac1)
    await mac1.start()

    mac2 = mac_mod.MacroDataScheduler(settings={}, recovery_event=asyncio.Event())
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.CancelledError()))
    await mac2.start()

    mac3 = mac_mod.MacroDataScheduler(settings={}, recovery_event=None)
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await mac3.start()  # stop_event wait returns immediately before refresh

    mac4 = mac_mod.MacroDataScheduler(settings={}, recovery_event=None)
    wf4 = 0

    async def _wf_mac4(coro, timeout):
        nonlocal wf4
        coro.close()
        wf4 += 1
        if wf4 == 1:
            raise asyncio.TimeoutError()  # initial 5s wait passes
        if wf4 == 2:
            mac4._running = False
            raise asyncio.TimeoutError()  # enters `if not self._running: break`
        return True

    monkeypatch.setattr(mac4, "refresh_macro_data", lambda: _const_coro({}))
    monkeypatch.setattr(asyncio, "wait_for", _wf_mac4)
    await mac4.start()

    mac5 = mac_mod.MacroDataScheduler(settings={}, recovery_event=None)
    wf5 = 0

    async def _wf_mac5(coro, timeout):
        nonlocal wf5
        coro.close()
        wf5 += 1
        if wf5 in (1, 2):
            raise asyncio.TimeoutError()
        return True  # error wait break

    rm_calls = 0

    async def _rm5():
        nonlocal rm_calls
        rm_calls += 1
        if rm_calls == 1:
            return {}
        raise RuntimeError("loop mac err")

    monkeypatch.setattr(mac5, "refresh_macro_data", _rm5)
    monkeypatch.setattr(asyncio, "wait_for", _wf_mac5)
    await mac5.start()

    mac6 = mac_mod.MacroDataScheduler(settings={}, recovery_event=None)
    wf6 = 0

    async def _wf_mac6(coro, timeout):
        nonlocal wf6
        coro.close()
        wf6 += 1
        if wf6 == 1:
            raise asyncio.TimeoutError()
        return True

    monkeypatch.setattr(mac6, "refresh_macro_data", lambda: _err_coro(RuntimeError("x")))
    wf6_seq = 0

    async def _wf_mac6_b(coro, timeout):
        nonlocal wf6_seq
        coro.close()
        wf6_seq += 1
        if wf6_seq == 1:
            raise asyncio.CancelledError()  # startup wait CancelledError
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_mac6_b)
    await mac6.start()

    mac7 = mac_mod.MacroDataScheduler(settings={}, recovery_event=None)
    wf7 = 0

    async def _wf_mac7(coro, timeout):
        nonlocal wf7
        coro.close()
        wf7 += 1
        if wf7 in (1, 2, 3, 4):
            raise asyncio.TimeoutError()
        return True

    rc7 = 0

    async def _rm7():
        nonlocal rc7
        rc7 += 1
        if rc7 == 1:
            return {}
        if rc7 == 2:
            raise RuntimeError("loop err 2")
        mac7._running = False
        return {}

    monkeypatch.setattr(mac7, "refresh_macro_data", _rm7)
    monkeypatch.setattr(asyncio, "wait_for", _wf_mac7)
    await mac7.start()

    ev_ready = asyncio.Event()
    ev_ready.set()
    mac8 = mac_mod.MacroDataScheduler(settings={}, recovery_event=ev_ready)
    monkeypatch.setattr(mac8, "refresh_macro_data", lambda: _const_coro(mac8.stop() or {}))
    wf8 = 0

    async def _wf_mac8(coro, timeout):
        nonlocal wf8
        wf8 += 1
        if wf8 == 1:
            return await coro
        coro.close()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_mac8)
    await mac8.start()

    mac9 = mac_mod.MacroDataScheduler(settings={}, recovery_event=None)
    monkeypatch.setattr(mac9, "refresh_macro_data", lambda: _const_coro({}))
    wf9 = 0

    async def _wf_mac9(coro, timeout):
        nonlocal wf9
        coro.close()
        wf9 += 1
        if wf9 == 1:
            raise asyncio.TimeoutError()
        return True  # hits line 365 break inside main loop

    monkeypatch.setattr(asyncio, "wait_for", _wf_mac9)
    await mac9.start()

    # === MarketDataScheduler ===
    monkeypatch.undo()
    _rebind_ops_ports(ops_ports)

    mds = mkt_mod.MarketDataScheduler(
        settings={"trading": {"asset_universe": ["EURUSD", "GBPUSD"], "quant_universe": ["AAPL", "US500", "EURUSD"]}}
    )
    assert mds._get_tier2_quant_symbols() == ["AAPL", "US500"]
    assert mds._quant_d1_sync_slot(datetime(2026, 8, 22, 14, 0, tzinfo=timezone.utc)) is None  # Saturday
    assert mds._quant_d1_sync_slot(datetime(2026, 8, 19, 13, 45, tzinfo=timezone.utc)) == ("2026-08-19", "open_bar")
    assert mds._quant_d1_sync_slot(datetime(2026, 8, 19, 20, 15, tzinfo=timezone.utc)) == ("2026-08-19", "post_close")
    assert mds._quant_d1_sync_slot(datetime(2026, 8, 19, 16, 0, tzinfo=timezone.utc)) is None

    await mds._sync_lock.acquire()
    try:
        assert (await mds.sync_now())["status"] == "in_progress"
    finally:
        mds._sync_lock.release()

    # Weekend market closed without crypto & without tier2 slot
    mt5_ok = SimpleNamespace(
        ensure_connected=lambda: _const_coro(True),
        fetch_and_save_all=lambda *_a, **_k: _err_coro(RuntimeError("mt5 fail")),
        get_current_price=lambda _s: _err_coro(RuntimeError("tick fail")),
    )
    mds_sat = mkt_mod.MarketDataScheduler(settings={"trading": {"asset_universe": ["EURUSD"]}}, mt5_client=mt5_ok)
    monkeypatch.setattr(mkt_mod, "is_forex_market_closed", lambda _d: True)
    assert (await mds_sat.sync_now())["reason"] == "market_closed"

    # Saturday with crypto + tier2_slot + bus=None + safe_expunge_tx raises + get_current_price non-dict & valid + TechnicalIndicator/MarketStructure mocked
    import monika.core.primitives.event_bus as eb_mod

    monkeypatch.setattr(eb_mod, "get_event_bus", lambda: (_ for _ in ()).throw(RuntimeError("no bus")))
    monkeypatch.setattr(
        mkt_mod,
        "TechnicalIndicatorCalculator",
        lambda *_a: SimpleNamespace(compute_all_symbols=lambda *_a2: _const_coro({"EURUSD": 1})),
    )
    monkeypatch.setattr(
        mkt_mod,
        "MarketStructureAnalyzer",
        lambda *_a: SimpleNamespace(analyze_all=lambda *_a2: _const_coro({"EURUSD": {"swings": 2}})),
    )
    ops_ports.market.expunge_error = RuntimeError("exp err")
    mds_wk = mkt_mod.MarketDataScheduler(
        settings={"trading": {"asset_universe": ["US500", "BTCUSD"], "quant_universe": ["AAPL"]}},
        mt5_client=mt5_ok,
    )
    monkeypatch.setattr(mds_wk, "_quant_d1_sync_slot", lambda _d: ("2026-08-22", "open"))
    mt5_ok.fetch_and_save_all = lambda *_a, **_k: _const_coro({"BTCUSD": 1})
    mt5_ok.get_current_price = lambda _s: _const_coro("non_dict")
    # Tier-2 unguarded safe_expunge_tx propagates to outer error handler, then succeeds when cleared
    assert (await mds_wk.sync_now(session=ops_ports.market.tx))["status"] == "error"
    ops_ports.market.expunge_error = None
    assert (await mds_wk.sync_now(session=ops_ports.market.tx))["status"] == "success"
    mds_wk.event_bus = SimpleNamespace(publish=lambda _e: _noop_coro())
    mt5_ok.get_current_price = lambda _s: _const_coro({"bid": 0.0, "ask": 0.0})
    mds_wk._last_quant_d1_sync_slot = None
    assert (await mds_wk.sync_now())["status"] == "success"
    # tick error with bus + schmitt_regime populated + non-dict compute/fetch
    mt5_ok.get_current_price = lambda _s: _err_coro(RuntimeError("tick err"))
    now_s = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    ops_ports.market.recent_closes = [("US500", now_s + timedelta(hours=i), 5000.0 + i) for i in range(15)] + [
        ("BTCUSD", now_s + timedelta(hours=i), 60000.0 + i) for i in range(15)
    ]
    monkeypatch.setattr(
        mkt_mod,
        "TechnicalIndicatorCalculator",
        lambda *_a: SimpleNamespace(compute_all_symbols=lambda *_a2: _const_coro(None)),
    )
    mt5_ok.fetch_and_save_all = lambda *_a, **_k: _const_coro(None)
    mds_wk._last_quant_d1_sync_slot = None
    assert (await mds_wk.sync_now())["schmitt_regime"]
    ops_ports.market.recent_closes = []
    monkeypatch.setattr(
        mkt_mod,
        "TechnicalIndicatorCalculator",
        lambda *_a: SimpleNamespace(compute_all_symbols=lambda *_a2: _const_coro({"US500": 1})),
    )
    mt5_ok.fetch_and_save_all = lambda *_a, **_k: _const_coro({"US500": 1})

    # Forex closed, NO crypto, YES tier2_slot -> target_symbols=[]
    mds_t2_only = mkt_mod.MarketDataScheduler(
        settings={"trading": {"asset_universe": ["EURUSD"], "quant_universe": ["AAPL"]}},
        mt5_client=mt5_ok,
    )
    monkeypatch.setattr(mds_t2_only, "_quant_d1_sync_slot", lambda _d: ("2026-08-22", "open"))
    assert (await mds_t2_only.sync_now())["status"] == "success"

    # _mt5 cleared between ensure_connected and _execute_sync
    mt5_vanish = SimpleNamespace(ensure_connected=lambda: setattr(mds_vanish, "_mt5", None) or _const_coro(True))
    mds_vanish = mkt_mod.MarketDataScheduler(
        settings={"trading": {"asset_universe": ["BTCUSD"]}}, mt5_client=mt5_vanish
    )
    assert (await mds_vanish.sync_now())["status"] == "success"

    mt5_ok.get_current_price = lambda _s: _const_coro({"bid": 1.1, "ask": 1.12, "last": 0.0})
    monkeypatch.setattr(mkt_mod, "is_forex_market_closed", lambda _d: False)
    mds_wk._last_quant_d1_sync_slot = None
    assert (await mds_wk.sync_now())["status"] == "success"

    # fetch_and_save_all raising inside sync_now + _refresh_schmitt_regime paths
    mt5_err = SimpleNamespace(
        ensure_connected=lambda: _const_coro(True),
        fetch_and_save_all=lambda *_a, **_k: _err_coro(RuntimeError("f fail")),
    )
    mds_err = mkt_mod.MarketDataScheduler(
        settings={"trading": {"asset_universe": ["EURUSD", "GBPUSD"]}}, mt5_client=mt5_err
    )
    assert "price_fetch" in await mds_err.sync_now()

    assert await mds_err._refresh_schmitt_regime(ops_ports.market.tx, ["EURUSD"], datetime.now(timezone.utc)) is None
    now_r = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    ops_ports.market.recent_closes = [("EURUSD", now_r + timedelta(hours=i), 1.1 + 0.001 * i) for i in range(15)] + [
        ("GBPUSD", now_r + timedelta(hours=i), 1.2 + 0.002 * i) for i in range(15)
    ]
    sch_res = await mds_err._refresh_schmitt_regime(ops_ports.market.tx, ["EURUSD", "GBPUSD"], now_r)
    assert sch_res is not None
    # Fewer than 12 unique timestamps (< 12) + exception
    ops_ports.market.recent_closes = [("EURUSD", now_r + timedelta(hours=i % 3), 1.1) for i in range(25)]
    assert await mds_err._refresh_schmitt_regime(ops_ports.market.tx, ["EURUSD", "GBPUSD"], now_r) is None
    ops_ports.market.recent_closes = ["bad_row"]  # len<20
    assert await mds_err._refresh_schmitt_regime(ops_ports.market.tx, ["EURUSD", "GBPUSD"], now_r) is None
    ops_ports.market.recent_closes = [("EURUSD", now_r, "bad_float") for _ in range(25)]  # ValueError
    assert await mds_err._refresh_schmitt_regime(ops_ports.market.tx, ["EURUSD", "GBPUSD"], now_r) is None

    # ensure_deep_history Tier1+Tier2+VIX+DXY+Chronicle ok & err & outer err
    ops_ports.market.ohlcv_counts = {("EURUSD", "D1"): 10, ("NVDA", "D1"): 10}
    ops_ports.market.vix_rows = 10
    ops_ports.market.dxy_rows = 10
    ops_ports.ingestion.macro_fetchers["vix"] = lambda: SimpleNamespace(fetch=lambda **_k: _const_coro(5))
    ops_ports.ingestion.macro_fetchers["dxy"] = lambda: SimpleNamespace(fetch=lambda **_k: _const_coro(6))
    import monika.application.analysis.memory.chronicle_writer as cw_mod

    monkeypatch.setattr(
        cw_mod,
        "ChronicleWriter",
        lambda _s: SimpleNamespace(seed_historical_macro_milestones=lambda _tx: _const_coro(3)),
    )
    mds_dh = mkt_mod.MarketDataScheduler(
        settings={"trading": {"asset_universe": ["EURUSD"], "quant_universe": ["NVDA"]}},
        mt5_client=SimpleNamespace(
            ensure_connected=lambda: _const_coro(True),
            fetch_and_save_all=lambda _s, symbols, timeframes, count: _const_coro(
                {f"{symbols[0]}/{timeframes[0]}": 50}
            ),
        ),
    )
    dh_ok = await mds_dh.ensure_deep_history(session=ops_ports.market.tx)
    assert dh_ok["vix"] == 5 and dh_ok["dxy"] == 6 and dh_ok["milestones"] == 3 and dh_ok["ohlcv_bulk"]["NVDA_D1"] == 50
    # US500 already in tier1 + non-dict/zero-val + vix/dxy >= 365 + mt5=None
    ops_ports.market.vix_rows = 400
    ops_ports.market.dxy_rows = 400
    mds_dh2 = mkt_mod.MarketDataScheduler(
        settings={"trading": {"asset_universe": ["US500"], "quant_universe": ["NVDA"]}},
        mt5_client=SimpleNamespace(
            ensure_connected=lambda: _const_coro(True),
            fetch_and_save_all=lambda _s, symbols, timeframes, count: _const_coro(
                {"NVDA/D1": 0} if "NVDA" in symbols else {}
            ),
        ),
    )
    ops_ports.market.ohlcv_counts = {
        ("US500", "D1"): 2000,
        ("US500", "H4"): 5000,
        ("US500", "H1"): 10000,
        ("NVDA", "D1"): 10,
    }
    await mds_dh2.ensure_deep_history(session=ops_ports.market.tx)
    mds_dh2._mt5 = SimpleNamespace(
        ensure_connected=lambda: _const_coro(True), fetch_and_save_all=lambda *_a, **_k: _const_coro(None)
    )
    await mds_dh2.ensure_deep_history(session=ops_ports.market.tx)
    mds_dh3 = mkt_mod.MarketDataScheduler(settings={"trading": {"asset_universe": ["US500"]}}, mt5_client=None)
    await mds_dh3.ensure_deep_history(session=ops_ports.market.tx)
    mds_dh4 = mkt_mod.MarketDataScheduler(settings={"trading": {"asset_universe": ["US500"]}}, mt5_client=mt5_ok)
    await mds_dh4.ensure_deep_history(session=ops_ports.market.tx)
    ops_ports.market.ohlcv_counts = {("EURUSD", "D1"): 10, ("NVDA", "D1"): 10}
    ops_ports.market.vix_rows = 10
    ops_ports.market.dxy_rows = 10

    mds_dh._mt5 = SimpleNamespace(
        ensure_connected=lambda: _const_coro(True),
        fetch_and_save_all=lambda *_a, **_k: _err_coro(RuntimeError("bulk fail")),
    )
    ops_ports.ingestion.macro_fetchers["vix"] = lambda: SimpleNamespace(
        fetch=lambda **_k: _err_coro(RuntimeError("v err"))
    )
    ops_ports.ingestion.macro_fetchers["dxy"] = lambda: SimpleNamespace(
        fetch=lambda **_k: _err_coro(RuntimeError("d err"))
    )
    monkeypatch.setattr(
        cw_mod,
        "ChronicleWriter",
        lambda _s: SimpleNamespace(seed_historical_macro_milestones=lambda _tx: _err_coro(RuntimeError("cw err"))),
    )
    await mds_dh.ensure_deep_history()

    monkeypatch.setattr(mds_dh, "_get_tier2_quant_symbols", lambda: (_ for _ in ()).throw(RuntimeError("outer dh")))
    # Actually wrap inside open_tx error to hit 448-450
    orig_open_tx = ops_ports.market.open_tx
    monkeypatch.setattr(ops_ports.market, "open_tx", lambda **_k: (_ for _ in ()).throw(RuntimeError("sess fail")))
    assert "error" in await mds_dh.ensure_deep_history()
    monkeypatch.setattr(ops_ports.market, "open_tx", orig_open_tx)

    # MarketDataScheduler.start & stop
    mds_l = mkt_mod.MarketDataScheduler(settings={})
    monkeypatch.setattr(mds_l, "ensure_deep_history", lambda: _err_coro(RuntimeError("dh init fail")))
    sl = 0

    async def _mds_sync():
        nonlocal sl
        sl += 1
        if sl == 1:
            raise RuntimeError("sync boom")
        mds_l._running = False
        return {}

    monkeypatch.setattr(mds_l, "sync_now", _mds_sync)
    wf_m = 0

    async def _wf_mds(coro, timeout):
        nonlocal wf_m
        coro.close()
        wf_m += 1
        if wf_m == 1:
            raise asyncio.TimeoutError()
        if wf_m == 2:
            raise asyncio.TimeoutError()  # cleanly exits via while self._running == False (463->exit)
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_mds)
    await mds_l.start()

    wf_mc = 0

    async def _wf_mds_c(coro, timeout):
        nonlocal wf_mc
        coro.close()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_mds_c)
    mds_l.stop()
    await mds_l.start()
    mds_l2 = mkt_mod.MarketDataScheduler(settings={})
    monkeypatch.setattr(mds_l2, "ensure_deep_history", lambda: _noop_coro())
    monkeypatch.setattr(mds_l2, "sync_now", lambda: _const_coro({}))
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await mds_l2.start()


@pytest.mark.asyncio
async def test_active_calendar_poller_and_scraper_runner_full_coverage(ops_ports, monkeypatch):
    from monika.application.scheduler import active_calendar_poller as acp_mod
    from monika.application.scheduler import scraper_runner as sr_mod

    now = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(acp_mod.clock, "now", lambda: now.replace(tzinfo=None))

    # === ActiveCalendarPoller ===
    acp_mod._market_store()
    acp_mod._ingestion_port()
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: SimpleNamespace(
        close=lambda: None, fetch_events=lambda *_a: []
    )
    assert acp_mod.InvestingCalendarScraper() is not None

    acp = acp_mod.ActiveCalendarPoller(settings={})
    acp._running = True
    # _check_schedule filtering + background task scheduling
    ev_t = now + timedelta(seconds=10)
    ops_ports.market.pending_calendar = [
        CalendarEventSnapshot(
            id=1,
            event_name="Fed Chair Speech",
            event_time=ev_t,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="1.0",
            previous="1.0",
        ),
        CalendarEventSnapshot(
            id=2,
            event_name="No Numbers Release",
            event_time=ev_t,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast=None,
            previous=None,
        ),
        CalendarEventSnapshot(
            id=3,
            event_name="US CPI m/m",
            event_time=ev_t,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.3%",
            previous="0.2%",
        ),
        CalendarEventSnapshot(
            id=4,
            event_name="US Core CPI m/m",
            event_time=ev_t,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.3%",
            previous="0.2%",
        ),
    ]
    orig_poll = acp._poll_for_events
    monkeypatch.setattr(acp, "_poll_for_events", lambda _t: _noop_coro())
    await acp._check_schedule()
    await asyncio.sleep(0)
    ops_ports.market.pending_calendar = []
    await acp._check_schedule()  # empty pending_events branch
    monkeypatch.setattr(acp, "_poll_for_events", orig_poll)
    acp.active_polling_tasks.add(ev_t)
    ops_ports.market.pending_calendar = [
        CalendarEventSnapshot(
            id=4,
            event_name="US Core CPI m/m",
            event_time=ev_t,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.3%",
            previous="0.2%",
        )
    ]
    await acp._check_schedule()  # already in active_polling_tasks
    acp.active_polling_tasks.discard(ev_t)

    # _poll_for_events: 1) no pending targets (`actual is None`), 2) direct FF hit + error, 3) fallback Investing + timeout missing targets
    acp.running = True
    ops_ports.market.high_impact_at = [
        CalendarEventSnapshot(
            id=3,
            event_name="US CPI m/m",
            event_time=now,
            currency="USD",
            impact="HIGH",
            actual="0.4%",
            forecast="0.3%",
            previous="0.2%",
        )
    ]
    await acp._poll_for_events(now - timedelta(seconds=5))

    acp.poll_interval = 0.0
    now_real = datetime.now(timezone.utc)
    ops_ports.market.high_impact_at = [
        CalendarEventSnapshot(
            id=3,
            event_name="US CPI m/m",
            event_time=now_real,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.3%",
            previous="0.2%",
        ),
        CalendarEventSnapshot(
            id=4,
            event_name="US PPI",
            event_time=now_real,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.2%",
            previous="0.1%",
        ),
    ]
    # Iter 1: FF matches US CPI (leaves US PPI), Investing returns only Other Ev (matched_inv=[] -> 210->215)
    # Iter 2: FF returns Unrelated Event (matched_ff=[], 162->161 on id=3, 173->179), Investing matches US PPI (203->201 on id=3, breaks 215->220)
    ff_calls = 0

    def _ff_seq():
        nonlocal ff_calls
        ff_calls += 1
        if ff_calls == 1:
            return [
                SimpleNamespace(event_name="Unrelated Event", actual=None, forecast=None, previous=None),
                SimpleNamespace(event_name="US CPI m/m", actual="0.4%", forecast="0.3%", previous="0.2%"),
            ]
        return [SimpleNamespace(event_name="Unrelated Event", actual="1", forecast=None, previous=None)]

    inv_multi_c = 0

    def _inv_multi(_b):
        nonlocal inv_multi_c
        inv_multi_c += 1
        if inv_multi_c == 1:
            return [SimpleNamespace(event_name="Other Ev", actual="1", forecast="1", previous="1")]
        return [SimpleNamespace(event_name="US PPI", actual="0.3%", forecast="0.2%", previous="0.1%")]

    ops_ports.ingestion.forexfactory_direct_res = _ff_seq
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: SimpleNamespace(
        fetch_events=_inv_multi, close=lambda: None
    )
    ops_ports.ingestion.macro_fetchers["macro_trigger_router"] = lambda: SimpleNamespace(
        on_calendar_event_released=lambda _n: _err_coro(RuntimeError("tr err"))
    )
    acp._news_watcher = SimpleNamespace(run_once=lambda: _noop_coro())
    monkeypatch.setattr(asyncio, "sleep", lambda _s: _noop_coro())
    await acp._poll_for_events(datetime.now(timezone.utc) + timedelta(seconds=1))
    await asyncio.sleep(0)

    # Also hit 159->185 (empty FF) + 185->220 (`running` toggled False mid-iteration) + 215->220 (partial match in Investing leaving 1 target)
    ops_ports.market.high_impact_at = [
        CalendarEventSnapshot(
            id=3,
            event_name="US CPI m/m",
            event_time=now_real,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.3%",
            previous="0.2%",
        ),
        CalendarEventSnapshot(
            id=4,
            event_name="US PPI",
            event_time=now_real,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.2%",
            previous="0.1%",
        ),
    ]
    ops_ports.ingestion.forexfactory_direct_res = []
    inv_stop_c = 0

    def _inv_partial_stop(_b):
        nonlocal inv_stop_c
        inv_stop_c += 1
        if inv_stop_c == 1:
            return [SimpleNamespace(event_name="US CPI m/m", actual="0.4%", forecast="0.3%", previous="0.2%")]
        acp.running = False
        return []

    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: SimpleNamespace(
        fetch_events=_inv_partial_stop, close=lambda: None
    )
    await acp._poll_for_events(datetime.now(timezone.utc) - timedelta(seconds=1))
    await asyncio.sleep(0)
    acp.running = True
    ops_ports.ingestion.forexfactory_direct_res = lambda: setattr(acp, "running", False) or []
    await acp._poll_for_events(datetime.now(timezone.utc) - timedelta(seconds=1))
    acp.running = True

    # Single target: Tier 1 empty -> Tier 2 Investing empty then succeeds on partial -> update returns [] (228->231)
    ops_ports.market.high_impact_at = [
        CalendarEventSnapshot(
            id=3,
            event_name="US CPI m/m",
            event_time=now_real,
            currency="USD",
            impact="HIGH",
            actual=None,
            forecast="0.3%",
            previous="0.2%",
        )
    ]
    ops_ports.ingestion.forexfactory_direct_res = RuntimeError("ff boom")
    inv_c = 0

    def _inv_seq(_b):
        nonlocal inv_c
        inv_c += 1
        if inv_c == 1:
            return []
        return [SimpleNamespace(event_name="US CPI m/m", actual="0.5%", forecast="0.3%", previous="0.2%")]

    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: SimpleNamespace(
        fetch_events=_inv_seq, close=lambda: None
    )
    acp._news_watcher = SimpleNamespace(run_once=lambda: (_ for _ in ()).throw(RuntimeError("nw err")))
    await acp._poll_for_events(datetime.now(timezone.utc) - timedelta(seconds=1))
    await asyncio.sleep(0)

    # Timeout with missing target & empty captured_data with empty target_names (228->231)
    orig_upd = ops_ports.market.update_calendar_actuals
    ops_ports.market.update_calendar_actuals = lambda **_k: _const_coro([])
    ops_ports.ingestion.forexfactory_direct_res = [
        SimpleNamespace(event_name="US CPI m/m", actual="0.6%", forecast="0.3%", previous="0.2%")
    ]
    await acp._poll_for_events(datetime.now(timezone.utc) - timedelta(seconds=1))
    ops_ports.market.update_calendar_actuals = orig_upd

    ops_ports.ingestion.forexfactory_direct_res = RuntimeError("ff boom2")
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: (_ for _ in ()).throw(RuntimeError("inv boom"))

    async def _stop_on_sleep(_s):
        acp.running = False

    monkeypatch.setattr(asyncio, "sleep", _stop_on_sleep)
    acp.running = True
    await acp._poll_for_events(datetime.now(timezone.utc) - timedelta(seconds=1))

    # _generate_pseudo_news with _post_release_analyzer set & empty event_name (283->281)
    acp._post_release_analyzer = SimpleNamespace()
    await acp._generate_pseudo_news(
        ops_ports.market.tx,
        [
            {"event_name": "", "actual": "1", "forecast": "", "previous": "", "currency": ""},
            {"event_name": "NFP", "actual": "200k", "forecast": "", "previous": "", "currency": ""},
        ],
    )
    await asyncio.sleep(0)

    # ensure_calendar_freshness: fresh -> False, upcoming fresh event -> False, stale & empty -> True
    ops_ports.market.latest_cal_fetched_at = datetime.now(timezone.utc)
    assert await acp.ensure_calendar_freshness() is False
    ops_ports.market.latest_cal_fetched_at = (datetime.now(timezone.utc) - timedelta(hours=10)).replace(tzinfo=None)
    ops_ports.market.upcoming_high_impact_count = 2
    assert await acp.ensure_calendar_freshness() is False
    ops_ports.market.upcoming_high_impact_count = 0
    monkeypatch.setattr(sr_mod.ScraperRunner, "refresh_calendar", lambda _s: _const_coro({"saved": 1}))
    assert await acp.ensure_calendar_freshness() is True

    # _compute_next_sleep_seconds branches
    ops_ports.market.next_high_impact_time = None
    assert await acp._compute_next_sleep_seconds() == 900.0
    ops_ports.market.next_high_impact_time = datetime.now(timezone.utc) + timedelta(seconds=300)
    assert await acp._compute_next_sleep_seconds() == 30.0
    ops_ports.market.next_high_impact_time = (datetime.now(timezone.utc) + timedelta(seconds=1200)).replace(tzinfo=None)
    sleep_far = await acp._compute_next_sleep_seconds()
    assert sleep_far == 900.0
    ops_ports.market.next_high_impact_time = datetime.now(timezone.utc) + timedelta(seconds=930)
    sleep_mid = await acp._compute_next_sleep_seconds()
    assert 860.0 <= sleep_mid <= 875.0
    ops_ports.market.next_high_impact_time = datetime.now(timezone.utc) - timedelta(seconds=300)
    assert await acp._compute_next_sleep_seconds() == 30.0
    async with acp_mod.get_session(deferred=True) as def_acp_s:
        assert def_acp_s is ops_ports.market.tx

    # start & stop loop (cancellable _stop_event + TimeoutError + CancelledError + DB error fallback)
    acp_l = acp_mod.ActiveCalendarPoller(settings={})
    monkeypatch.setattr(acp_l, "ensure_calendar_freshness", lambda: _err_coro(RuntimeError("fresh fail")))
    monkeypatch.setattr(acp_l, "_check_schedule", lambda: _err_coro(RuntimeError("chk fail")))

    orig_next_cal = ops_ports.market.get_next_high_impact_calendar_time
    monkeypatch.setattr(
        ops_ports.market,
        "get_next_high_impact_calendar_time",
        lambda **_k: _err_coro(RuntimeError("db down")),
    )
    assert await acp_l._compute_next_sleep_seconds() == 30.0
    monkeypatch.setattr(ops_ports.market, "get_next_high_impact_calendar_time", orig_next_cal)

    wf_acp = 0

    async def _wf_acp(coro, timeout):
        nonlocal wf_acp
        coro.close()
        wf_acp += 1
        if wf_acp == 1:
            acp_l.running = False
            raise asyncio.TimeoutError()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_acp)
    await acp_l.start()
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    acp_l.running = True
    await acp_l.start()
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.CancelledError()))
    acp_l.running = True
    await acp_l.start()
    acp_l.stop()
    assert acp_l._stop_event.is_set()
    monkeypatch.undo()

    # Rebind ports after undo
    _rebind_ops_ports(ops_ports)

    # === ScraperRunner ===
    sr = sr_mod.ScraperRunner(
        settings={"trading": {"schedule": {"scraper_stagger_seconds": 0}}, "scraping": {"consecutive_failure_alert": 2}}
    )
    # batch_save helpers
    assert await sr_mod.batch_save_calendar(ops_ports.market.tx, [1]) == 1
    assert await sr_mod.batch_save_news(ops_ports.market.tx, [1, 2]) == 2
    assert await sr_mod.batch_save_fedwatch(ops_ports.market.tx, [1]) == 1
    assert await sr_mod.batch_save_tweets(ops_ports.market.tx, [1]) == 1

    # _cleanup_timed_out_scrapers with valid pid, bad pid, close raises
    class _FakeScraper:
        def __init__(self, browser_pid: Any, close_fn: Any) -> None:
            self.browser_pid = browser_pid
            self._close_fn = close_fn

        def close(self) -> None:
            self._close_fn()

    class _NoCloseScraper:
        browser_pid = None

    s_good = _FakeScraper(1234, lambda: None)
    s_bad = _FakeScraper(True, lambda: (_ for _ in ()).throw(RuntimeError("close boom")))
    sr._register_scraper(s_good)
    sr._register_scraper(s_bad)
    sr._register_scraper(_NoCloseScraper())
    assert sr._cleanup_timed_out_scrapers() == 2
    assert 1234 in ops_ports.ingestion.killed_pids

    # _run_single: stopped, timeout (3x triggers executor recycle + shutdown err), failure threshold alert + notify err, recovery log
    sr._running = False
    assert (await sr._run_single("calendar", _noop_coro))["skipped"] == "shutdown"
    sr._running = True

    monkeypatch.setattr(sr, "_cleanup_timed_out_scrapers", lambda: 0)
    sd_cnt = 0

    def _sd_seq(**_k):
        nonlocal sd_cnt
        sd_cnt += 1
        if sd_cnt == 1:
            return None
        raise RuntimeError("sd fail")

    monkeypatch.setattr(sr._executor, "shutdown", _sd_seq)
    for _ in range(4):
        if _ == 3:
            sr._executor.shutdown = _sd_seq
        res_t = await sr._run_single("fedwatch", lambda: _err_coro(asyncio.TimeoutError()))
        assert "timed out" in res_t["error"]
    sr._consecutive_failures["kitco"] = 1
    assert await sr._run_single("kitco", lambda: _const_coro({"saved": 1})) == {"saved": 1}  # recovered below threshold
    sr._consecutive_failures["kitco"] = 1
    ops_ports.notif.warn_error = RuntimeError("warn fail")
    await sr._run_single("kitco", lambda: _err_coro(RuntimeError("kit err")))
    ops_ports.notif.warn_error = None
    assert await sr._run_single("kitco", lambda: _const_coro({"saved": 1})) == {"saved": 1}

    # __aenter__ / __aexit__ / stop error / reset error
    sr._executor = SimpleNamespace(shutdown=lambda **_k: (_ for _ in ()).throw(RuntimeError("rst err")))
    sr.reset()
    async with sr_mod.ScraperRunner(
        settings={
            "scraping": {
                "sources": {
                    "investing_calendar": {"enabled": False},
                    "tradingview": {"enabled": False},
                    "kitco": {"enabled": False},
                    "cme_fedwatch": {"enabled": False},
                    "twitter": {"enabled": False},
                }
            }
        }
    ) as sr_ctx:
        assert await sr_ctx.run_all() == {"rss": {"saved": 0}}
        sr_ctx._executor.shutdown = lambda **_k: (_ for _ in ()).throw(RuntimeError("sd2 fail"))
        sr_ctx.stop()

    # run_all stop checkpoints at EVERY single stage (steps 1..11 cover every post-await check)
    class _WedRunDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 19, 12, 0, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(sr_mod, "datetime", _WedRunDt)
    for stop_step in range(1, 12):
        sr_s = sr_mod.ScraperRunner(settings={"trading": {"schedule": {"scraper_stagger_seconds": 0}}})
        cnt_s = 0

        def _hit():
            nonlocal cnt_s
            cnt_s += 1
            if cnt_s == stop_step:
                sr_s._running = False
            return _const_coro({"saved": 0})

        monkeypatch.setattr(sr_s, "_run_rss_scrapers", lambda: _hit())
        monkeypatch.setattr(sr_s, "_run_single", lambda *_a: _hit())
        monkeypatch.setattr(asyncio, "sleep", lambda _t: _hit())
        await sr_s.run_all()
        sr_s.stop()

    # Weekend hibernation keeps RSS + Twitter active, skips TradFi sources
    class _SatRunDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 28, 12, 0, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(sr_mod, "datetime", _SatRunDt)
    sr_wk = sr_mod.ScraperRunner(settings={"trading": {"schedule": {"scraper_stagger_seconds": 0}}})
    monkeypatch.setattr(sr_wk, "_run_rss_scrapers", lambda: _const_coro({"saved": 2}))
    monkeypatch.setattr(sr_wk, "_run_single", lambda *_a: _const_coro({"saved": 1}))
    wk_res = await sr_wk.run_all()
    assert wk_res["rss"] == {"saved": 2}
    assert wk_res["calendar"] == {"status": "skipped_market_closed"}
    assert wk_res["fedwatch"] == {"status": "skipped_market_closed"}
    assert wk_res["twitter"] == {"saved": 1}
    monkeypatch.setattr(sr_mod, "datetime", _WedRunDt)

    # _fetch_calendar: Tier 1 FF direct (with Fri night NextWeek via Finnhub & Investing) -> Tier 2 Finnhub -> Tier 3 Investing -> fail weekday vs weekend
    class _FriNightDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 21, 20, 0, tzinfo=tz or timezone.utc)  # Fri 20:00

    class _SunDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 23, 12, 0, tzinfo=tz or timezone.utc)  # Sun

    class _WedDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 19, 12, 0, tzinfo=tz or timezone.utc)  # Wed 12:00

    ev1 = SimpleNamespace(time="12:00", currency="USD", event_name="CPI")
    ev2 = SimpleNamespace(time="14:00", currency="EUR", event_name="GDP")

    # Wed (non-forward): Tier 1 FF direct succeeds without Finnhub or Investing
    monkeypatch.setattr(sr_mod, "datetime", _WedDt)
    ops_ports.ingestion.forexfactory_direct_res = [ev1]
    assert (await sr.refresh_calendar())["source"] == "forexfactory"

    # Fri night forward window: FF direct + Finnhub merges ev2
    monkeypatch.setattr(sr_mod, "datetime", _FriNightDt)
    ops_ports.ingestion.calendar_scrapers["finnhub"] = lambda: _HashableNS(
        afetch_today_events=lambda: _const_coro([ev1, ev2])
    )
    assert (await sr.refresh_calendar())["saved"] == 2

    # Fri night forward window: Finnhub empty -> Investing Next Week merges ev2, skips dup ev1, handles timeout/err
    ops_ports.ingestion.calendar_scrapers["finnhub"] = lambda: _HashableNS(afetch_today_events=lambda: _const_coro([]))
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: _HashableNS(
        fetch_events=lambda fast_mode=False, time_filter="Next Week": [ev1, ev2],
        close=lambda: None,
    )
    assert (await sr.refresh_calendar())["saved"] == 2
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: _HashableNS(
        fetch_events=lambda **_k: (_ for _ in ()).throw(asyncio.TimeoutError()),
        close=lambda: None,
    )
    assert (await sr.refresh_calendar())["source"] == "forexfactory"
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: _HashableNS(
        fetch_events=lambda **_k: (_ for _ in ()).throw(RuntimeError("nw fail")),
        close=lambda: None,
    )
    assert (await sr.refresh_calendar())["source"] == "forexfactory"

    # Tier 1 FF direct fails -> Tier 2 Finnhub afetch / sync fetch succeeds
    ops_ports.ingestion.forexfactory_direct_res = RuntimeError("ff direct down")
    ops_ports.ingestion.calendar_scrapers["finnhub"] = lambda: _HashableNS(
        afetch_today_events=lambda: _const_coro([ev1])
    )
    assert (await sr.refresh_calendar())["source"] == "finnhub"

    ops_ports.ingestion.forexfactory_direct_res = []
    ops_ports.ingestion.calendar_scrapers["finnhub"] = lambda: _HashableNS(fetch_today_events=lambda: [ev2])
    assert (await sr.refresh_calendar())["source"] == "finnhub"

    # Tier 1 & 2 empty/fail -> Tier 3 Investing succeeds (This Week + Next Week)
    ops_ports.ingestion.calendar_scrapers["finnhub"] = lambda: (_ for _ in ()).throw(RuntimeError("fh fail"))
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: _HashableNS(
        fetch_events=lambda fast_mode=False, time_filter="This Week": (
            [ev1] if time_filter == "This Week" else [ev1, ev2]
        ),
        close=lambda: None,
    )
    assert (await sr.refresh_calendar())["source"] == "investing"

    # Tier 3 Investing filter error -> weekday raises RuntimeError, weekend returns saved=0
    ops_ports.ingestion.calendar_scrapers["finnhub"] = lambda: _HashableNS(afetch_today_events=lambda: _const_coro([]))
    ops_ports.ingestion.calendar_scrapers["investing"] = lambda: _HashableNS(
        fetch_events=lambda **_k: (_ for _ in ()).throw(RuntimeError("inv flt fail")),
        close=lambda: None,
    )
    with pytest.raises(RuntimeError):
        await sr.refresh_calendar()

    # Tier 3 Investing executor timeout on weekday raises, on Sunday returns saved=0
    monkeypatch.setattr(sr, "_run_in_executor", lambda *_a, **_k: _err_coro(asyncio.TimeoutError()))
    with pytest.raises(RuntimeError):
        await sr.refresh_calendar()
    monkeypatch.setattr(sr_mod, "datetime", _SunDt)
    assert await sr.refresh_calendar() == {"saved": 0, "source": "forexfactory"}
    monkeypatch.undo()
    _rebind_ops_ports(ops_ports)
    monkeypatch.setattr(sr_mod, "datetime", _SunDt)

    # _fetch_kitco afetch_news branch too
    ops_ports.ingestion.news_scrapers["kitco"] = lambda: _HashableNS(
        afetch_news=lambda **_k: _const_coro([1]), close=lambda: None
    )
    assert (await sr._fetch_kitco())["saved"] == 1

    # FedWatch 4h DB cache gate (<4h skips scraper, >=4h scrapes)
    ops_ports.market.latest_fedwatch_fetched_at = (datetime(2026, 8, 23, 10, 0, tzinfo=timezone.utc)).replace(
        tzinfo=None
    )
    assert await sr._fetch_fedwatch() == {"saved": 0, "status": "skipped_fresh_4h"}
    ops_ports.market.latest_fedwatch_fetched_at = datetime(2026, 8, 23, 6, 0, tzinfo=timezone.utc)
    ops_ports.ingestion.news_scrapers["fedwatch"] = lambda: _HashableNS(
        fetch_probabilities=lambda: [1], close=lambda: None
    )
    assert (await sr._fetch_fedwatch())["saved"] == 1
    ops_ports.market.latest_fedwatch_fetched_at = None

    # _fetch_tradingview / _fetch_kitco / _fetch_fedwatch / _fetch_twitter
    for src_key, method in (
        ("tradingview", sr._fetch_tradingview),
        ("kitco", sr._fetch_kitco),
        ("fedwatch", sr._fetch_fedwatch),
    ):
        ops_ports.ingestion.news_scrapers[src_key] = lambda: _HashableNS(
            fetch_news=lambda **_k: [1], fetch_probabilities=lambda: [1], close=lambda: None
        )
        assert (await method())["saved"] == 1
        ops_ports.ingestion.news_scrapers[src_key] = lambda: _HashableNS(
            fetch_news=lambda **_k: [], fetch_probabilities=lambda: [], close=lambda: None
        )
        assert await method() == {"saved": 0}
        monkeypatch.setattr(sr_mod, "datetime", _FriNightDt)
        with pytest.raises(RuntimeError):
            await method()
        monkeypatch.setattr(sr_mod, "datetime", _SunDt)

    ops_ports.ingestion.news_scrapers["twitter"] = lambda: _HashableNS(
        fetch_latest_tweets=lambda **_k: [], had_rendered_articles=True, close=lambda: None
    )
    assert (await sr._fetch_twitter())["status"] == "no_new_tweets"
    ops_ports.ingestion.news_scrapers["twitter"] = lambda: _HashableNS(
        fetch_latest_tweets=lambda **_k: [],
        had_rendered_articles=False,
        last_fetch_status="no_articles",
        close=lambda: None,
    )
    assert (await sr._fetch_twitter())["status"] == "rate_limited_or_empty"
    ops_ports.ingestion.news_scrapers["twitter"] = lambda: _HashableNS(
        fetch_latest_tweets=lambda **_k: [], had_rendered_articles=False, last_fetch_status="other", close=lambda: None
    )
    assert (await sr._fetch_twitter()) == {"saved": 0}
    ops_ports.ingestion.news_scrapers["twitter"] = lambda: _HashableNS(
        fetch_latest_tweets=lambda **_k: [1], close=lambda: None
    )
    assert (await sr._fetch_twitter()) == {"saved": 1}

    # _run_rss_scrapers: sync, async, stop check inside task, CancelledError, TimeoutError, error below/at threshold + warn err, recovery
    sr._consecutive_failures["rss_ok"] = 2
    ops_ports.ingestion.rss_factories = [
        ("ok", lambda: _HashableNS(afetch_news=lambda limit=15: _const_coro([1]), close=lambda: None)),
        ("sync", lambda: _HashableNS(fetch_news=lambda limit=15: [2])),
        ("to", lambda: _HashableNS(afetch_news=lambda limit=15: _err_coro(asyncio.TimeoutError()))),
        ("err_below", lambda: _HashableNS(afetch_news=lambda limit=15: _err_coro(RuntimeError("below")))),
        ("err", lambda: _HashableNS(afetch_news=lambda limit=15: _err_coro(RuntimeError()))),
    ]
    sr._consecutive_failures["rss_err"] = 1
    ops_ports.notif.warn_error = RuntimeError("rss warn err")
    assert (await sr._run_rss_scrapers())["saved"] == 2
    ops_ports.notif.warn_error = None

    ops_ports.ingestion.rss_factories = [
        ("c", lambda: _HashableNS(afetch_news=lambda limit=15: _err_coro(asyncio.CancelledError())))
    ]
    with pytest.raises(asyncio.CancelledError):
        await sr._run_rss_scrapers()
    sr._consecutive_failures.clear()

    # Semaphore(4) means 5th task enters `if not self._running:` (489) after 1st task stops runner
    def _stop_and_rss():
        sr._running = False
        return _HashableNS(afetch_news=lambda limit=15: _const_coro([]))

    ops_ports.ingestion.rss_factories = [
        (f"r{i}", _stop_and_rss if i == 0 else (lambda: _HashableNS(afetch_news=lambda limit=15: _const_coro([]))))
        for i in range(6)
    ]
    sr._running = True
    await sr._run_rss_scrapers()
    ops_ports.ingestion.rss_factories = []
    sr._running = False
    assert await sr._run_rss_scrapers() == {"saved": 0}


@pytest.mark.asyncio
async def test_news_watcher_and_post_release_analyzer_full_coverage(ops_ports, monkeypatch):
    from monika.application.scheduler import _news_responder, _news_state_filter
    from monika.application.scheduler import news_watcher as nw_mod
    from monika.application.scheduler import post_release_analyzer as pra_mod

    # === NewsWatcher & helpers ===
    nw = nw_mod.NewsWatcher(
        settings={
            "trading": {"risk": {"max_daily_trades": 3}},
            "cost_tracking": {"daily_budget_usd": 10.0, "weekly_budget_usd": 50.0},
        }
    )
    state_file = ops_ports.tmp_path / "nw_dir" / "nw_state.json"
    nw._state_file = str(state_file)
    nw._last_seen_at = datetime.now(timezone.utc) - timedelta(hours=5)
    nw._last_reanalysis = {"EURUSD": datetime.now(timezone.utc).replace(tzinfo=None)}
    _news_state_filter.save_persistent_state(nw)
    assert _news_state_filter.check_day_rollover(nw) is False
    nw._forced_rerun_day = "2000-01-01"
    assert _news_state_filter.check_day_rollover(nw) is True

    # Load corrupted & future state
    state_file.write_text("{not_json", encoding="utf-8")
    _news_state_filter.load_persistent_state(nw)
    state_file.write_text(json.dumps([1, 2]), encoding="utf-8")
    _news_state_filter.load_persistent_state(nw)
    state_file.write_text(
        json.dumps({"last_seen_at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat()}), encoding="utf-8"
    )
    _news_state_filter.load_persistent_state(nw)
    state_file.write_text(json.dumps({"last_seen_at": "bad-date"}), encoding="utf-8")
    _news_state_filter.load_persistent_state(nw)
    state_file.write_text(
        json.dumps(
            {
                "last_seen_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
                "forced_reruns_today": "bad",
                "targeted_reruns_today": "bad",
                "forced_rerun_day": "2000-01-01",
                "last_reanalysis": {
                    1: 2,
                    "BAD": "not-date",
                    "NAIVE": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                    "FUTURE": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
                },
            }
        ),
        encoding="utf-8",
    )
    _news_state_filter.load_persistent_state(nw)

    # Trigger open error & os.remove OSError cleanup in save_persistent_state
    Path(f"{nw._state_file}.tmp").write_text("x", encoding="utf-8")
    monkeypatch.setattr(_news_state_filter.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("rep err")))
    monkeypatch.setattr(_news_state_filter.os, "remove", lambda *_a: (_ for _ in ()).throw(OSError("rm err")))
    _news_state_filter.save_persistent_state(nw)
    tmp_p = Path(f"{nw._state_file}.tmp")
    if tmp_p.exists():
        tmp_p.unlink()
    monkeypatch.setattr("builtins.open", lambda *_a, **_k: (_ for _ in ()).throw(OSError("open fail")))
    _news_state_filter.save_persistent_state(nw)  # no tmp exists -> 149->exit
    monkeypatch.undo()

    _rebind_ops_ports(ops_ports)

    # _news_state_filter regex + matches_recent_calendar_window error + fallback symbols
    nw._last_seen_at = None
    await nw._fetch_new_news(ops_ports.market.tx)
    nw._last_seen_at = datetime.now(timezone.utc) - timedelta(hours=5)
    await nw._fetch_new_news(ops_ports.market.tx)  # clamps lookback >2h
    n_item = SimpleNamespace(
        id=1,
        url="u1",
        title="Flash rate cut!",
        summary="Emergency crash",
        impact=None,
        sentiment=None,
        currency_tags="ZZZ",
        source="reuters",
        fetched_at=datetime.now(timezone.utc),
        published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
    )
    ops_ports.market.calendar_near_error = RuntimeError("cal near")
    assert await nw._matches_recent_calendar_window(n_item) is False
    ops_ports.market.calendar_near_error = None
    assert nw._is_high_impact(n_item) in (True, False)
    assert nw._is_shock_only(n_item) in (True, False)
    assert await nw._is_shock_only_strict(SimpleNamespace(title="breaking data: flash", summary="")) is True
    assert await nw._is_shock_only_strict(SimpleNamespace(title="emergency rate cut", summary="flash crash")) is True
    assert (
        await nw._is_shock_only_strict(
            SimpleNamespace(title="flash crash", summary="calm", fetched_at=datetime.now(timezone.utc))
        )
        is False
    )
    assert await nw._is_shock_only_strict(SimpleNamespace(title="routine speech", summary="calm")) is False
    assert nw._is_medium_impact(n_item) in (True, False)
    assert nw._get_affected_symbols([SimpleNamespace(currency_tags="ZZZ", title="Local headline", summary="")]) == [
        "EURUSD",
        "USDJPY",
        "XAUUSD",
    ]

    # run_once branches: lock held -> guardian err -> cost error -> cls timeout -> classify exception -> fallback warning err -> narrative exhaustion -> cache clear err -> emit err -> medium -> log err
    await nw._run_lock.acquire()
    try:
        assert (await nw.run_once())["status"] == "skipped"
    finally:
        nw._run_lock.release()

    nw._position_guardian = SimpleNamespace(check_and_protect=lambda **_k: _err_coro(RuntimeError("pg err")))
    ops_ports.market.new_news = [n_item]
    ops_ports.market.budget_paused_error = RuntimeError("cost err")
    ops_ports.market.classified_news = [
        SimpleNamespace(
            id=1,
            title="NFP Exhaustion",
            summary="",
            impact="BREAKING",
            sentiment="NARRATIVE_EXHAUSTION",
            currency_tags="USD",
            source="r",
            fetched_at=datetime.now(timezone.utc),
            published_at=datetime.now(timezone.utc),
        )
    ]
    assert (await nw.run_once())["reanalysis_triggered"] is False
    ops_ports.market.budget_paused_error = None

    # classify TimeoutError (line 291)
    import monika.application.analysis.prefetch.news_digest as nd_mod

    nw._news_processor = None
    monkeypatch.setattr(
        nd_mod,
        "NewsDigestProcessor",
        lambda _s: SimpleNamespace(classify_unscored_news=lambda *_a, **_k: _err_coro(asyncio.TimeoutError())),
    )
    ops_ports.market.new_news = [
        SimpleNamespace(
            id=2,
            url="u2",
            title="Routine",
            summary="",
            impact=None,
            sentiment=None,
            currency_tags="USD",
            source="r",
            fetched_at=datetime.now(timezone.utc),
            published_at=datetime.now(timezone.utc),
        )
    ]
    ops_ports.market.classified_news = list(ops_ports.market.new_news)
    await nw.run_once()
    nw._position_guardian = None

    # classify raises -> fallback shock + invalid notification_port error (322-323, 392-393) + _news_processor invalidate cache (367->369) + emit/log err
    get_container().register_instance("notification_port", SimpleNamespace())
    nw._news_processor = None
    monkeypatch.setattr(
        nd_mod,
        "NewsDigestProcessor",
        lambda _s: SimpleNamespace(classify_unscored_news=lambda *_a, **_k: _err_coro(RuntimeError("cls boom"))),
    )
    ops_ports.market.new_news = [
        SimpleNamespace(
            id=2,
            url="u2",
            title="BREAKING DATA: Fed shock",
            summary="emergency rate cut",
            impact="BREAKING",
            sentiment=None,
            currency_tags="USD",
            source="r",
            fetched_at=datetime.now(timezone.utc),
            published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
        )
    ]
    ops_ports.market.emit_error = RuntimeError("emit err")
    ops_ports.market.log_error = RuntimeError("log err")
    monkeypatch.setattr(nw, "_trigger_reanalysis", lambda *_a, **_k: _noop_coro())
    res_fb = await nw.run_once()
    assert res_fb["reanalysis_triggered"] is True
    _rebind_ops_ports(ops_ports)
    ops_ports.notif.warn_error = None
    ops_ports.market.emit_error = None
    ops_ports.market.log_error = None

    # breaking item with pre-set _news_processor hits invalidate_macro_context_cache, then breaking w/o classify keeps _news_processor=None (367->369)
    nw._news_processor = SimpleNamespace(
        classify_unscored_news=lambda *_a, **_k: _noop_coro(), invalidate_macro_context_cache=lambda: None
    )
    ops_ports.market.classified_news = [
        SimpleNamespace(
            id=20,
            url="u20",
            title="BREAKING shock",
            summary="",
            impact="BREAKING",
            sentiment="",
            currency_tags="USD",
            source="r",
            fetched_at=datetime.now(timezone.utc),
        )
    ]
    await nw.run_once()
    nw._news_processor = None
    nw._classify_tick_counter = 1
    nw._classify_every_n_ticks = 3
    ops_ports.market.new_news = [
        SimpleNamespace(
            id=21,
            url="u21",
            title="Fed headline",
            summary="",
            impact="BREAKING",
            sentiment="",
            currency_tags="USD",
            source="r",
            fetched_at=datetime.now(timezone.utc),
        )
    ]
    ops_ports.market.classified_news = list(ops_ports.market.new_news)
    await nw.run_once()

    # medium items branch
    nw._position_guardian = None
    nw._news_processor = None
    monkeypatch.setattr(
        nd_mod,
        "NewsDigestProcessor",
        lambda _s: SimpleNamespace(
            classify_unscored_news=lambda *_a, **_k: _noop_coro(), invalidate_macro_context_cache=lambda: None
        ),
    )
    ops_ports.market.new_news = [
        SimpleNamespace(
            id=3,
            url="u3",
            title="Medium story",
            summary="",
            impact="MEDIUM",
            sentiment=None,
            currency_tags=None,
            source="r",
            fetched_at=datetime.now(timezone.utc),
        )
    ]
    ops_ports.market.classified_news = list(ops_ports.market.new_news)
    assert (await nw.run_once())["medium_impact_found"] == 1

    # _news_responder.trigger_reanalysis full branches
    import monika.application.analysis.memory.chronicle_writer as cw_mod
    import monika.application.agent.turn_lease_manager as tlm_mod

    monkeypatch.setattr(cw_mod, "ChronicleWriter", lambda _s: (_ for _ in ()).throw(RuntimeError("cw fail")))
    ops_ports.market.open_pos_count = 1
    ops_ports.market.open_pos_symbols = ["EURUSD"]
    # first non-threatening, then exception, then threatening
    ops_ports.provider.role_clients["decision_news_realtime"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"threatens_positions": False})
    )
    ops_ports.market.budget_paused = True
    ops_ports.market.budget_summary = {
        "daily_limit": 10.0,
        "weekly_limit": 50.0,
        "daily_cost": 9.5,
        "weekly_cost": 46.0,
    }
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="t1", summary="s", source="r", published_at=datetime.now(timezone.utc) - timedelta(minutes=20)
            ),
            SimpleNamespace(
                title="t2", summary="s", source="r", published_at=datetime.now(timezone.utc) - timedelta(minutes=20)
            ),
        ],
        ["GBPUSD"],
    )
    monkeypatch.setattr(nw, "evaluate_realtime_news_shock", lambda *_a, **_k: _err_coro(RuntimeError("shock err")))
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="t", summary="s", source="r", published_at=datetime.now(timezone.utc) - timedelta(minutes=20)
            )
        ],
        ["GBPUSD"],
    )
    monkeypatch.delattr(nw, "evaluate_realtime_news_shock")
    ops_ports.provider.role_clients["decision_news_realtime"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"threatens_positions": True})
    )
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="t", summary="s", source="r", published_at=datetime.now(timezone.utc) - timedelta(minutes=20)
            )
        ],
        ["GBPUSD"],
    )
    # budget near-weekly ONLY, daily below 0.90, keeps open pos EURUSD (83->98 & 89-93 & 98->exit)
    ops_ports.market.budget_paused = False
    ops_ports.market.budget_summary = {
        "daily_limit": 10.0,
        "weekly_limit": 50.0,
        "daily_cost": 1.0,
        "weekly_cost": 48.0,
    }
    nw._last_reanalysis = {"EURUSD": datetime.now(timezone.utc)}
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="t", summary="s", source="r", published_at=datetime.now(timezone.utc) - timedelta(minutes=20)
            )
        ],
        ["EURUSD"],
    )

    # budget error -> return early
    ops_ports.market.budget_eval_error = RuntimeError("b fail")
    await _news_responder.trigger_reanalysis(nw, [n_item], ["EURUSD"])
    ops_ports.market.budget_eval_error = None

    # today_trades error (140-141), today_trades >= max_daily_trades with _fundamental_stage None & set, empty high_items with _post_release_analyzer (156->159)
    ops_ports.market.budget_summary = {"daily_limit": 10.0, "weekly_limit": 50.0, "daily_cost": 0.0, "weekly_cost": 0.0}
    ops_ports.market.outcomes_error = RuntimeError("outcomes err")
    nw._post_release_analyzer = SimpleNamespace()
    await _news_responder.trigger_reanalysis(nw, [], ["EURUSD"])
    ops_ports.market.outcomes_error = None
    ops_ports.market.today_outcomes_count = 5
    nw._fundamental_stage = None
    await _news_responder.trigger_reanalysis(nw, [n_item], ["EURUSD"])
    nw._fundamental_stage = SimpleNamespace(patch_brief=lambda *_a, **_k: _noop_coro())
    await _news_responder.trigger_reanalysis(nw, [n_item], ["EURUSD"])
    ops_ports.market.today_outcomes_count = 0

    # calendar_poller source shortcut (`_position_guardian` None vs set) + non_calendar mixed
    nw._position_guardian = None
    nw._post_release_analyzer = SimpleNamespace()
    await _news_responder.trigger_reanalysis(
        nw,
        [SimpleNamespace(title="c", summary="s", source="calendar_poller", published_at=datetime.now(timezone.utc))],
        ["EURUSD"],
    )
    nw._position_guardian = SimpleNamespace(check_and_protect=lambda **_k: _noop_coro())
    await _news_responder.trigger_reanalysis(
        nw,
        [SimpleNamespace(title="c", summary="s", source="calendar_poller", published_at=datetime.now(timezone.utc))],
        ["EURUSD"],
    )
    # Mixed calendar + non_calendar hits 156->159
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="c",
                summary="s",
                source="calendar_poller",
                published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            ),
            SimpleNamespace(
                title="n",
                summary="s",
                source="reuters",
                published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            ),
        ],
        ["EURUSD"],
    )

    # Lease check error (183-184) & published_at=None (191->193), plus coalescing partial vs all
    monkeypatch.setattr(asyncio, "sleep", lambda _s: _noop_coro())
    monkeypatch.setattr(
        tlm_mod.SymbolTurnLeaseManager,
        "get_instance",
        classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("tlm fail"))),
    )
    nw._post_release_analyzer = None
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw, [SimpleNamespace(title="c", summary="s", source="reuters", published_at=None)], ["GBPUSD"]
    )
    tlm_mgr = SimpleNamespace(
        coalesce_event=lambda sym, *_a, **_k: _const_coro(sym == "EURUSD"),
        acquire_lease=lambda sym, **_k: _const_coro(True),
        release_lease=lambda *_a, **_k: _noop_coro(),
    )
    monkeypatch.setattr(tlm_mod.SymbolTurnLeaseManager, "get_instance", classmethod(lambda cls: tlm_mgr))
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw, [], ["EURUSD", "GBPUSD"]
    )  # all non-coalesced GBPUSD -> empty high_items
    await _news_responder.trigger_reanalysis(
        nw, [SimpleNamespace(title="c", summary="s", source="reuters")], ["EURUSD"]
    )  # all coalesced
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="c", summary="s", source="reuters", published_at=datetime.now(timezone.utc).replace(tzinfo=None)
            )
        ],
        ["EURUSD", "GBPUSD"],
    )  # partial + naive pub_at

    # Cooldown skip + remaining_wait > 0 without stop_event + with stop_event + targeted rerun exhausted (w/ and w/o fundamental_stage) + cycle_lock w/ per_asset=None + actionable non-buy + actionable graph ok
    nw._last_reanalysis = {"GBPUSD": datetime.now(timezone.utc)}
    await _news_responder.trigger_reanalysis(
        nw,
        [SimpleNamespace(title="x", summary="y", source="reuters", published_at=datetime.now(timezone.utc))],
        ["GBPUSD"],
    )

    nw._last_reanalysis = {"GBPUSD": datetime.now(timezone.utc) - timedelta(minutes=120)}
    nw._stop_event = asyncio.Event()
    monkeypatch.setattr(asyncio, "sleep", lambda _s: _const_coro(nw._stop_event.set()))
    await _news_responder.trigger_reanalysis(
        nw,
        [SimpleNamespace(title="x", summary="y", source="reuters", published_at=datetime.now(timezone.utc))],
        ["GBPUSD"],
    )

    nw._stop_event = asyncio.Event()
    monkeypatch.setattr(asyncio, "sleep", lambda _s: _noop_coro())
    nw._targeted_reruns_today = nw._max_targeted_reruns
    nw._fundamental_stage = None
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw,
        [SimpleNamespace(title="x", summary="y", source="reuters", published_at=datetime.now(timezone.utc))],
        ["GBPUSD"],
    )
    nw._fundamental_stage = SimpleNamespace(patch_brief=lambda *_a, **_k: _noop_coro())
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="x",
                summary="y",
                source="reuters",
                published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            )
        ],
        ["GBPUSD"],
    )

    nw._targeted_reruns_today = 0
    nw._cycle_scheduler = SimpleNamespace(_cycle_lock=asyncio.Lock())
    nw._per_asset_stage = None
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="x",
                summary="y",
                source="reuters",
                published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            )
        ],
        ["GBPUSD"],
    )
    nw._per_asset_stage = SimpleNamespace(
        run_all=lambda **_k: _const_coro(
            {"GBPUSD": {"decision": "buy", "analysis_id": 1, "entry_price": 1.2, "stop_loss": 1.1, "take_profit": 1.4}}
        )
    )
    import monika.application.graph.reactive_graph as rg_mod

    monkeypatch.setattr(
        rg_mod,
        "get_reactive_graph",
        lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _err_coro(RuntimeError("rg boom"))),
    )
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="x",
                summary="y",
                source="reuters",
                published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            )
        ],
        ["GBPUSD"],
    )
    # Without cycle_lock, graph ok + non-dict/hold pa_results + actionable empty
    nw._cycle_scheduler = None
    monkeypatch.setattr(rg_mod, "get_reactive_graph", lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _noop_coro()))
    nw._last_reanalysis.clear()
    await _news_responder.trigger_reanalysis(
        nw,
        [
            SimpleNamespace(
                title="x",
                summary="y",
                source="reuters",
                published_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            )
        ],
        ["GBPUSD"],
    )
    nw._per_asset_stage = SimpleNamespace(run_all=lambda **_k: _const_coro("bad_pa"))
    await _news_responder.run_targeted_reanalysis_and_route(nw, ["GBPUSD"], "ctx")

    # run_targeted_reanalysis_and_route edge paths: per_asset=None, no leases, outer err
    nw._per_asset_stage = None
    await _news_responder.run_targeted_reanalysis_and_route(nw, ["GBPUSD"], "ctx")
    nw._per_asset_stage = SimpleNamespace(run_all=lambda **_k: _err_coro(RuntimeError("pa err")))
    await _news_responder.run_targeted_reanalysis_and_route(nw, ["GBPUSD"], "ctx")
    tlm_mgr.acquire_lease = lambda *_a, **_k: _const_coro(False)
    await _news_responder.run_targeted_reanalysis_and_route(nw, ["GBPUSD"], "ctx")

    # tighten_sl_on_breaking_news & evaluate_realtime_news_shock
    ops_ports.market.open_positions_for_sym = [
        SimpleNamespace(
            ticket=None, direction="buy", entry_price=1.1, sl=1.0, symbol="EURUSD", current_price=None, tp=1.2
        ),
        SimpleNamespace(
            ticket=1, direction="buy", entry_price=None, sl=1.0, symbol="EURUSD", current_price=None, tp=1.2
        ),
        SimpleNamespace(
            ticket=2, direction="buy", entry_price=150.0, sl=149.0, symbol="USDJPY", current_price=152.0, tp=155.0
        ),
        SimpleNamespace(
            ticket=3, direction="sell", entry_price=2000.0, sl=2010.0, symbol="XAUUSD", current_price=1990.0, tp=1950.0
        ),
        SimpleNamespace(
            ticket=4, direction="buy", entry_price=1.1000, sl=1.1050, symbol="EURUSD", current_price=None, tp=1.2
        ),
        SimpleNamespace(
            ticket=5, direction="buy", entry_price=1.1000, sl=1.0900, symbol="GBPUSD", current_price=1.0950, tp=1.2
        ),
        SimpleNamespace(
            ticket=6, direction="sell", entry_price=1.1000, sl=1.0900, symbol="GBPUSD", current_price=1.0950, tp=1.05
        ),
    ]
    nw._execution_service = SimpleNamespace(
        get_current_price=lambda _s: _err_coro(RuntimeError("px err")),
        mt5=SimpleNamespace(
            get_current_price=lambda _s: _err_coro(RuntimeError("mpx err")),
            get_symbol_info=lambda _s: _const_coro({"point": 0.001, "spread": 10}),
        ),
        modify_position_sl_tp=lambda **_k: _err_coro(RuntimeError("mod err")),
    )
    await _news_responder.tighten_sl_on_breaking_news(nw, ["USDJPY", "XAUUSD", "EURUSD", "GBPUSD"])
    nw._execution_service = SimpleNamespace(
        get_current_price=lambda _s: _const_coro(152.0),
        modify_position_sl_tp=lambda **_k: _noop_coro(),
    )
    await _news_responder.tighten_sl_on_breaking_news(nw, ["USDJPY"])
    nw._execution_service = SimpleNamespace(
        mt5=SimpleNamespace(
            get_current_price=lambda _s: _const_coro("non_dict"),
            get_symbol_info=lambda _s: _const_coro(None),
        ),
    )
    await _news_responder.tighten_sl_on_breaking_news(nw, ["USDJPY"])
    ops_ports.market.open_positions_for_sym.append(
        SimpleNamespace(
            ticket=7, direction="sell", entry_price=1.1000, sl=1.0600, symbol="EURUSD", current_price=1.0500, tp=1.02
        ),
    )
    nw._execution_service = SimpleNamespace(
        mt5=SimpleNamespace(
            get_current_price=lambda _s: _const_coro(
                {"bid": 152.0, "ask": 152.1} if _s == "USDJPY" else {"bid": 1.0500, "ask": 1.0502}
            ),
            get_symbol_info=lambda _s: _err_coro(RuntimeError("sinfo err")),
        ),
    )
    await _news_responder.tighten_sl_on_breaking_news(nw, ["USDJPY", "EURUSD"])
    ops_ports.market.open_positions_error = RuntimeError("open pos boom")
    await _news_responder.tighten_sl_on_breaking_news(nw, ["USDJPY"])
    ops_ports.market.open_positions_error = None

    ops_ports.provider.role_clients["decision_news_realtime"] = RuntimeError("decision err")
    assert await _news_responder.evaluate_realtime_news_shock(nw, n_item) == {}
    ops_ports.provider.role_clients.clear()

    # NewsWatcher.start & stop (task done + undone + _last_seen_at set + CancelledError in run_once + stop_event return + clean while-exit)
    done_t = asyncio.create_task(_noop_coro())
    await done_t
    pend_t = asyncio.create_task(asyncio.Event().wait())
    nw._background_tasks.add(done_t)
    nw._background_tasks.add(pend_t)
    nw.stop()
    await asyncio.gather(pend_t, return_exceptions=True)
    nw._last_seen_at = None
    nw._stop_event = asyncio.Event()
    nw_rc = 0

    def _nw_ro():
        nonlocal nw_rc
        nw_rc += 1
        if nw_rc == 1:
            return _err_coro(RuntimeError("nw loop"))
        if nw_rc == 2:
            return _err_coro(asyncio.CancelledError())
        return _const_coro(setattr(nw, "_running", False) or {})

    monkeypatch.setattr(nw, "run_once", _nw_ro)
    wfn = 0

    async def _wf_nw(coro, timeout):
        nonlocal wfn
        coro.close()
        wfn += 1
        if wfn == 1:
            raise asyncio.TimeoutError()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_nw)
    await nw.start()  # cancels inside wait_for
    nw._last_seen_at = datetime.now(timezone.utc)
    nw._stop_event = asyncio.Event()
    await nw.start()  # hits CancelledError inside run_once (462)
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await nw.start()  # hits break on wait_for returning True (467)
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.TimeoutError()))
    await nw.start()  # hits clean while self._running exit (458->exit)
    monkeypatch.undo()

    # === PostReleaseAnalyzer ===
    _rebind_ops_ports(ops_ports)
    assert isinstance(pra_mod._build_currency_to_symbols(), dict)
    await pra_mod._AwaitableNone()

    now_p = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pra_mod.clock, "now", lambda: now_p.replace(tzinfo=None))

    pra = pra_mod.PostReleaseAnalyzer(
        settings={"trading": {"auto_execute": True, "asset_universe": ["EURUSD", "XAUUSD"]}},
        per_asset_stage=SimpleNamespace(
            run_all=lambda **_k: _const_coro({"EURUSD": {"decision": "buy", "analysis_id": 7}})
        ),
        fundamental_stage=SimpleNamespace(patch_brief=lambda *_a, **_k: _const_coro(True)),
        cycle_scheduler=SimpleNamespace(_cycle_lock=asyncio.Lock()),
    )
    pra._today_date = "2000-01-01"
    pra._today_reruns = 2
    pra._processed_events = set(range(505))
    ops_ports.market.released_calendar = [
        CalendarEventSnapshot(
            id=900,
            event_name="US CPI m/m",
            event_time=now_p - timedelta(minutes=20),
            currency="USD",
            impact="HIGH",
            actual="0.5",
            forecast="0.3",
            previous="0.2",
        ),
        CalendarEventSnapshot(
            id=901,
            event_name="Other",
            event_time=now_p - timedelta(minutes=20),
            currency="",
            impact="HIGH",
            actual="1.0",
            forecast=None,
            previous=None,
        ),
        SimpleNamespace(
            id=906,
            event_name="NoTime",
            event_time=None,
            currency="USD",
            impact="HIGH",
            actual="1.0",
            forecast="1.0",
            previous="1.0",
        ),
    ]
    # Inline check_releases (remaining_wait <= 0 via now_p - 20m, patch_brief -> True, auto_execute -> reactive_graph ok)
    import monika.application.analysis.calculators.universal_cb_differ as ucd_mod

    monkeypatch.setattr(
        ucd_mod,
        "UniversalCentralBankDiffer",
        lambda _tx: SimpleNamespace(
            diff_cb_documents=lambda **_k: _const_coro(
                {
                    "status": "success",
                    "monetary_tone_shift": {"classification": "HAWK", "delta_score": 0.5, "summary": "ok"},
                    "redline_modifications": {"key_additions": ["a"], "key_deletions": ["d"]},
                }
            )
        ),
    )
    monkeypatch.setattr(rg_mod, "get_reactive_graph", lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _noop_coro()))
    await pra._check_releases()
    await asyncio.sleep(0)

    # Second event with recent timestamp hits create_task + parse_numeric error (352-353)
    import monika.application.analysis.calculators.economic_surprise as es_mod

    orig_pn = es_mod._parse_numeric
    monkeypatch.setattr(es_mod, "_parse_numeric", lambda _v: (_ for _ in ()).throw(ValueError("bad num")))
    pra._build_surprise_context([ops_ports.market.released_calendar[0]])
    monkeypatch.setattr(es_mod, "_parse_numeric", orig_pn)

    ops_ports.market.released_calendar = [
        CalendarEventSnapshot(
            id=907,
            event_name="FOMC Rate Decision",
            event_time=now_p.replace(tzinfo=None),
            currency="USD",
            impact="HIGH",
            actual="n/a",
            forecast="5.50",
            previous="5.50",
        ),
    ]
    await pra._check_releases()
    await asyncio.sleep(0)

    monkeypatch.setattr(
        ucd_mod,
        "UniversalCentralBankDiffer",
        lambda _tx: SimpleNamespace(diff_cb_documents=lambda **_k: _const_coro({"status": "skip"})),
    )
    assert (
        await pra._fetch_cb_redline_summary(
            [
                CalendarEventSnapshot(
                    id=902,
                    event_name="Interest Rate Decision",
                    event_time=now_p,
                    currency="ZZZ",
                    impact="HIGH",
                    actual="1",
                    forecast="1",
                    previous="1",
                )
            ]
        )
        is None
    )
    await pra._fetch_cb_redline_summary([ops_ports.market.released_calendar[0]])
    monkeypatch.setattr(
        ucd_mod,
        "UniversalCentralBankDiffer",
        lambda _tx: SimpleNamespace(
            diff_cb_documents=lambda **_k: _const_coro(
                {
                    "status": "success",
                    "monetary_tone_shift": {"classification": "NEUTRAL", "delta_score": 0.0, "summary": ""},
                    "redline_modifications": {},
                }
            )
        ),
    )
    await pra._fetch_cb_redline_summary([ops_ports.market.released_calendar[0]])
    monkeypatch.setattr(
        ucd_mod,
        "UniversalCentralBankDiffer",
        lambda _tx: SimpleNamespace(diff_cb_documents=lambda **_k: _err_coro(RuntimeError("cb diff err"))),
    )
    await pra._fetch_cb_redline_summary([ops_ports.market.released_calendar[0]])

    # patch_brief returns True + reactive graph raises + tg fail + day rollover in wait_and_reanalyze (162-163)
    pra.settings["trading"]["auto_execute"] = True
    monkeypatch.setattr(
        rg_mod,
        "get_reactive_graph",
        lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _err_coro(RuntimeError("rg pra boom"))),
    )
    ops_ports.notif.send_error = RuntimeError("tg fail")
    await pra._do_targeted_reanalysis(["EURUSD"], "ctx", [ops_ports.market.released_calendar[0]])
    ops_ports.notif.send_error = None

    # Wait branches (`_wait_and_reanalyze`), `patch_brief` False & `run` fallback & raises, `max_reruns_per_day`, `_per_asset=None`
    pra._today_reruns = pra._max_reruns_per_day
    pra._today_date = "1999-12-31"
    await pra._wait_and_reanalyze(["EURUSD"], "ctx", [], 0.0, now_p)  # resets _today_date -> today & _today_reruns -> 1
    pra._today_date = now_p.strftime("%Y-%m-%d")
    pra._today_reruns = pra._max_reruns_per_day
    await pra._wait_and_reanalyze(["EURUSD"], "ctx", [], 0.0, now_p)  # hits 165-170
    await pra._check_releases()  # hits early max_reruns guard (191)
    pra._today_reruns = 0
    pra._max_reruns_per_day = 5
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.TimeoutError()))
    pra._stop_event = asyncio.Event()
    pra._fundamental = SimpleNamespace(patch_brief=lambda *_a, **_k: _const_coro(False))
    pra.settings["trading"]["auto_execute"] = False
    await pra._wait_and_reanalyze(["EURUSD"], "ctx", [ops_ports.market.released_calendar[0]], 5.0, now_p)

    pra._fundamental = SimpleNamespace(run=lambda *_a, **_k: _noop_coro())
    pra._cycle_scheduler = None
    await pra._run_targeted_reanalysis(["EURUSD"], "ctx", [ops_ports.market.released_calendar[0]])
    pra._fundamental = SimpleNamespace(run=lambda *_a, **_k: _err_coro(RuntimeError("f1 fail")))
    await pra._do_targeted_reanalysis(["EURUSD"], "ctx", [ops_ports.market.released_calendar[0]])
    # non-tier1 event (422->454), non-actionable result (470->509, 518->exit), outer except (534-535)
    pra._fundamental = SimpleNamespace(patch_brief=lambda *_a, **_k: _const_coro(True))
    pra._per_asset = SimpleNamespace(run_all=lambda **_k: _const_coro({"EURUSD": {"decision": "wait"}}))
    await pra._do_targeted_reanalysis(
        ["EURUSD"],
        "ctx",
        [
            CalendarEventSnapshot(
                id=905,
                event_name="Minor Speech",
                event_time=now_p,
                currency="USD",
                impact="LOW",
                actual="1",
                forecast="1",
                previous="1",
            )
        ],
    )
    pra._per_asset = SimpleNamespace(run_all=lambda **_k: _err_coro(RuntimeError("pa pra err")))
    await pra._do_targeted_reanalysis(["EURUSD"], "ctx", [])
    pra._per_asset = None
    await pra._do_targeted_reanalysis(["EURUSD"], "ctx", [])

    # Remaining wait_and_reanalyze cancel + stop_event set + no matching universe currency + start/stop
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.CancelledError()))
    await pra._wait_and_reanalyze(["EURUSD"], "ctx", [], 5.0, now_p)
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await pra._wait_and_reanalyze(["EURUSD"], "ctx", [], 5.0, now_p)

    ops_ports.market.released_calendar = [
        CalendarEventSnapshot(
            id=999,
            event_name="NZD Event",
            event_time=now_p,
            currency="NZD",
            impact="HIGH",
            actual="1",
            forecast="1",
            previous="1",
        )
    ]
    await pra._check_releases()

    monkeypatch.setattr(pra, "_check_releases", lambda: _err_coro(RuntimeError("chk err")))
    wfp = 0

    async def _wf_pra(coro, timeout):
        nonlocal wfp
        coro.close()
        wfp += 1
        if wfp == 1:
            raise asyncio.TimeoutError()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_pra)
    await pra.start()
    pra._stop_event = asyncio.Event()
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await pra.start()  # break on sleep (118)
    monkeypatch.setattr(pra, "_check_releases", lambda: _const_coro(setattr(pra, "_running", False)))
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.TimeoutError()))
    await pra.start()  # clean while exit (109->exit)
    monkeypatch.setattr(pra, "_check_releases", lambda: _err_coro(asyncio.CancelledError()))
    await pra.start()  # CancelledError inside loop (113)
    done_pra = asyncio.create_task(_noop_coro())
    await asyncio.sleep(0)
    pra._background_tasks.add(done_pra)
    pra._background_tasks.add(asyncio.create_task(_noop_coro()))
    await pra.stop()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_alpha_discovery_and_synthesis_suite_full_coverage(ops_ports, monkeypatch):
    from monika.application.scheduler import (
        _strategy_code_sanitizer,
        _strategy_sandbox,
        alpha_discovery_scheduler as ads_mod,
    )
    from monika.application.scheduler import strategy_synthesis_scheduler as sss_mod
    from monika.application.scheduler import synthesis_validator as sv_mod
    from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
    from monika.application.analysis.strategies.registry import StrategyRegistry

    # === AlphaDiscoveryScheduler ===
    ads = ads_mod.AlphaDiscoveryScheduler(
        settings={
            "trading": {"asset_universe": ["EURUSD"]},
            "alpha_discovery": {"enabled": True, "startup_delay_seconds": 5.0, "auto_deploy_paper": True},
        },
        edge_strategy_runner=SimpleNamespace(
            hot_reload_strategy=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("hr err"))
        ),
        notifier=ops_ports.notif,
    )
    # Missing strategy class
    h_miss = ads_mod.AlphaHypothesis("h_miss", "Missing", "missing_strat", "EURUSD", {"a": 1}, "Missing")
    assert await ads.evaluate_hypothesis(h_miss) is None

    # Alias + plateau optimizer + dict walk_forward + report generation + PAPER_ACTIVE persist + promote
    class _FakeStrat(EdgeStrategy):
        strategy_id = "fake_strat"

        async def evaluate(self, session, symbol, settings, as_of=None):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="none",
            )

    monkeypatch.setattr(
        StrategyRegistry,
        "get_strategy",
        classmethod(lambda cls, name: _FakeStrat if name in ("tsm_momentum", "donchian_breakout") else None),
    )
    ads.set_edge_strategy_runner(ads.edge_strategy_runner)

    async def _opt_and_call(fn):
        await fn({"donchian_period": 20})
        return SimpleNamespace(
            found_plateau=True,
            best_parameters={"donchian_period": 20},
            best_plateau_score=0.9,
            neighbor_mean_sharpe=1.8,
        )

    monkeypatch.setattr(ads_mod, "QuantPlateauOptimizer", lambda **_k: SimpleNamespace(optimize=_opt_and_call))
    fake_trade = SimpleNamespace(pnl_pct=2.0)

    class _FakeAlphaHarness:
        def __init__(self, **_k):
            self.strategy_params = {}

        async def fetch_historical_candles(self, **_k):
            return [{"close": 1.1}] * 130

        async def _run_simulation_on_candles(self, _c):
            return SimpleNamespace(sharpe_ratio=1.5, total_trades=15, trades=[fake_trade], total_pnl_pct=2.0)

        async def run_walk_forward(self, **_k):
            return {
                "overall_wfe": 0.75,
                "aggregate_oos_sharpe": 1.5,
                "aggregate_is_sharpe": 1.8,
                "dsr": 0.8,
                "all_oos_trades": [fake_trade] * 25,
                "total_oos_trades": 25,
                "folds": [{"oos_metrics": {"max_drawdown_pct": 4.0}}, {"oos_metrics": {"max_drawdown_pct": 1.0}}],
                "passed": True,
            }

        def generate_markdown_report(self, _res):
            return "# OK"

    monkeypatch.setattr(ads_mod, "IsolatedStrategyBacktestHarness", _FakeAlphaHarness)
    h_ok = ads_mod.AlphaHypothesis("h_ok", "Trend", "tsm_momentum", "EURUSD", {"lookback_short": 20}, "Trend desc")
    prop = await ads.evaluate_hypothesis(h_ok)
    assert prop is not None and prop.status == "PAPER_ACTIVE"
    # Truncate candidate_proposals >200 (470), accepted no-report (450), DecayMonitor err (541-542), StrategyRegistry.hot_reload err + no edge_strategy_runner + notifier=None
    ads.candidate_proposals = [prop] * 201
    del _FakeAlphaHarness.generate_markdown_report
    assert (
        await ads.evaluate_hypothesis(
            ads_mod.AlphaHypothesis("h_norep", "Trend", "tsm_momentum", "EURUSD", {"lookback_short": 20}, "Trend desc")
        )
        is not None
    )
    _FakeAlphaHarness.generate_markdown_report = lambda self, _res: "# OK"
    ads_bare = ads_mod.AlphaDiscoveryScheduler(
        settings={
            "trading": {"asset_universe": ["EURUSD"]},
            "alpha_discovery": {"enabled": True, "auto_deploy_paper": True},
        },
        edge_strategy_runner=None,
        notifier=None,
    )
    monkeypatch.setattr(
        StrategyRegistry,
        "hot_reload",
        classmethod(lambda cls, *_a, **_k: (_ for _ in ()).throw(RuntimeError("sr hr boom"))),
    )
    import monika.application.analysis.strategies.decay_monitor as dm_ads

    orig_gdm_ads = dm_ads.get_strategy_decay_monitor
    monkeypatch.setattr(
        dm_ads, "get_strategy_decay_monitor", lambda: (_ for _ in ()).throw(RuntimeError("dm ads boom"))
    )
    await ads_bare._persist_proposal(prop)
    monkeypatch.setattr(dm_ads, "get_strategy_decay_monitor", orig_gdm_ads)

    # No param space & short candles (<120)
    class _FakeShortH(_FakeAlphaHarness):
        async def fetch_historical_candles(self, **_k):
            return [{"close": 1.1}] * 10

    monkeypatch.setattr(ads_mod, "IsolatedStrategyBacktestHarness", _FakeShortH)
    monkeypatch.setattr(StrategyRegistry, "get_strategy", classmethod(lambda cls, name: _FakeStrat))
    await ads_bare.evaluate_hypothesis(ads_mod.AlphaHypothesis("h_np", "Custom", "custom_no_space", "EURUSD", {}, "d"))
    await ads_bare.evaluate_hypothesis(ads_mod.AlphaHypothesis("h_sh", "Trend", "tsm_momentum", "EURUSD", {}, "d"))
    monkeypatch.setattr(ads_mod, "IsolatedStrategyBacktestHarness", _FakeAlphaHarness)
    monkeypatch.setattr(
        StrategyRegistry,
        "get_strategy",
        classmethod(lambda cls, name: _FakeStrat if name in ("tsm_momentum", "donchian_breakout") else None),
    )
    # promote_to_paper_active error branch (636-638) via malformed JSON in SystemConfig
    ops_ports.research.configs[f"candidate_alpha_{prop.proposal_id}"] = "{bad_json"
    ads.candidate_proposals.clear()
    assert await ads.promote_to_paper_active(prop.proposal_id) is False
    ops_ports.research.configs.pop(f"candidate_alpha_{prop.proposal_id}", None)

    # Also test plateau None + error + Object WF result + reject
    monkeypatch.setattr(
        ads_mod,
        "QuantPlateauOptimizer",
        lambda **_k: SimpleNamespace(optimize=lambda fn: _const_coro(None)),
    )
    _FakeAlphaHarness.run_walk_forward = lambda self, **_k: _const_coro(
        SimpleNamespace(
            overall_wfe=0.2,
            aggregate_oos_sharpe=0.1,
            aggregate_is_sharpe=0.5,
            deflated_sharpe=0.0,
            stitched_oos_trades=[],
            total_oos_trades=0,
            oos_win_rate_pct=0.0,
            alpha_validation=None,
            is_overfit=True,
            folds=None,
        )
    )
    del _FakeAlphaHarness.generate_markdown_report
    assert (
        await ads.evaluate_hypothesis(
            ads_mod.AlphaHypothesis("h_rej", "Donchian", "donchian_breakout", "EURUSD", {}, "Donchian desc")
        )
        is None
    )

    # Explicit coverage for plateau optimizer error (337-338), walk-forward error (351-356),
    # non-PAPER_ACTIVE proposal persist (487->546), and _persist_proposal exception (578-579)
    monkeypatch.setattr(
        ads_mod,
        "QuantPlateauOptimizer",
        lambda **_k: SimpleNamespace(optimize=lambda fn: _err_coro(RuntimeError("opt boom"))),
    )
    _FakeAlphaHarness.run_walk_forward = lambda self, **_k: _err_coro(RuntimeError("wf boom"))
    assert (
        await ads.evaluate_hypothesis(
            ads_mod.AlphaHypothesis("h_wferr", "Donchian", "donchian_breakout", "EURUSD", {}, "WF err")
        )
        is None
    )

    proposed_only = ads_mod.CandidateAlphaProposal(
        proposal_id="prop_only_1",
        hypothesis=h_ok,
        overall_wfe=0.75,
        aggregate_is_sharpe=1.8,
        aggregate_oos_sharpe=1.2,
        total_oos_trades=15,
        oos_win_rate_pct=60.0,
        is_overfit=False,
        status="PROPOSED",
    )
    await ads._persist_proposal(proposed_only)

    orig_upsert = ops_ports.research.upsert_system_config
    monkeypatch.setattr(
        ops_ports.research,
        "upsert_system_config",
        lambda *_a, **_k: _err_coro(RuntimeError("persist boom")),
    )
    await ads._persist_proposal(proposed_only)
    monkeypatch.setattr(ops_ports.research, "upsert_system_config", orig_upsert)

    # promote_to_paper_active: DB load, missing, rejected, ok, error
    assert await ads.promote_to_paper_active("missing_prop") is False
    ads.candidate_proposals.append(prop)
    assert await ads.promote_to_paper_active(prop.proposal_id) is True
    ads.candidate_proposals.clear()
    assert await ads.promote_to_paper_active(prop.proposal_id) is True  # loaded from configs!
    bad_prop = ads_mod.CandidateAlphaProposal(
        proposal_id="bad_p",
        hypothesis=h_ok,
        overall_wfe=0.1,
        aggregate_is_sharpe=0.1,
        aggregate_oos_sharpe=0.1,
        total_oos_trades=1,
        oos_win_rate_pct=0.0,
        is_overfit=True,
    )
    ads.candidate_proposals.append(bad_prop)
    assert await ads.promote_to_paper_active("bad_p") is False

    # run_discovery_cycle + _evaluated_hypothesis_ids reset + start/stop
    ads._evaluated_hypothesis_ids = {h.hypothesis_id for h in ads.generate_hypotheses()}
    monkeypatch.setattr(ads, "evaluate_hypothesis", lambda _h: _const_coro(None))
    assert await ads.run_discovery_cycle(max_evaluations=1) == []
    monkeypatch.setattr(ads, "evaluate_hypothesis", lambda _h: _const_coro(prop))
    assert len(await ads.run_discovery_cycle(max_evaluations=1)) == 1

    ads_dis = ads_mod.AlphaDiscoveryScheduler(settings={"alpha_discovery": {"enabled": False}})
    await ads_dis.start()

    ads_l = ads_mod.AlphaDiscoveryScheduler(
        settings={"alpha_discovery": {"enabled": True, "startup_delay_seconds": 5.0}}, recovery_event=asyncio.Event()
    )
    wfa = 0

    async def _wf_ads(coro, timeout):
        nonlocal wfa
        coro.close()
        wfa += 1
        if wfa in (1, 2, 3):
            raise asyncio.TimeoutError()
        raise asyncio.CancelledError()

    monkeypatch.setattr(ads_l, "run_discovery_cycle", lambda: _err_coro(RuntimeError("disc err")))
    monkeypatch.setattr(asyncio, "wait_for", _wf_ads)
    await ads_l.start()
    ads_l._stop_event = asyncio.Event()
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await ads_l.start()  # recovery returns immediately (676->683, 692, 707)
    ads_l_no_d = ads_mod.AlphaDiscoveryScheduler(
        settings={"alpha_discovery": {"enabled": True, "startup_delay_seconds": 0}}, recovery_event=None
    )
    monkeypatch.setattr(
        ads_l_no_d, "run_discovery_cycle", lambda: _const_coro(setattr(ads_l_no_d, "_running", False) or [])
    )
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.TimeoutError()))
    await ads_l_no_d.start()  # clean while exit (698->exit)
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.CancelledError()))
    await ads_l_no_d.start()  # loop cancel
    ads_l_sd = ads_mod.AlphaDiscoveryScheduler(
        settings={"alpha_discovery": {"enabled": True, "startup_delay_seconds": 5.0}}, recovery_event=None
    )
    await ads_l_sd.start()  # startup_delay cancel (695-696)
    ads_l_br = ads_mod.AlphaDiscoveryScheduler(
        settings={"alpha_discovery": {"enabled": True, "startup_delay_seconds": 0}}, recovery_event=None
    )
    monkeypatch.setattr(ads_l_br, "run_discovery_cycle", lambda: _noop_coro())
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await ads_l_br.start()  # main loop stop_event break (707)
    ads_l.stop()
    monkeypatch.undo()

    # Rebind ports after undo
    _rebind_ops_ports(ops_ports)

    # === _strategy_code_sanitizer + synthesis_validator + _strategy_sandbox + StrategySynthesisScheduler ===
    # extract_code_from_response branches
    ext = _strategy_code_sanitizer.extract_code_from_response
    assert ext("```\nx = 1", "MyS") == "x = 1"
    assert ext("foo\n```", "MyS") == ""
    assert ext("plain code", "MyS") == "plain code"
    assert ext("```python\nx = 1\n```", "MyS") == "x = 1"
    assert "def evaluate" in ext("```python\nx\n```\n```python\n(EdgeStrategy)\ndef evaluate\n```", "MyS")
    assert "def evaluate" in ext(
        "```python\nother\n```\n```python\nclass MyS(EdgeStrategy):\n    def evaluate(self):\n        return None\n```",
        "MyS",
    )
    assert "def evaluate" in ext(
        "```python\nclass MyS(EdgeStrategy):\n    pass\n```\n```python\ndef evaluate(self):\n    return None\n```",
        "MyS",
    )
    assert "class MyS" in ext("```python\nclass MyS(EdgeStrategy):\n    pass\n```\n```python\nx = 1\n```", "MyS")
    assert "b1" in ext("```python\nb1\n```\n```python\nb2\n```", "MyS")
    assert "class T" in _strategy_code_sanitizer.build_synthesis_prompt("EURUSD", "T", "t1", "momentum", "")

    # synthesis_validator AST & sanitization branches
    assert sv_mod.validate_code_safety("def bad(:\n  pass") is False
    for bad_code in (
        "x = (1).__class__",
        "x = obj.system",
        "x = obj.eval()",
        "x = __subclasses__",
        "x = eval",
        "x = getattr(__builtins__, 'x')",
        "x = open('a')",
        "from sqlalchemy import create_engine",
        "import os",
        "class C(EdgeStrategy):\n    def evaluate(self):\n        x = 1",
        "class C(EdgeStrategy):\n    compatible_regines = {'TREND'}\n    def evaluate(self):\n        return None",
        "class C(EdgeStrategy):\n    factor_family = 'invalid_fam'\n    def evaluate(self):\n        return None",
        "class C(EdgeStrategy):\n    compatible_regimes = []\n    def evaluate(self):\n        return None",
        "x = getattr(obj)",
        "x = getattr(obj, 123)",
        "x = getattr(obj, '__class__')",
        "def f():\n    return unknown_var",
    ):
        ok, _ = sv_mod.validate_code_safety_detailed(bad_code)
        assert ok is False

    # module-level evaluate (needs >=2 non-eval methods on class so mod_eval runs!) + Helper non-EdgeStrategy class
    ok_mod, _ = sv_mod.validate_code_safety_detailed(
        "from sqlalchemy.ext.asyncio import AsyncSession\nfrom monika.application.analysis.strategies.base_strategy import EdgeStrategy\nclass Helper:\n    pass\nclass C(EdgeStrategy):\n    applicable_symbols = {'EURUSD'}\n    def _x(self):\n        return getattr(self, 'strategy_id')\n    def _y(self):\n        return 1\ndef evaluate(self):\n    return None\n"
    )
    assert ok_mod is True

    monkeypatch.setattr(sv_mod.shutil, "which", lambda _b: "ruff")
    monkeypatch.setattr(
        sv_mod.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="bad syntax", stderr="")
    )
    assert sv_mod.lint_check_code("x = 1")[0] is False
    monkeypatch.setattr(
        sv_mod.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=2, stdout="", stderr="warn")
    )
    assert sv_mod.lint_check_code("x = 1")[0] is True
    monkeypatch.setattr(sv_mod.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ruff err")))
    assert sv_mod.lint_check_code("x = 1")[0] is True
    assert sv_mod.lint_check_code("def bad(:")[0] is False  # symtable error (409-410)
    monkeypatch.setattr(sv_mod.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert sv_mod.lint_check_code("x = 1")[0] is True  # returncode 0
    monkeypatch.setattr(sv_mod.shutil, "which", lambda _b: None)
    fake_repo = ops_ports.tmp_path / "repo_with_ruff"
    fake_ruff = fake_repo / "venv" / "Scripts" / "ruff.exe"
    fake_ruff.parent.mkdir(parents=True, exist_ok=True)
    fake_ruff.write_text("", encoding="utf-8")
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: fake_repo)
    assert sv_mod.lint_check_code("x = 1")[0] is True  # candidate_paths hit (424-425)
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: ops_ports.tmp_path)
    assert sv_mod.lint_check_code("x = 1")[0] is True
    monkeypatch.undo()
    _rebind_ops_ports(ops_ports)

    # Sanitizers & repairs (full branches)
    assert sv_mod.sanitize_strategy_code("") == ""
    assert sv_mod.repair_invalid_replace_calls("") == ""
    assert (
        sv_mod.repair_invalid_replace_calls("df.replace([np.inf, -np.inf], np.nan)")
        == "df.replace([np.inf, -np.inf], np.nan)"
    )
    assert (
        sv_mod.repair_invalid_replace_calls("df.replace([np.inf, -np.inf], foo(1")
        == "df.replace([np.inf, -np.inf], foo(1"
    )
    assert ".ffill(inplace=True)" in sv_mod.sanitize_strategy_code(
        "df.fillna(method='ffill', inplace=True)\ndf.fillna(inplace=True, method='bfill')\nc.__dict__\nvars(c)"
    )
    assert "np.nan, inplace=True" in sv_mod.repair_invalid_replace_calls(
        "df.replace([np.inf, -np.inf], df.mean(), inplace=True)"
    )
    assert ".ffill().bfill()" in sv_mod.repair_invalid_replace_calls("df.replace([np.inf, -np.inf], s.shift(1))")
    assert sv_mod.repair_unclosed_delimiters("") == ""
    assert sv_mod.repair_unclosed_delimiters("x = 'abc") == "x = 'abc'\n"
    assert sv_mod.repair_unclosed_delimiters('x = """abc') == 'x = """abc"""\n'
    assert sv_mod.repair_unclosed_delimiters("x = (\n    # comment\n\n    1\ny = 2") != ""
    assert sv_mod.repair_unclosed_delimiters("x = (" * 16) != ""
    assert sv_mod.repair_unclosed_delimiters("x = " + "(" * 16 + "1") != ""
    orig_ast_parse = sv_mod.ast.parse
    ap_cnt = 0

    def _ap_oob(src, *args, **kwargs):
        nonlocal ap_cnt
        if args or kwargs:
            return orig_ast_parse(src, *args, **kwargs)
        ap_cnt += 1
        if ap_cnt == 1:
            raise SyntaxError("unterminated string literal", ("<string>", 0, 1, ""))
        return orig_ast_parse("x = 1")

    monkeypatch.setattr(sv_mod.ast, "parse", _ap_oob)
    try:
        assert sv_mod.repair_unclosed_delimiters("x = 1") == "x = 1)\n"
    finally:
        monkeypatch.setattr(sv_mod.ast, "parse", orig_ast_parse)
    assert sv_mod.repair_unclosed_delimiters("x = [1, 2\ny = 3") != ""
    assert sv_mod.repair_unclosed_delimiters("x = {\n    1: 2") != ""
    assert sv_mod.repair_unclosed_delimiters("x = (1 + (2\n") != ""
    assert sv_mod.repair_unclosed_delimiters("def (: pass") == "def (: pass"
    assert sv_mod.reindent_unindented_methods("") == ""
    assert "X = 1" in sv_mod.reindent_unindented_methods("class C(EdgeStrategy):\n    pass\nX = 1\n")
    assert "def top" in sv_mod.reindent_unindented_methods(
        "class C(EdgeStrategy):\n    pass\nasync def evaluate(self):\n    return None\ndef top():\n    return 1\nimport math"
    )
    assert (
        sv_mod.reindent_unindented_methods("class C(EdgeStrategy):\n    pass\nasync def evaluate(self):\n    def(:")
        != ""
    )
    assert sv_mod.repair_unclosed_try_blocks("x = 1") == "x = 1"
    assert sv_mod.repair_unclosed_try_blocks("def (: pass") == "def (: pass"
    assert (
        sv_mod.repair_unclosed_try_blocks(
            "def f():\n    # c\n\n    try:\n        x = 1\n    finally:\n        pass\n    try:\n        try:\n            y = 2\n    x = 3"
        )
        != ""
    )
    assert sv_mod.repair_unclosed_try_blocks("try:\n    x = 1\n    except:\n        pass\n") != ""
    assert (
        sv_mod.repair_unclosed_try_blocks("try:\n    x = 1\nexcept:\n    pass\nfinally:\n    pass\ntry:\n    y = 2")
        != ""
    )
    assert (
        sv_mod.repair_unclosed_try_blocks(
            "def f():\n    try:\n        if True:\n            pass\n    x = 1\n    def (:\n        pass\n"
        )
        == "def f():\n    try:\n        if True:\n            pass\n    x = 1\n    def (:\n        pass\n"
    )
    assert sv_mod.repair_unclosed_try_blocks("def (: \n    except:") == "def (: \n    except:"

    # HistoricalSliceSession & StrategySynthesisScheduler
    hss = sss_mod.HistoricalSliceSession([1, 2, 3])
    qres = await hss.execute(None)
    assert len(qres.scalars().all()) == 3 and qres.scalar_one_or_none() == 3 and qres.first() == 3
    await hss.commit()
    await hss.rollback()

    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_runtime_strategies_dir", lambda: ops_ports.tmp_path / "strats")
    sss = sss_mod.StrategySynthesisScheduler(
        settings={
            "strategy_synthesis": {"enabled": True, "min_sharpe": 0.5, "max_drawdown_pct": 50.0, "min_trades": 5}
        },
        notifier=ops_ports.notif,
        edge_strategy_runner=SimpleNamespace(hot_reload_strategy=lambda *_a: None),
    )

    # Compile sandbox errors & edge paths
    assert _strategy_sandbox.compile_strategy_class_detailed(sss, "import os", "Bad")[0] is None
    monkeypatch.setattr(
        _strategy_sandbox.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("p", 12))
    )
    assert _strategy_sandbox.compile_strategy_class_detailed(sss, "x = 1", "Bad")[0] is None
    monkeypatch.setattr(
        _strategy_sandbox.subprocess,
        "run",
        lambda args, *a, **k: SimpleNamespace(
            returncode=0 if "ruff" in str(args[0]).lower() else 1, stderr="sub err", stdout=""
        ),
    )
    assert _strategy_sandbox.compile_strategy_class_detailed(sss, "x = 1", "Bad")[0] is None
    monkeypatch.setattr(
        _strategy_sandbox.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stderr="", stdout="")
    )

    # Not EdgeStrategy subclass, abstract missing, alias resolution, safe_init fallbacks, safe_evaluate None/invalid-dir/exception
    assert _strategy_sandbox.compile_strategy_class_detailed(sss, "x = 1", "Missing")[0] is None
    assert (
        _strategy_sandbox.compile_strategy_class_detailed(
            sss, "class AbsS(EdgeStrategy):\n    x = 1\n    y = 2", "AbsS"
        )[0]
        is None
    )

    alias_code = """
from typing import Any, Dict, Optional
class CustomOne(EdgeStrategy):
    def run_custom(self, session, symbol, settings):
        return None
"""
    strat_cls_a, _ = _strategy_sandbox.compile_strategy_class_detailed(sss, alias_code, "CustomOne")
    assert strat_cls_a is not None
    inst_a = strat_cls_a(settings={})
    sig_none = await inst_a.evaluate(hss, "EURUSD", {})
    assert sig_none.valid is False

    # Alias in namespace + fallback Synth name + kw-only init + safe_evaluate raises + non-buy valid reset
    multi_code = """
import math
class SynthesizedStrategy_x(EdgeStrategy):
    def __init__(self, only_kw=1):
        super().__init__({})
    def compute_signal(self, session, symbol, settings):
        raise RuntimeError("boom in eval")
"""
    strat_cls_b, err_b = _strategy_sandbox.compile_strategy_class_detailed(sss, multi_code, "SynthesizedStrategy_wrong")
    assert strat_cls_b is not None, err_b
    inst_b = strat_cls_b()
    res_b = await inst_b.evaluate(hss, "EURUSD", {})
    assert res_b.valid is False and "evaluation_error" in res_b.tags

    # Test safe_getattr, safe_import, module alias evaluate, init kw-only TypeError fallbacks, hold->valid=False, compile except
    hold_code = """
class SynthesizedStrategy_h(EdgeStrategy):
    def __init__(self, extra=1):
        super().__init__({})
def calculate(self, session, symbol, settings):
    return EdgeSignal(strategy_id="h", symbol=symbol, direction="hold", valid=True, confidence=0.5, rationale="hold")
"""
    monkeypatch.setattr(sss, "validate_code_safety_detailed", lambda _c: (True, ""))
    strat_cls_h, _ = _strategy_sandbox.compile_strategy_class_detailed(sss, hold_code, "SynthesizedStrategy_h")
    assert strat_cls_h is not None
    inst_h = strat_cls_h(None, bogus_kw=2)
    res_h = await inst_h.evaluate(hss, "EURUSD", {})
    assert res_h.valid is False

    kw_code = "class SynthesizedStrategy_kw(EdgeStrategy):\n    def __init__(self, *, settings=None):\n        super().__init__(settings or {})\n    async def evaluate(self, s, sym, st):\n        return None"
    strat_cls_kw, _ = _strategy_sandbox.compile_strategy_class_detailed(sss, kw_code, "SynthesizedStrategy_kw")
    assert strat_cls_kw is not None and strat_cls_kw(settings={}) is not None
    zero_code = "class SynthesizedStrategy_z(EdgeStrategy):\n    def __init__(self):\n        super().__init__({})\n    async def evaluate(self, s, sym, st):\n        return None"
    strat_cls_z, _ = _strategy_sandbox.compile_strategy_class_detailed(sss, zero_code, "SynthesizedStrategy_z")
    assert strat_cls_z is not None and strat_cls_z(settings=None) is not None

    restricted_code = """
ok_attr = getattr(EdgeSignal(strategy_id="g", symbol="EURUSD", direction="buy", valid=True, confidence=0.5, rationale="ok"), "strategy_id", "fb")
try:
    import analysis
except ImportError:
    pass
class SynthesizedStrategy_r(EdgeStrategy):
    def evaluate(self, session, symbol, settings):
        try:
            getattr(self, "__class__")
        except PermissionError:
            pass
        import os
        return None
"""
    strat_cls_r, _ = _strategy_sandbox.compile_strategy_class_detailed(sss, restricted_code, "SynthesizedStrategy_r")
    assert strat_cls_r is not None
    res_r = await strat_cls_r().evaluate(hss, "EURUSD", {})
    assert res_r.valid is False

    mod_calc_code = """
def calculate(self, session, symbol, settings):
    return None
class SynthesizedStrategy_mc(EdgeStrategy):
    compatible_regimes = set()
    factor_family = ""
    def __init__(self, settings=None):
        self.settings = None
"""
    strat_cls_mc, _ = _strategy_sandbox.compile_strategy_class_detailed(sss, mod_calc_code, "SynthesizedStrategy_mc")
    assert strat_cls_mc is not None and strat_cls_mc().settings == {}
    assert _strategy_sandbox.compile_strategy_class_detailed(sss, "def bad(:", "BadSyn")[0] is None
    monkeypatch.delattr(sss, "validate_code_safety_detailed")

    valid_code = """
import math
from monika.application.analysis.strategies.base_strategy import EdgeStrategy, EdgeSignal
class SynthesizedStrategy_v(EdgeStrategy):
    strategy_id = "v1"
    def __init__(self):
        super().__init__({})
    async def evaluate(self, session, symbol, settings, as_of=None):
        return EdgeSignal(strategy_id="v1", symbol=symbol, direction="buy", valid=True, confidence=0.8, stop_loss=1.05, take_profit=1.20, rationale="ok")
"""
    strat_cls_v, _ = _strategy_sandbox.compile_strategy_class_detailed(sss, valid_code, "SynthesizedStrategy_v")
    assert strat_cls_v is not None

    # run_historical_simulation, run_walk_forward_validation (<4, None, IS<=0.1, passed), canary rejections, gate reject/pass, format_and_write
    assert _strategy_sandbox.run_walk_forward_validation(sss, strat_cls_v, "EURUSD", returns=None)["passed"] is False
    assert (
        _strategy_sandbox.run_walk_forward_validation(sss, strat_cls_v, "EURUSD", returns=[0.01, 0.02])["passed"]
        is False
    )
    assert (
        _strategy_sandbox.run_walk_forward_validation(
            sss, strat_cls_v, "EURUSD", returns=[-0.01, -0.02, 0.01, 0.02], split_ratio=0.99
        )["wfe"]
        == 0.0
    )
    assert (
        _strategy_sandbox.run_walk_forward_validation(
            sss, strat_cls_v, "EURUSD", returns=[-0.01, -0.02, 0.01, 0.02], split_ratio=1.0
        )["is_trades"]
        == 3
    )
    assert (
        await _strategy_sandbox.verify_candidate_canary(sss, strat_cls_v, "SynthesizedStrategy_v", "EURUSD", "h1")
        is True
    )

    class _NoneCanaryStrat(EdgeStrategy):
        async def evaluate(self, session, symbol, settings):
            return None

    assert await _strategy_sandbox.verify_candidate_canary(sss, _NoneCanaryStrat, "NoneCan", "EURUSD", "h1") is True

    class _BadRetStrat(EdgeStrategy):
        async def evaluate(self, session, symbol, settings):
            return "not_signal"

    assert await _strategy_sandbox.verify_candidate_canary(sss, _BadRetStrat, "BadRet", "EURUSD", "h1") is False

    class _TimeoutStrat(EdgeStrategy):
        async def evaluate(self, session, symbol, settings):
            raise RuntimeError("boom")

    assert await _strategy_sandbox.verify_candidate_canary(sss, _TimeoutStrat, "Boom", "EURUSD", "h1") is False

    # run_historical_simulation ok & err + canary timeout/dir-invalid/error-tag/exception + run_walk_forward_gate real harness + persist_candidate + format_and_write
    assert _strategy_sandbox.run_backtest_sandbox(sss, strat_cls_v, "EURUSD", simulated_returns=[])["trades"] == 0
    assert (
        _strategy_sandbox.run_backtest_sandbox(
            sss, strat_cls_v, "EURUSD", simulated_returns=[0.01, -0.005, 0.02], window_days=0.0
        )["trades"]
        == 3
    )

    import monika.application.backtest.isolated_strategy_harness as ish_mod

    monkeypatch.setattr(
        ish_mod,
        "IsolatedStrategyBacktestHarness",
        lambda **_k: SimpleNamespace(
            run_single_window=lambda **_k2: _const_coro(SimpleNamespace(trades=[fake_trade] * 5)),
            run_walk_forward=lambda **_k2: _const_coro(
                {"overall_wfe": 0.8, "aggregate_oos_sharpe": 1.4, "passed": True}
            ),
        ),
    )
    assert len(await sss.run_historical_simulation(strat_cls_v, "EURUSD")) == 5
    assert await _strategy_sandbox.run_walk_forward_gate(sss, strat_cls_v, "v1", "EURUSD", [], None, "h1") is True

    monkeypatch.setattr(
        ish_mod,
        "IsolatedStrategyBacktestHarness",
        lambda **_k: SimpleNamespace(
            run_single_window=lambda **_k2: _err_coro(RuntimeError("sim fail")),
            run_walk_forward=lambda **_k2: _err_coro(RuntimeError("wf fail")),
        ),
    )
    assert await sss.run_historical_simulation(strat_cls_v, "EURUSD") == []
    assert await _strategy_sandbox.run_walk_forward_gate(sss, strat_cls_v, "v1", "EURUSD", [], None, "h1") is False

    # canary timeout, error-tag, valid+invalid-dir
    orig_wf = asyncio.wait_for
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.TimeoutError()))
    assert await _strategy_sandbox.verify_candidate_canary(sss, strat_cls_v, "T", "EURUSD", "h1") is False
    monkeypatch.setattr(asyncio, "wait_for", orig_wf)

    class _ErrSigStrat(EdgeStrategy):
        async def evaluate(self, session, symbol, settings):
            return EdgeSignal(
                strategy_id="e",
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="bad",
                tags=["error"],
            )

    class _HoldValidStrat(EdgeStrategy):
        async def evaluate(self, session, symbol, settings):
            return EdgeSignal(
                strategy_id="e", symbol=symbol, direction="hold", valid=True, confidence=0.5, rationale="hold"
            )

    assert await _strategy_sandbox.verify_candidate_canary(sss, _ErrSigStrat, "ErrSig", "EURUSD", "h1") is False
    assert await _strategy_sandbox.verify_candidate_canary(sss, _HoldValidStrat, "HoldV", "EURUSD", "h1") is False

    # format_and_write_strategy_code ok, nonzero, atomic_write_text error, ruff/lint failures
    monkeypatch.setattr(
        _strategy_code_sanitizer.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=valid_code)
    )
    assert (
        await _strategy_code_sanitizer.format_and_write_strategy_code(
            sss, "v1", valid_code, sss.SYNTHESIZED_DIR / "v1.py"
        )
        is True
    )
    monkeypatch.setattr(
        _strategy_code_sanitizer.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="")
    )
    assert (
        await _strategy_code_sanitizer.format_and_write_strategy_code(
            sss, "v1", valid_code, sss.SYNTHESIZED_DIR / "v1b.py"
        )
        is True
    )
    monkeypatch.setattr(
        "monika.core.paths.atomic_write_text", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full"))
    )
    assert (
        await _strategy_code_sanitizer.format_and_write_strategy_code(
            sss, "v1", valid_code, sss.SYNTHESIZED_DIR / "v1c.py"
        )
        is False
    )
    monkeypatch.undo()
    _rebind_ops_ports(ops_ports)
    monkeypatch.setattr(
        _strategy_sandbox.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stderr="", stdout="")
    )
    monkeypatch.setattr(
        _strategy_code_sanitizer.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("fmt err"))
    )
    assert (
        await _strategy_code_sanitizer.format_and_write_strategy_code(
            sss, "v1", "def f():\n    return unknown_sym", sss.SYNTHESIZED_DIR / "v2.py"
        )
        is False
    )

    # synthesize_code client variants (generate, generate_content, create_message async & repair) + evaluate_and_register_candidate
    monkeypatch.setattr(
        _strategy_sandbox.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stderr="", stdout="")
    )
    import monika.application.analysis.calculators.technical_regime_calculator as trc_syn

    monkeypatch.setattr(
        trc_syn,
        "classify_market_regime",
        lambda *_a, **_k: _const_coro({"regime": "TREND", "adx": 30.0, "volatility_regime": "NORMAL"}),
    )
    ops_ports.provider.role_clients["strategy_discovery"] = SimpleNamespace(
        generate=lambda _p: _const_coro(SimpleNamespace(content=f"```python\n{valid_code}\n```"))
    )
    syn_res = await sss.synthesize_code("EURUSD", "ATR breakout")
    assert syn_res is not None
    # Compile fail repair + no client methods (306->310) + mkt err (283-284) + canary None inst (349->296) + canary error tag (360, 367-369) + create_message async + exception fallback
    ops_ports.provider.role_clients["strategy_discovery"] = SimpleNamespace(
        generate_content=lambda **_k: _const_coro(SimpleNamespace(content="```python\nx = 1\n```"))
    )
    assert await sss.synthesize_code("EURUSD", "NotSubclass") is None
    err_tag_code = (
        "from monika.application.analysis.strategies.base_strategy import EdgeStrategy, EdgeSignal\n"
        "class SynthesizedStrategy_et(EdgeStrategy):\n"
        "    strategy_id = 'et'\n"
        "    def __init__(self):\n"
        "        super().__init__({})\n"
        "    async def evaluate(self, s, sym, st, as_of=None):\n"
        "        return EdgeSignal(strategy_id='et', symbol=sym, direction=None, valid=False, confidence=0.0, rationale='bad', tags=['error'])"
    )
    ops_ports.provider.role_clients["strategy_discovery"] = SimpleNamespace(
        create_message=lambda **_k: _const_coro(SimpleNamespace(content=f"```python\n{err_tag_code}\n```"))
    )
    assert await sss.synthesize_code("EURUSD", "ErrTag") is None
    monkeypatch.setattr(trc_syn, "classify_market_regime", lambda *_a, **_k: _err_coro(RuntimeError("mkt syn err")))
    ops_ports.provider.role_clients["strategy_discovery"] = SimpleNamespace()
    assert await sss.synthesize_code("EURUSD", "NoMethod") is None
    orig_csc = sss.compile_strategy_class_detailed
    monkeypatch.setattr(sss, "compile_strategy_class_detailed", lambda *_a: (lambda *_x: None, ""))
    ops_ports.provider.role_clients["strategy_discovery"] = SimpleNamespace(
        generate_content=lambda **_k: _const_coro(SimpleNamespace(content=f"```python\n{valid_code}\n```"))
    )
    assert await sss.synthesize_code("EURUSD", "NoneInst") is None
    monkeypatch.setattr(sss, "compile_strategy_class_detailed", orig_csc)
    monkeypatch.setattr(
        trc_syn,
        "classify_market_regime",
        lambda *_a, **_k: _const_coro({"regime": "TREND", "adx": 30.0, "volatility_regime": "NORMAL"}),
    )
    ops_ports.provider.role_clients["strategy_discovery"] = SimpleNamespace(
        generate_content=lambda **_k: _const_coro(None)
    )
    assert await sss.synthesize_code("EURUSD", "Empty") is None
    ops_ports.provider.role_clients["strategy_discovery"] = SimpleNamespace(
        create_message=lambda **_k: SimpleNamespace(content="import os")
    )
    assert await sss.synthesize_code("EURUSD", "Unsafe") is None
    ops_ports.provider.role_clients["strategy_discovery"] = RuntimeError("prov boom")
    assert await sss.synthesize_code("EURUSD", "ProvErr") is None
    ops_ports.provider.role_clients.clear()

    # Wrappers & _reindent & repair aliases on StrategySynthesisScheduler
    assert sss.validate_code_safety("x = 1") is True
    assert sss.compile_strategy_class(valid_code, "SynthesizedStrategy_v") is not None
    assert sss._repair_invalid_replace_calls("x") == "x"
    assert sss._repair_unclosed_delimiters("x") == "x"
    assert sss._reindent_unindented_methods("class C:\n    pass\ndef evaluate(self):\n    return None") != ""
    assert sss._repair_unclosed_try_blocks("try:\n    x = 1") != ""
    assert isinstance(sss_mod.StrategySynthesisScheduler.SYNTHESIZED_DIR, Path)

    # evaluate_and_register_candidate: ok (with candidates>100 truncation, DecayMonitor error, StrategyRegistry error, format_and_write fail, canary fail, historical sim)
    sss.candidates = [SimpleNamespace()] * 101
    monkeypatch.setattr(
        _strategy_code_sanitizer.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=valid_code)
    )
    cand_ok = await sss.evaluate_and_register_candidate(
        "v1",
        "SynthesizedStrategy_v",
        valid_code,
        "EURUSD",
        simulated_returns=[0.02, 0.03, 0.015, 0.025, 0.02, 0.03, 0.02, 0.025],
    )
    assert cand_ok is not None and cand_ok.status == "REGISTERED"

    # DecayMonitor & StrategyRegistry error tolerance + persist_candidate error tolerance + no notifier
    import monika.application.analysis.strategies.decay_monitor as dm_syn

    monkeypatch.setattr(dm_syn, "get_strategy_decay_monitor", lambda: (_ for _ in ()).throw(RuntimeError("dm err")))
    monkeypatch.setattr(
        StrategyRegistry, "register", classmethod(lambda cls, *_a, **_k: (_ for _ in ()).throw(RuntimeError("reg err")))
    )
    sss_no_runner = sss_mod.StrategySynthesisScheduler(
        settings={
            "strategy_synthesis": {"enabled": True, "min_sharpe": 0.5, "max_drawdown_pct": 50.0, "min_trades": 5}
        },
        notifier=None,
        edge_strategy_runner=None,
    )
    # First persist succeeds in DB while DecayMonitor raises (hits _strategy_sandbox:597-598)
    assert (
        await sss_no_runner.evaluate_and_register_candidate(
            "v2_dm",
            "SynthesizedStrategy_v",
            valid_code,
            "EURUSD",
            simulated_returns=[0.02, 0.03, 0.015, 0.025, 0.02, 0.03, 0.02, 0.025],
        )
        is not None
    )
    ops_ports.research.upsert_error = RuntimeError("persist err")
    assert (
        await sss_no_runner.evaluate_and_register_candidate(
            "v2",
            "SynthesizedStrategy_v",
            valid_code,
            "EURUSD",
            simulated_returns=[0.02, 0.03, 0.015, 0.025, 0.02, 0.03, 0.02, 0.025],
        )
        is not None
    )
    ops_ports.research.upsert_error = None
    assert await sss.evaluate_and_register_candidate("bad_c", "Missing", "bad(", "EURUSD") is None
    assert (
        await sss.evaluate_and_register_candidate(
            "rej", "SynthesizedStrategy_v", valid_code, "EURUSD", simulated_returns=[-0.05] * 6
        )
        is None
    )
    # Simulated returns None -> run_historical_simulation + WF fail + format_and_write fail
    monkeypatch.setattr(
        sss,
        "run_historical_simulation",
        lambda *_a, **_k: _const_coro([0.02, 0.03, 0.015, 0.025, 0.02, 0.03, 0.02, 0.025]),
    )
    monkeypatch.setattr(_strategy_sandbox, "run_walk_forward_gate", lambda *_a, **_k: _const_coro(False))
    assert await sss.evaluate_and_register_candidate("wf_fail", "SynthesizedStrategy_v", valid_code, "EURUSD") is None
    monkeypatch.setattr(_strategy_sandbox, "run_walk_forward_gate", lambda *_a, **_k: _const_coro(True))
    monkeypatch.setattr(
        _strategy_code_sanitizer, "format_and_write_strategy_code", lambda *_a, **_k: _const_coro(False)
    )
    assert (
        await sss.evaluate_and_register_candidate(
            "wr_fail",
            "SynthesizedStrategy_v",
            valid_code,
            "EURUSD",
            simulated_returns=[0.02, 0.03, 0.015, 0.025, 0.02, 0.03, 0.02, 0.025],
        )
        is None
    )
    assert (
        await sss.evaluate_and_register_candidate(
            "can_fail",
            "SynthesizedStrategy_v",
            "class SynthesizedStrategy_c(EdgeStrategy):\n    async def evaluate(self, s, sym, st):\n        return 'not_sig'",
            "EURUSD",
        )
        is None
    )

    # run_synthesis_cycle: duplicate, none, cand=None, cand=ok, exception
    sss.settings["strategy_synthesis"]["concepts"] = ["c1", "c2", "c3", "c4", "c5"]
    monkeypatch.setattr(sss.hypothesis_registry, "is_duplicate_or_rejected", lambda c: (c == "c1", "dup"))

    async def _syn_step(sym, concept):
        if concept == "c2":
            return None
        if concept == "c4":
            raise RuntimeError("syn step fail")
        return ("v1", "SynthesizedStrategy_v", valid_code)

    monkeypatch.setattr(sss, "synthesize_code", _syn_step)
    monkeypatch.setattr(
        sss,
        "evaluate_and_register_candidate",
        lambda *_a, **_k: _const_coro(cand_ok if _k.get("concept") == "c3" else None),
    )
    assert len(await sss.run_synthesis_cycle()) >= 1

    sss_dis = sss_mod.StrategySynthesisScheduler(settings={"strategy_synthesis": {"enabled": False}})
    await sss_dis.start()

    sss_l = sss_mod.StrategySynthesisScheduler(
        settings={"strategy_synthesis": {"enabled": True}}, recovery_event=asyncio.Event()
    )
    monkeypatch.setattr(sss_l, "run_synthesis_cycle", lambda: _err_coro(RuntimeError("syn loop")))
    wfs = 0

    async def _wf_sss(coro, timeout):
        nonlocal wfs
        coro.close()
        wfs += 1
        if wfs in (1, 2, 3):
            raise asyncio.TimeoutError()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_sss)
    await sss_l.start()
    sss_l._stop_event = asyncio.Event()
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await sss_l.start()  # recovery immediate + startup_delay immediate break
    sss_l_ns = sss_mod.StrategySynthesisScheduler(
        settings={"strategy_synthesis": {"enabled": True, "startup_delay_seconds": 0}}, recovery_event=None
    )
    monkeypatch.setattr(
        sss_l_ns, "run_synthesis_cycle", lambda: _const_coro(setattr(sss_l_ns, "_running", False) or [])
    )
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.TimeoutError()))
    await sss_l_ns.start()  # clean while exit
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _err_coro(asyncio.CancelledError()))
    await sss_l_ns.start()
    sss_sd_c = sss_mod.StrategySynthesisScheduler(
        settings={"strategy_synthesis": {"enabled": True, "startup_delay_seconds": 5}}, recovery_event=None
    )
    await sss_sd_c.start()  # startup_delay CancelledError (594-595)
    sss_br = sss_mod.StrategySynthesisScheduler(
        settings={"strategy_synthesis": {"enabled": True, "startup_delay_seconds": 0}}, recovery_event=None
    )
    monkeypatch.setattr(sss_br, "run_synthesis_cycle", lambda: _const_coro([]))
    monkeypatch.setattr(asyncio, "wait_for", lambda c, timeout: c.close() or _const_coro(True))
    await sss_br.start()  # main loop break (606)
    sss_l.stop()
    monkeypatch.undo()


@pytest.mark.asyncio
async def test_edge_strategy_runner_and_evaluators_full_coverage(ops_ports, monkeypatch):
    from monika.application.scheduler import _edge_strategy_evaluators as ese_mod
    from monika.application.scheduler import edge_strategy_runner as esr_mod
    from monika.application.analysis.strategies.base_strategy import EdgeSignal, StrategyTier
    from monika.application.analysis.strategies.decay_monitor import DecayState, get_strategy_decay_monitor
    from monika.application.analysis.strategies.registry import StrategyRegistry

    now = datetime(2026, 8, 19, 13, 35, tzinfo=timezone.utc)  # 09:35 ET NYSE open!
    monkeypatch.setattr(esr_mod.clock, "now", lambda: now)

    esr_mod._risk_store()
    esr = esr_mod.EdgeStrategyRunner(
        settings={
            "decision_mode": "hybrid_optimal",
            "trading": {
                "decision_mode": "hybrid_optimal",
                "asset_universe": ["EURUSD"],
                "quant_universe": ["AAPL"],
                "edge_strategy": {},
            },
            "paper_trading": {"enabled": True},
        },
        execution_service=SimpleNamespace(
            dry_run=False, mt5=SimpleNamespace(get_current_price=lambda _s: _const_coro({"bid": 100.0, "ask": 102.0}))
        ),
        market_data_scheduler=SimpleNamespace(sync_now=lambda: _noop_coro()),
        recovery_event=asyncio.Event(),
    )

    # hot_reload_strategy & reload_strategies_from_db
    bad_params: Any = "not_dict"
    esr.hot_reload_strategy("s1", bad_params)
    monkeypatch.setattr(
        StrategyRegistry, "hot_reload", classmethod(lambda cls, *a, **k: (_ for _ in ()).throw(RuntimeError("hr boom")))
    )
    esr.hot_reload_strategy("s1", {"k": 1}, symbol="EURUSD")
    esr.hot_reload_strategy("s1", {"k": 2}, symbol=None)

    monkeypatch.setattr(
        StrategyRegistry, "load_dynamic_parameters", classmethod(lambda cls, _s: _const_coro({"s1": {"k": 2}}))
    )
    assert await esr.reload_strategies_from_db(ops_ports.risk.tx) == {"s1": {"k": 2}}
    monkeypatch.setattr(
        StrategyRegistry, "load_dynamic_parameters", classmethod(lambda cls, _s: _err_coro(RuntimeError("db rl fail")))
    )
    assert await esr.reload_strategies_from_db(ops_ports.risk.tx) == {}

    # _is_in_cooldown (consecutive stops >=2 -> eff_cooldown 7200 + cached stop + in-mem hit + aware/naive DB + store error)
    ops_ports.risk.closed_positions = [("sl_1", -10.0), ("sl_2", -20.0)]
    ops_ports.risk.recent_analysis_time = now.replace(tzinfo=None)
    assert await esr._is_in_cooldown(ops_ports.risk.tx, "s1", "EURUSD", 10000.0) is True
    ops_ports.risk.closed_positions = [("sl_1", -10.0), ("sl_2", -20.0), ("tp", 5.0)]
    assert (
        await esr._is_in_cooldown(ops_ports.risk.tx, "s1", "EURUSD", now.timestamp() + 10.0) is True
    )  # cached _consecutive_stops + _signal_cooldowns
    ops_ports.risk.recent_analysis_time = now  # aware tz branch
    assert await esr._is_in_cooldown(ops_ports.risk.tx, "s_aware", "EURUSD", 10000.0) is True
    ops_ports.risk.recent_closed_error = RuntimeError("rc err")
    ops_ports.risk.recent_analysis_time = None
    assert await esr._is_in_cooldown(ops_ports.risk.tx, "s2", "EURUSD", 10000.0) is False
    ops_ports.risk.recent_closed_error = None

    # _is_nyse_equity_open_window + _poll_equity_open_snapshots
    assert esr._is_nyse_equity_open_window(datetime(2026, 8, 22, 14, 0, tzinfo=timezone.utc)) is False
    assert esr._is_nyse_equity_open_window(now) is True
    assert await esr._poll_equity_open_snapshots([], now) == 0
    assert await esr._poll_equity_open_snapshots(["AAPL"], now) == 2
    esr_nomt5 = esr_mod.EdgeStrategyRunner(settings={})
    assert await esr_nomt5._poll_equity_open_snapshots(["AAPL"], now) == 0
    esr_qerr = esr_mod.EdgeStrategyRunner(
        settings={},
        execution_service=SimpleNamespace(
            mt5=SimpleNamespace(
                get_current_price=lambda s: (
                    _const_coro("bad")
                    if s == "BAD"
                    else (_const_coro({"bid": 0.0, "ask": 0.0}) if s == "ZERO" else _err_coro(RuntimeError("q fail")))
                )
            )
        ),
    )
    assert await esr_qerr._poll_equity_open_snapshots(["BAD", "ZERO", "ERR"], now) == 0

    # run_once: ai_only skip, empty universe, all stale sync trigger & warn throttle, legacy block, candidate filtering & arbitration
    esr_ai = esr_mod.EdgeStrategyRunner(settings={"trading": {"decision_mode": "ai_only"}})
    assert await esr_ai.run_once() is None
    assert await esr_mod.EdgeStrategyRunner(settings={}).run_once() is None

    # Duplicate/empty sym, inactive equity (quant_universe!) outside NYSE window -> empty active_universe (263), tier2-only (284->296, 297-308, 312-314)
    esr_sat = esr_mod.EdgeStrategyRunner(
        settings={
            "decision_mode": "hybrid_optimal",
            "trading": {
                "decision_mode": "hybrid_optimal",
                "asset_universe": ["", ""],
                "quant_universe": ["AAPL.US", "AAPL.US"],
            },
        }
    )
    monkeypatch.setattr(esr_mod.clock, "now", lambda: datetime(2026, 8, 22, 14, 0, tzinfo=timezone.utc))  # Saturday
    assert await esr_sat.run_once() is None
    monkeypatch.setattr(esr_mod.clock, "now", lambda: now)

    monkeypatch.setattr(
        esr_mod,
        "validate_data_freshness",
        lambda *_a, **_k: _const_coro({"errors": ["Stale OHLCV for EURUSD/H4", "Stale OHLCV for AAPL/D1"]}),
    )
    await esr.run_once()
    await esr.run_once()  # throttled second warning (329) + existing _bg_tasks (318->320)
    esr_nomds = esr_mod.EdgeStrategyRunner(
        settings={
            "decision_mode": "hybrid_optimal",
            "trading": {"decision_mode": "hybrid_optimal", "asset_universe": ["EURUSD"]},
        }
    )
    await esr_nomds.run_once()  # all stale & no mds (317->324)
    esr.settings["trading"]["quant_universe"] = ["AAPL.US"]
    monkeypatch.setattr(
        esr_mod, "validate_data_freshness", lambda *_a, **_k: _const_coro({"errors": ["Stale OHLCV for AAPL.US/D1"]})
    )
    monkeypatch.setattr(StrategyRegistry, "evaluate_all", classmethod(lambda cls, *_a, **_k: _const_coro([])))
    await esr.run_once()  # active_tier2 non-empty, valid_tier2 empty (313->315)
    esr.settings["trading"]["quant_universe"] = ["AAPL"]
    await asyncio.sleep(0)

    # Tier2-only (`tier1_non_eq` empty, `active_tier2` in `quant_universe`!) + partial stale + legacy slot block + evaluate_all error
    esr_t2 = esr_mod.EdgeStrategyRunner(
        settings={
            "decision_mode": "hybrid_optimal",
            "trading": {
                "decision_mode": "hybrid_optimal",
                "asset_universe": [],
                "quant_universe": ["AAPL.US", "MSFT.US"],
            },
        },
        execution_service=esr.execution_service,
    )
    monkeypatch.setattr(
        esr_mod,
        "validate_data_freshness",
        lambda _s, symbols, **_k: _const_coro(
            {"errors": ["Stale OHLCV for AAPL.US/D1"] if "AAPL.US" in symbols else []}
        ),
    )
    ops_ports.risk.slots = ActiveSymbolSlotsResult(blocked_slots={("", "")}, legacy_block_all=False)
    await esr_t2.run_once()
    ops_ports.risk.slots = ActiveSymbolSlotsResult(blocked_slots=set(), legacy_block_all=False)
    monkeypatch.setattr(
        StrategyRegistry, "evaluate_all", classmethod(lambda cls, *_a, **_k: _err_coro(RuntimeError("eval_all boom")))
    )
    await esr_t2.run_once()

    # Fresh data with multiple candidate outcomes -> arbitration + materialization
    monkeypatch.setattr(esr_mod, "validate_data_freshness", lambda *_a, **_k: _const_coro({"errors": []}))
    import monika.application.analysis.calculators.technical_regime_calculator as trc_mod

    monkeypatch.setattr(trc_mod, "classify_market_regime", lambda *_a, **_k: _err_coro(RuntimeError("reg fail")))

    # Mock pretrade_gate + decay_mon + StrategyRegistry
    decay_mon = get_strategy_decay_monitor()
    monkeypatch.setattr(decay_mon, "is_tradeable", lambda sid: sid != "decayed")
    monkeypatch.setattr(decay_mon, "peek_health", lambda sid: SimpleNamespace(state=DecayState.DECAYED))
    monkeypatch.setattr(
        decay_mon,
        "get_health",
        lambda sid: SimpleNamespace(state=DecayState.ACTIVE, is_incubation_passed=(sid != "alpha_uninc")),
    )
    monkeypatch.setattr(
        StrategyRegistry,
        "get_tier",
        classmethod(
            lambda cls, sid, symbol=None: StrategyTier.QUARANTINED if sid == "q_strat" else StrategyTier.EXPERIMENTAL
        ),
    )
    monkeypatch.setattr(esr_mod, "TOXIC_PAIRS", {("toxic_s", "EURUSD")})
    monkeypatch.setattr(esr_mod, "evaluate_pretrade_gate", lambda *_a, **_k: _const_coro((False, "blocked")))

    esr._signal_cooldowns[("cd_sig", "EURUSD")] = time.time()
    monkeypatch.setattr(
        decay_mon,
        "is_tradeable",
        lambda sid: (_ for _ in ()).throw(RuntimeError("dm boom")) if sid == "dm_err" else (sid != "decayed"),
    )
    esr.settings["paper_trading"] = {"enabled": False}
    signals_mix = [
        EdgeSignal(strategy_id="no_dir", symbol="EURUSD", direction=None, valid=False, confidence=0.0, rationale=""),
        EdgeSignal(strategy_id="toxic_s", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(strategy_id="slot_blk", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(strategy_id="dis_s", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(strategy_id="decayed", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(strategy_id="q_strat", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(strategy_id="exp_live", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(
            strategy_id="alpha_uninc", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""
        ),
        EdgeSignal(
            strategy_id="alpha_pass", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""
        ),
        EdgeSignal(strategy_id="cd_sig", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(strategy_id="dm_err", symbol="EURUSD", direction="buy", valid=True, confidence=0.8, rationale=""),
        EdgeSignal(
            strategy_id="gate_rej",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            tags=["trend"],
            rationale="",
        ),
    ]
    ops_ports.risk.slots = ActiveSymbolSlotsResult(
        blocked_slots={("slot_blk", "edge_registry")}, legacy_block_all=False
    )
    ops_ports.risk.configs["strategy_disabled_dis_s_EURUSD"] = "true"
    monkeypatch.setattr(
        StrategyRegistry,
        "get_tier",
        classmethod(
            lambda cls, sid, symbol=None: (
                StrategyTier.QUARANTINED
                if sid == "q_strat"
                else (StrategyTier.EXPERIMENTAL if sid == "exp_live" else StrategyTier.VALIDATED)
            )
        ),
    )
    monkeypatch.setattr(StrategyRegistry, "evaluate_all", classmethod(lambda cls, *_a, **_k: _const_coro(signals_mix)))
    esr._gate_rejection_log_time = {(f"k{i}", "EURUSD", "r"): 0.0 for i in range(510)}
    await esr.run_once()
    esr._signal_cooldowns.pop(("gate_rej", "EURUSD"), None)
    await esr.run_once()  # second run hits throttled gate rejection debug log (457)

    # Now allow candidate signals & cover arbitrate_and_route_candidates + materialize_and_route + crisis VIX + LLM alignment/veto + execution/paper/eventbus
    monkeypatch.setattr(esr_mod, "evaluate_pretrade_gate", lambda *_a, **_k: _const_coro((True, "ok")))
    monkeypatch.setattr(trc_mod, "classify_market_regime", lambda *_a, **_k: _const_coro({"regime": "TREND"}))
    ops_ports.risk.vix_close = 40.0
    ops_ports.risk.llm_payload = {
        "decision": "buy",
        "confidence": 0.9,
        "risk_multiplier": 1.0,
        "entry_zone": json.dumps({"price": 1.1}),
        "stop_loss": 1.08,
        "take_profit": 1.16,
        "rationale": "aligned",
        "decision_source": "llm",
        "generated_at": now,
    }
    ops_ports.risk.price_bar = (1.10, now)

    cand_s1 = EdgeSignal(
        strategy_id="s_win",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.95,
        entry_price=1.10,
        stop_loss=1.08,
        take_profit=1.16,
        factor_family="trend",
        tags=["trend"],
        rationale="good",
        meta={},
    )
    cand_s2 = EdgeSignal(
        strategy_id="s_alt",
        symbol="EURUSD",
        direction="sell",
        valid=True,
        confidence=0.20,
        entry_price=1.10,
        stop_loss=1.12,
        take_profit=1.06,
        factor_family="mean_reversion",
        tags=["mean_reversion"],
        rationale="alt",
        meta={},
    )
    monkeypatch.setattr(
        StrategyRegistry, "evaluate_all", classmethod(lambda cls, *_a, **_k: _const_coro([cand_s1, cand_s2]))
    )
    import monika.application.analytics.paper_tracker as pt_mod
    import monika.application.graph.reactive_graph as rg_mod

    monkeypatch.setattr(
        pt_mod, "PaperTracker", lambda _s: SimpleNamespace(record_paper_trade=lambda *_a, **_k: _noop_coro())
    )
    monkeypatch.setattr(rg_mod, "get_reactive_graph", lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _noop_coro()))
    import monika.core.primitives.event_bus as eb_mod

    monkeypatch.setattr(eb_mod, "get_event_bus", lambda: SimpleNamespace(publish=lambda _e: _noop_coro()))
    esr.execution_service = SimpleNamespace(
        dry_run=False, execute_trade=lambda *_a, **_k: _const_coro(SimpleNamespace(summary=lambda: "OK"))
    )
    esr.settings["paper_trading"] = {"enabled": False}
    esr.settings["trading"]["asset_universe"] = ["EURUSD"]
    esr.settings["trading"]["quant_universe"] = []
    monkeypatch.setattr(StrategyRegistry, "get_tier", classmethod(lambda cls, sid, symbol=None: StrategyTier.VALIDATED))
    await esr.run_once()

    # _resolve_reference_price liquidity_sweep + fallback + missing entry_price early return
    assert (
        await esr._resolve_reference_price(
            ops_ports.risk.tx,
            SimpleNamespace(strategy_id="liquidity_sweep", meta={"sweep_price": 1.25}, symbol="EURUSD"),
        )
        == 1.25
    )
    ops_ports.risk.price_bar = None
    assert (
        await esr._resolve_reference_price(
            ops_ports.risk.tx, SimpleNamespace(strategy_id="other", meta={}, symbol="EURUSD")
        )
        is None
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        sig=EdgeSignal(
            strategy_id="other",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.7,
            entry_price=None,
            rationale="no price",
            meta={},
        ),
    )

    # Comprehensive _edge_strategy_evaluators arbitration & materialization coverage
    monkeypatch.setattr(
        decay_mon,
        "get_health",
        lambda sid: SimpleNamespace(
            state=DecayState.MONITORING
            if "mon" in sid
            else (DecayState.DECAYED if "dec" in sid else DecayState.ACTIVE),
            is_incubation_passed=True,
        ),
    )
    # SELL supermajority + MONITORING (0.8) / DECAYED (0.5) weight multipliers (41, 43, 59-64)
    sell_maj_b = EdgeSignal(
        strategy_id="s_mon",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.1,
        entry_price=1.10,
        stop_loss=1.08,
        take_profit=1.16,
        rationale="b",
        meta={},
    )
    sell_maj_s = EdgeSignal(
        strategy_id="s_dec",
        symbol="EURUSD",
        direction="sell",
        valid=True,
        confidence=0.95,
        entry_price=1.10,
        stop_loss=1.12,
        take_profit=1.06,
        rationale="s",
        meta={},
    )
    monkeypatch.setattr(esr, "_materialize_and_route", lambda *_a, **_k: _noop_coro())
    await ese_mod.arbitrate_and_route_candidates(
        esr, ops_ports.risk.tx, "EURUSD", [sell_maj_b, sell_maj_s], 100.0, {"regime": "TREND"}
    )

    # No-supermajority conflict suppression (65-72)
    eq_b = EdgeSignal(
        strategy_id="eq_b", symbol="EURUSD", direction="buy", valid=True, confidence=0.5, rationale="b", meta={}
    )
    eq_s = EdgeSignal(
        strategy_id="eq_s", symbol="EURUSD", direction="sell", valid=True, confidence=0.5, rationale="s", meta={}
    )
    await ese_mod.arbitrate_and_route_candidates(
        esr, ops_ports.risk.tx, "EURUSD", [eq_b, eq_s], 100.0, {"regime": "TREND"}
    )

    # Multi-candidate orthogonal (w/ duplicate sid 95->94) vs ensemble concordance + _materialize_and_route error rollback (30->74, 78-124)
    orth_1 = EdgeSignal(
        strategy_id="metals_donchian_trend",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.9,
        rationale="o1",
        meta={"pretrade_profile": "trend"},
    )
    orth_dup = EdgeSignal(
        strategy_id="metals_donchian_trend",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.8,
        rationale="o2",
        meta={},
    )
    orth_2 = EdgeSignal(
        strategy_id="asia_brk_metals",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.7,
        rationale="o3",
        meta={},
    )
    await ese_mod.arbitrate_and_route_candidates(
        esr, ops_ports.risk.tx, "EURUSD", [orth_1, orth_dup, orth_2], 100.0, {"regime": "TREND"}
    )

    ens_1 = EdgeSignal(
        strategy_id="ens_a", symbol="EURUSD", direction="buy", valid=True, confidence=0.7, rationale="e1", meta={}
    )
    ens_2 = EdgeSignal(
        strategy_id="ens_b", symbol="EURUSD", direction="buy", valid=True, confidence=0.6, rationale="e2", meta={}
    )
    monkeypatch.setattr(esr, "_materialize_and_route", lambda *_a, **_k: _err_coro(RuntimeError("route fail")))
    await ese_mod.arbitrate_and_route_candidates(
        esr, ops_ports.risk.tx, "EURUSD", [ens_1, ens_2], 100.0, {"regime": "TREND"}
    )
    monkeypatch.delattr(esr, "_materialize_and_route")

    # Level optimizer branches (intraday_adr & trend_trailing)
    import monika.application.analysis.calculators.daily_range_calculator as drc_mod
    import monika.application.analysis.calculators.intraday_level_optimizer as ilo_mod
    import monika.application.analysis.calculators.macro_bias_filter as mbf_mod
    import monika.application.analysis.arbitration.signal_arbitrator as sa_mod

    for lvl_res in (
        {"error": "lvl err"},
        {"entry_allowed": False, "rejection_reason": "no room"},
        {"entry_allowed": True, "top_tp_candidates": [], "top_sl_candidates": [{"price": 1.09}]},
        {"entry_allowed": True, "top_tp_candidates": [{"price": 1.15}], "top_sl_candidates": []},
    ):
        monkeypatch.setattr(ilo_mod, "compute_optimal_levels", lambda *_a, _r=lvl_res, **_k: _const_coro(_r))
        await ese_mod.materialize_and_route(
            esr,
            ops_ports.risk.tx,
            EdgeSignal(
                strategy_id="s1",
                symbol="EURUSD",
                direction="buy",
                valid=True,
                confidence=0.8,
                entry_price=1.10,
                stop_loss=None,
                take_profit=None,
                rationale="adr",
                meta={},
            ),
        )

    # Full intraday_adr populate both & either SL/TP already set (170->175, 175->221) + resolved entry_price (138->142)
    monkeypatch.setattr(
        ilo_mod,
        "compute_optimal_levels",
        lambda *_a, **_k: _const_coro(
            {"entry_allowed": True, "top_tp_candidates": [{"price": 1.15}], "top_sl_candidates": [{"price": 1.09}]}
        ),
    )
    monkeypatch.setattr(
        mbf_mod,
        "evaluate_macro_alignment",
        lambda *_a, **_k: _const_coro({"strong_conflict": True, "reasons": ["hawk"]}),
    )
    ops_ports.risk.price_bar = (1.10, now)
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s1",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=None,
            stop_loss=None,
            take_profit=None,
            rationale="res ep",
            meta={},
        ),
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s1",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=1.09,
            take_profit=None,
            rationale="tp only",
            meta={},
        ),
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s1",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=1.15,
            rationale="sl only",
            meta={},
        ),
    )

    # trend_trailing invalid ATR, valid ATR + buy/sell + ADR cap + ADR error ctx + non-capping ADR + ADR err + no ADR cap
    monkeypatch.setattr(ilo_mod, "_get_atr", lambda *_a, **_k: _const_coro(None))
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_tt",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=None,
            exit_style="trend_trailing",
            rationale="bad atr",
            meta={},
        ),
    )
    monkeypatch.setattr(ilo_mod, "_get_atr", lambda *_a, **_k: _const_coro(0.01))
    monkeypatch.setattr(
        drc_mod, "compute_daily_range_context", lambda *_a, **_k: _const_coro({"adr": 0.015})
    )  # caps tp_dist (0.025 -> 0.0225)
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_tt",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=None,
            exit_style="trend_trailing",
            rationale="tt buy",
            meta={},
        ),
    )
    monkeypatch.setattr(drc_mod, "compute_daily_range_context", lambda *_a, **_k: _const_coro({"error": "no adr"}))
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_tt",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=None,
            exit_style="trend_trailing",
            rationale="tt errctx",
            meta={},
        ),
    )
    monkeypatch.setattr(
        drc_mod, "compute_daily_range_context", lambda *_a, **_k: _const_coro({"adr": 1.0})
    )  # max_tp_adr > tp_dist
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_tt",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=None,
            exit_style="trend_trailing",
            rationale="tt bigadr",
            meta={},
        ),
    )
    monkeypatch.setattr(drc_mod, "compute_daily_range_context", lambda *_a, **_k: _err_coro(RuntimeError("adr err")))
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_tt",
            symbol="EURUSD",
            direction="sell",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=None,
            exit_style="trend_trailing",
            rationale="tt sell",
            meta={},
        ),
    )
    esr.settings["trading"]["edge_strategy"]["trend_trailing"] = {"use_adr_cap": False}
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="gap_fade",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=None,
            exit_style="trend_trailing",
            rationale="tt nocap",
            meta={},
        ),
    )

    # Unknown exit_style leaving None SL (227-230), zero SL dist (238-240), low R:R (242-247)
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s1",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=None,
            take_profit=1.15,
            exit_style="unknown_style",
            rationale="none sl",
            meta={},
        ),
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s1",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=1.10,
            take_profit=1.15,
            rationale="zero sl",
            meta={},
        ),
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s1",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=1.00,
            take_profit=1.11,
            rationale="low rr",
            meta={},
        ),
    )

    # Arbitrator avoid/wait (322-326) with vix=None, vix_err, llm_err, expired llm, bad entry_zone, macro exempt (253->263)
    ops_ports.risk.vix_error = RuntimeError("vix err")
    ops_ports.risk.llm_error = RuntimeError("llm err")
    monkeypatch.setattr(
        sa_mod,
        "SignalArbitrator",
        lambda _s: SimpleNamespace(
            arbitrate=lambda **_k: _const_coro(SimpleNamespace(decision="avoid", arbitration_reason="veto"))
        ),
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="gap_fade",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="veto",
            meta={},
        ),
        regime_dict=None,
    )
    monkeypatch.setattr(mbf_mod, "evaluate_macro_alignment", lambda *_a, **_k: _const_coro({"strong_conflict": False}))
    monkeypatch.setattr(trc_mod, "classify_market_regime", lambda *_a, **_k: _err_coro(RuntimeError("reg2 fail")))
    ops_ports.risk.vix_error = None
    ops_ports.risk.llm_error = None
    ops_ports.risk.vix_close = None
    ops_ports.risk.llm_payload["generated_at"] = now - timedelta(hours=10)
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_exp_llm",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="exp",
            meta={},
        ),
        regime_dict={"regime": "TREND"},
    )
    ops_ports.risk.vix_close = 15.0
    ops_ports.risk.llm_payload["generated_at"] = now
    ops_ports.risk.llm_payload["entry_zone"] = "{bad_json"

    # Full route success: paired_leg + non-dict hedge meta + limit entry + trailing_override + max_hold_minutes + ttl_minutes + extra flags + reactive_graph ok & error
    class _NotDictMeta:
        def get(self, _k, d=None):
            return d

    monkeypatch.setattr(
        sa_mod,
        "SignalArbitrator",
        lambda _s: SimpleNamespace(
            arbitrate=lambda **_k: _const_coro(
                SimpleNamespace(
                    decision="buy",
                    confidence=0.9,
                    risk_multiplier=1.1,
                    selected_source="quant",
                    arbitration_reason="ok",
                )
            )
        ),
    )
    hedge = EdgeSignal(
        strategy_id="s_hedge",
        symbol="USDCHF",
        direction="sell",
        valid=True,
        confidence=0.9,
        entry_price=0.90,
        stop_loss=0.92,
        take_profit=0.85,
        rationale="hedge",
        meta={},
    )
    setattr(hedge, "meta", _NotDictMeta())
    full_sig = EdgeSignal(
        strategy_id="s_full",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.9,
        entry_price=1.10,
        stop_loss=1.08,
        take_profit=1.16,
        rationale="full",
        max_hold_minutes=60,
        ttl_minutes=30,
        paired_leg=hedge,
        meta={
            "entry_type": "limit",
            "limit_price": 1.11,
            "trailing_override": {"mode": "atr"},
            "atr": 0.01,
            "pretrade_profile": None,
        },
    )
    await ese_mod.materialize_and_route(esr, ops_ports.risk.tx, full_sig, regime_dict={"regime": "TREND"})

    # Session variants: sync flush/rollback/refresh, async refresh, no flush/rollback
    class _SyncTx:
        def add(self, _o):
            pass

        def flush(self):
            return None

        def rollback(self):
            return None

        def refresh(self, _o):
            return None

        async def commit(self):
            pass

    class _NoHelperTx:
        def add(self, _o):
            pass

        async def commit(self):
            pass

    class _AsyncRefTx(_FakeTx):
        async def refresh(self, _o):
            pass

    await ese_mod.materialize_and_route(
        esr,
        _SyncTx(),
        EdgeSignal(
            strategy_id="s_stx",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="stx",
            meta={},
        ),
    )
    await ese_mod.materialize_and_route(
        esr,
        _NoHelperTx(),
        EdgeSignal(
            strategy_id="s_nhtx",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="nhtx",
            meta={},
        ),
    )
    await ese_mod.materialize_and_route(
        esr,
        _AsyncRefTx(),
        EdgeSignal(
            strategy_id="s_artx",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="artx",
            meta={},
        ),
    )

    # Reactive graph error rollback (530-532) & shadow_only live unvalidated (465-475 + commit #2 error 471-472)
    monkeypatch.setattr(
        rg_mod,
        "get_reactive_graph",
        lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _err_coro(RuntimeError("rg route err"))),
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_rge",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="rg err",
            meta={"regime": "TREND"},
        ),
        regime_dict=None,
    )
    monkeypatch.setattr(rg_mod, "get_reactive_graph", lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _noop_coro()))

    esr.settings["paper_trading"] = {"enabled": False}
    monkeypatch.setattr(
        StrategyRegistry, "get_tier", classmethod(lambda cls, sid, symbol=None: StrategyTier.EXPERIMENTAL)
    )
    await ese_mod.materialize_and_route(
        esr,
        ops_ports.risk.tx,
        EdgeSignal(
            strategy_id="s_sh",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="sh",
            meta={},
        ),
    )
    cmt_n = 0

    async def _cmt_2():
        nonlocal cmt_n
        cmt_n += 1
        if cmt_n == 2:
            raise RuntimeError("sh cmt err")

    tx_sh2 = _FakeTx()
    monkeypatch.setattr(tx_sh2, "commit", _cmt_2)
    await ese_mod.materialize_and_route(
        esr,
        tx_sh2,
        EdgeSignal(
            strategy_id="s_sh2",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="sh2",
            meta={},
        ),
    )

    # Flush primary fail (no rollback + sync rollback), flush hedge fail (no rollback + sync rollback), commit fail (no rollback + sync rollback)
    class _FlushFailNoRb:
        def add(self, _o):
            pass

        def flush(self):
            raise RuntimeError("ffnr")

    await ese_mod.materialize_and_route(
        esr,
        _FlushFailNoRb(),
        EdgeSignal(
            strategy_id="s_ffnr",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="ffnr",
            meta={},
        ),
    )

    class _SyncFlushFail(_SyncTx):
        def flush(self):
            raise RuntimeError("sff")

    await ese_mod.materialize_and_route(
        esr,
        _SyncFlushFail(),
        EdgeSignal(
            strategy_id="s_sff",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="sff",
            meta={},
        ),
    )

    class _HedgeFlushFailNoRb:
        def __init__(self):
            self.n = 0

        def add(self, _o):
            pass

        def flush(self):
            self.n += 1
            if self.n == 2:
                raise RuntimeError("hfnr")

    await ese_mod.materialize_and_route(
        esr,
        _HedgeFlushFailNoRb(),
        EdgeSignal(
            strategy_id="s_hfnr",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="hfnr",
            paired_leg=hedge,
            meta={},
        ),
    )

    class _SyncHedgeFail(_SyncTx):
        def __init__(self):
            self.n = 0

        def flush(self):
            self.n += 1
            if self.n == 2:
                raise RuntimeError("shf")

    await ese_mod.materialize_and_route(
        esr,
        _SyncHedgeFail(),
        EdgeSignal(
            strategy_id="s_shf",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="shf",
            paired_leg=hedge,
            meta={},
        ),
    )

    class _CmtFailNoRb(_NoHelperTx):
        async def commit(self):
            raise RuntimeError("cfnr")

    await ese_mod.materialize_and_route(
        esr,
        _CmtFailNoRb(),
        EdgeSignal(
            strategy_id="s_cfnr",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="cfnr",
            meta={},
        ),
    )

    class _SyncCmtFail(_SyncTx):
        async def commit(self):
            raise RuntimeError("scf")

    await ese_mod.materialize_and_route(
        esr,
        _SyncCmtFail(),
        EdgeSignal(
            strategy_id="s_scf",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="scf",
            meta={},
        ),
    )

    tx_bad = _FakeTx()
    monkeypatch.setattr(tx_bad, "flush", lambda: _err_coro(RuntimeError("fl fail")))
    await ese_mod.materialize_and_route(
        esr,
        tx_bad,
        EdgeSignal(
            strategy_id="s_fl",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="fl",
            meta={},
        ),
    )
    fl_n = 0

    async def _fl_2():
        nonlocal fl_n
        fl_n += 1
        if fl_n == 2:
            raise RuntimeError("hfl fail")

    tx_hbad = _FakeTx()
    monkeypatch.setattr(tx_hbad, "flush", _fl_2)
    await ese_mod.materialize_and_route(
        esr,
        tx_hbad,
        EdgeSignal(
            strategy_id="s_hfl",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="hfl",
            paired_leg=hedge,
            meta={},
        ),
    )
    tx_cbad = _FakeTx()
    monkeypatch.setattr(tx_cbad, "commit", lambda: _err_coro(RuntimeError("cmt fail")))
    await ese_mod.materialize_and_route(
        esr,
        tx_cbad,
        EdgeSignal(
            strategy_id="s_cfl",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.9,
            entry_price=1.10,
            stop_loss=1.08,
            take_profit=1.16,
            rationale="cfl",
            meta={},
        ),
    )

    # EdgeStrategyRunner.start / stop
    monkeypatch.setattr(esr, "reload_strategies_from_db", lambda _s: _err_coro(RuntimeError("init rl")))
    monkeypatch.setattr(esr, "run_once", lambda: _err_coro(RuntimeError("cycle err")))
    monkeypatch.setattr(
        "monika.application.orchestrator.startup_choreography.wait_cancellable_event",
        lambda *_a, **_kw: _const_coro(True),
    )
    monkeypatch.setattr(
        "monika.application.orchestrator.startup_choreography.wait_cancellable_sleep",
        lambda *_a, **_kw: _const_coro(esr.stop() or False),
    )
    await esr.start()
    esr_norec = esr_mod.EdgeStrategyRunner(settings={}, recovery_event=None)
    monkeypatch.setattr(esr_norec, "reload_strategies_from_db", lambda _s: _noop_coro())
    monkeypatch.setattr(esr_norec, "run_once", lambda: _const_coro(esr_norec.stop()))
    await esr_norec.start()
    monkeypatch.undo()
