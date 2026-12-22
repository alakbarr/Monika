"""Comprehensive branch & statement coverage for risk/position/trigger/order scheduler modules (Cluster 3)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from monika.core.container import get_container
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_risk_store_port import (
    ActiveSymbolSlotsResult,
    FlashCrashCandlePoint,
    PositionCacheRefreshSnapshot,
    SchedulerRiskStorePort,
)
from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort
from monika.domain.ports.scheduler_trigger_store_port import SchedulerTriggerStorePort


async def _noop_coro() -> None:
    return None


async def _const_coro(val: Any) -> Any:
    return val


async def _err_coro(exc: Exception) -> Any:
    raise exc


@asynccontextmanager
async def _err_ctx(exc: Exception):
    raise exc
    yield None


class _FakeTx:
    def __init__(self) -> None:
        self.added: list[Any] = []
        self.committed = 0
        self.flushed = 0
        self.commit_error: Optional[Exception] = None

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        if self.commit_error is not None:
            raise self.commit_error
        self.committed += 1

    async def flush(self) -> None:
        self.flushed += 1


class _FakeNotificationPort:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.criticals: list[str] = []
        self.proposals: list[str] = []
        self.info_error: Optional[Exception] = None
        self.warn_error: Optional[Exception] = None
        self.crit_error: Optional[Exception] = None
        self.prop_error: Optional[Exception] = None
        self.kb_error: Optional[Exception] = None
        self.alert_error: Optional[Exception] = None

    @property
    def notifier(self) -> Any:
        return self.create_notifier()

    def create_notifier(self) -> Any:
        parent = self

        class _Notifier:
            async def send_message(self, msg: str, **_kw: Any) -> Any:
                if parent.alert_error is not None:
                    raise parent.alert_error
                parent.infos.append(msg)
                return SimpleNamespace(success=True)

            async def send_proposal(self, msg: str, **_kw: Any) -> Any:
                if parent.prop_error is not None:
                    raise parent.prop_error
                parent.proposals.append(msg)
                return SimpleNamespace(success=True)

        return _Notifier()

    def get_notifier_factory(self) -> Any:
        parent = self

        class _Factory:
            @staticmethod
            def build_trade_proposal_keyboard(aid: str) -> Any:
                if parent.kb_error is not None:
                    raise parent.kb_error
                return f"kb:{aid}"

        return _Factory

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
        if self.crit_error is not None:
            raise self.crit_error
        self.criticals.append(message)
        return SimpleNamespace(success=True)

    async def send_markdown(self, message: str) -> Any:
        self.infos.append(message)
        return SimpleNamespace(success=True)

    async def send_cycle_summary(self, summary: Any) -> Any:
        return SimpleNamespace(success=True)

    async def send_proposal(self, message: str, *, analysis_id: Optional[int] = None) -> Any:
        if self.prop_error is not None:
            raise self.prop_error
        self.proposals.append(message)
        return SimpleNamespace(success=True)


class _FakeModelProvider:
    def __init__(self) -> None:
        self.role_clients: dict[str, Any] = {}

    def resolve_client_for_role(self, task_role: str, settings: Any = None) -> Any:
        res = self.role_clients.get(task_role)
        if isinstance(res, Exception):
            raise res
        return res if res is not None else SimpleNamespace()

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


class _FakeRiskStore:
    def __init__(self) -> None:
        self.tx = _FakeTx()
        self.tx_initialized = True
        self.snapshot = PositionCacheRefreshSnapshot(db_kill_active=False, open_symbols=set(), orphan_symbols=set())
        self.snapshot_error: Optional[Exception] = None
        self.configs: dict[str, str] = {}
        self.prefix_rows: list[tuple[str, Optional[str]]] = []
        self.deleted_keys: list[str] = []
        self.open_positions: list[Any] = []
        self.open_position_symbols: list[str] = []
        self.open_pos_syms_error: Optional[Exception] = None
        self.price_bars: dict[str, tuple[float, Optional[datetime]]] = {}
        self.price_bar_error: Optional[Exception] = None
        self.atr_by_symbol: dict[str, Optional[float]] = {}
        self.atr_error: Optional[Exception] = None
        self.candles_by_key: dict[tuple[str, str], list[FlashCrashCandlePoint]] = {}
        self.audit_records: list[dict[str, Any]] = []
        self.audit_error: Optional[Exception] = None
        self.upsert_error: Optional[Exception] = None
        self.prefix_error: Optional[Exception] = None

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        yield self.tx

    def is_tx_factory_initialized(self) -> bool:
        return self.tx_initialized

    async def fetch_position_cache_snapshot(
        self, *, is_paper: Optional[bool], tx: object
    ) -> PositionCacheRefreshSnapshot:
        if self.snapshot_error is not None:
            raise self.snapshot_error
        return self.snapshot

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        return self.configs.get(key)

    async def upsert_system_config(self, *, key: str, value: str, tx: object, commit: bool = True) -> None:
        if self.upsert_error is not None:
            raise self.upsert_error
        self.configs[key] = value

    async def list_system_configs_by_prefix(self, *, prefix: str, tx: object) -> list[tuple[str, Optional[str]]]:
        if self.prefix_error is not None:
            raise self.prefix_error
        if self.prefix_rows:
            return [r for r in self.prefix_rows if r[0].startswith(prefix)]
        return [(k, v) for k, v in self.configs.items() if k.startswith(prefix)]

    async def delete_system_configs_by_keys(self, *, keys: Any, tx: object, commit: bool = True) -> int:
        removed = 0
        for k in keys:
            self.deleted_keys.append(k)
            if k in self.configs:
                del self.configs[k]
            removed += 1
        return removed

    async def list_open_positions(
        self, *, is_paper: Optional[bool] = None, symbol: Optional[str] = None, tx: object
    ) -> list[Any]:
        res = list(self.open_positions)
        if symbol is not None:
            res = [p for p in res if getattr(p, "symbol", None) == symbol]
        return res

    async def list_open_position_symbols(self, *, tx: object) -> list[str]:
        if self.open_pos_syms_error is not None:
            raise self.open_pos_syms_error
        return list(self.open_position_symbols)

    async def get_latest_price_bar(
        self, *, symbol: str, timeframe: Optional[str] = None, tx: object
    ) -> Optional[tuple[float, Optional[datetime]]]:
        if self.price_bar_error is not None:
            raise self.price_bar_error
        return self.price_bars.get(symbol)

    async def get_latest_atr_h1(self, *, symbol: str, as_of: datetime, tx: object) -> Optional[float]:
        if self.atr_error is not None:
            raise self.atr_error
        return self.atr_by_symbol.get(symbol)

    async def list_recent_candles_since(
        self, *, symbol: str, timeframe: str, since: datetime, tx: object
    ) -> list[FlashCrashCandlePoint]:
        return list(self.candles_by_key.get((symbol, timeframe), []))

    async def record_flash_crash_audit(
        self, *, description: str, payload: Any, correlation_id: str, actor: str, tx: object
    ) -> None:
        if self.audit_error is not None:
            raise self.audit_error
        self.audit_records.append(
            {"description": description, "payload": dict(payload), "correlation_id": correlation_id}
        )

    async def list_recent_closed_positions(self, *, symbol: str, limit: int = 5, tx: object) -> list[tuple[str, float]]:
        return []

    async def get_recent_strategy_analysis_time(
        self, *, symbol: str, strategy_id: str, cutoff: datetime, tx: object
    ) -> Optional[datetime]:
        return None

    async def list_active_symbol_slots(self, *, symbol: str, is_paper: bool, tx: object) -> ActiveSymbolSlotsResult:
        return ActiveSymbolSlotsResult(blocked_slots=set(), legacy_block_all=False)

    async def get_latest_vix_close(self, *, tx: object) -> Optional[float]:
        return None

    async def get_latest_llm_analysis_payload(self, *, symbol: str, tx: object) -> Optional[dict[str, object]]:
        return None

    def build_edge_asset_analysis(self, **kwargs: Any) -> Any:
        return SimpleNamespace(**kwargs)

    def build_trade_trigger(self, **kwargs: Any) -> Any:
        return SimpleNamespace(**kwargs)


class _FakeTradeStore:
    def __init__(self) -> None:
        self.tx = _FakeTx()
        self.advisory_locked = True
        self.kill_values: list[str] = []
        self.positions_by_status: dict[str, list[Any]] = {}
        self.positions_error: Optional[Exception] = None
        self.calendar_events: list[Any] = []
        self.calendar_error: Optional[Exception] = None
        self.activity_logs: list[dict[str, Any]] = []
        self.trading_events: list[dict[str, Any]] = []
        self.emit_error: Optional[Exception] = None
        self.atr_indicator: Optional[float] = None
        self.close_price: Optional[float] = None
        self.ohlcv_bars: dict[str, list[Any]] = {}
        self.trade_plans: dict[tuple[Any, Any], Any] = {}
        self.trade_plan_error: Optional[Exception] = None
        self.paper_trades_by_analysis: dict[int, Any] = {}
        self.initial_stops: dict[int, Optional[float]] = {}
        self.timesfm_forecast: Optional[dict[str, Any]] = None
        self.timesfm_error: Optional[Exception] = None
        self.inflight_orders: list[Any] = []
        self.pos_by_order: dict[Any, Any] = {}
        self.pos_by_ticket: dict[int, Any] = {}
        self.created_positions: list[Any] = []
        self.has_outcome_ids: set[int] = set()
        self.added_outcomes: list[dict[str, Any]] = []
        self.add_outcome_error: Optional[Exception] = None
        self.analyses: dict[int, Any] = {}
        self.open_tx_error: Optional[Exception] = None

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        if self.open_tx_error is not None:
            raise self.open_tx_error
        yield self.tx

    @asynccontextmanager
    async def advisory_lock_on_tx(self, tx: object, key: str):
        yield self.advisory_locked

    async def list_kill_switch_values(self, *, tx: object) -> list[str]:
        return list(self.kill_values)

    async def list_positions_by_status(
        self,
        *,
        statuses: Any,
        is_paper: Optional[bool] = None,
        symbols: Any = None,
        pair_group_id: Optional[str] = None,
        tx: object,
    ) -> list[Any]:
        if self.positions_error is not None:
            raise self.positions_error
        key = ",".join(statuses)
        items = self.positions_by_status.get(key)
        if items is None:
            items = []
            for st in statuses:
                items.extend(self.positions_by_status.get(st, []))
        if pair_group_id is not None:
            items = [p for p in items if getattr(p, "pair_group_id", None) == pair_group_id]
        if symbols is not None:
            sym_set = set(symbols)
            items = [p for p in items if getattr(p, "symbol", None) in sym_set]
        return list(items)

    async def list_upcoming_calendar_events(
        self,
        *,
        impacts: Any,
        window_start: datetime,
        window_end: datetime,
        currencies: Any = None,
        limit: Any = None,
        tx: object,
    ) -> list[Any]:
        if self.calendar_error is not None:
            raise self.calendar_error
        return list(self.calendar_events)

    async def log_activity(
        self, *, category: str, description: str, actor: str, tx: object, commit: bool = False
    ) -> None:
        self.activity_logs.append({"category": category, "description": description, "actor": actor, "commit": commit})

    async def emit_trading_event(
        self, *, event_type: str, payload: Any, correlation_id: str, actor: str, tx: object
    ) -> None:
        if self.emit_error is not None:
            raise self.emit_error
        self.trading_events.append(
            {"event_type": event_type, "payload": dict(payload), "correlation_id": correlation_id}
        )

    async def get_latest_atr_indicator(self, *, symbols: Any, timeframes: Any, tx: object) -> Optional[float]:
        return self.atr_indicator

    async def get_latest_close_price(self, *, symbols: Any, timeframes: Any, tx: object) -> Optional[float]:
        return self.close_price

    async def list_recent_ohlcv_bars(
        self,
        *,
        symbols: Any,
        timeframe: str,
        before_or_at: datetime,
        inclusive: bool = True,
        limit: int = 20,
        tx: object,
    ) -> list[Any]:
        return list(self.ohlcv_bars.get(timeframe, []))

    async def get_latest_trade_plan_with_legs(
        self, *, analysis_id: Optional[int] = None, symbol: Optional[str] = None, statuses: Any = None, tx: object
    ) -> Optional[Any]:
        if self.trade_plan_error is not None:
            raise self.trade_plan_error
        if (analysis_id, symbol) in self.trade_plans:
            return self.trade_plans[(analysis_id, symbol)]
        return self.trade_plans.get((analysis_id, None))

    async def get_open_paper_trade_by_analysis(self, *, analysis_id: int, tx: object) -> Optional[Any]:
        return self.paper_trades_by_analysis.get(analysis_id)

    async def update_position_trailing_override(
        self, *, position_id: int, trailing_override_json: str, tx: object
    ) -> bool:
        for p in self.positions:
            if getattr(p, "id", None) == position_id:
                p.trailing_override_json = trailing_override_json
                return True
        return False

    async def get_initial_stop_for_analysis(self, *, analysis_id: int, tx: object) -> Optional[float]:
        return self.initial_stops.get(analysis_id)

    async def get_timesfm_volatility_forecast(
        self, *, symbol: str, settings: Any, tx: object, timeframe: str = "H1", max_age_hours: float = 8.0
    ) -> Optional[dict[str, object]]:
        if self.timesfm_error is not None:
            raise self.timesfm_error
        return self.timesfm_forecast

    async def list_inflight_live_orders(self, *, tx: object) -> list[Any]:
        return list(self.inflight_orders)

    async def find_position_by_order_or_tickets(self, *, order_id: object, tickets: Any, tx: object) -> Optional[Any]:
        return self.pos_by_order.get(order_id)

    async def find_position_by_ticket(self, *, broker_ticket: int, tx: object) -> Optional[Any]:
        return self.pos_by_ticket.get(broker_ticket)

    async def create_position_record(self, **kwargs: Any) -> Any:
        pos = SimpleNamespace(id=len(self.created_positions) + 100, **kwargs)
        pos.mt5_ticket = kwargs.get("broker_ticket")
        self.created_positions.append(pos)
        return pos

    async def has_trade_outcome_for_position(self, *, position_id: int, tx: object) -> bool:
        return position_id in self.has_outcome_ids

    async def get_asset_analysis_by_id(self, *, analysis_id: int, tx: object) -> Optional[Any]:
        return self.analyses.get(analysis_id)

    async def add_trade_outcome(self, **kwargs: Any) -> None:
        if self.add_outcome_error is not None:
            raise self.add_outcome_error
        self.added_outcomes.append(kwargs)


class _FakeTriggerStore:
    def __init__(self) -> None:
        self.tx = _FakeTx()
        self.pending: list[Any] = []
        self.expired_count = 0
        self.updated_statuses: list[tuple[int, str]] = []
        self.price_bars: dict[str, Any] = {}
        self.price_bar_error: Optional[Exception] = None
        self.indicator_rows: dict[str, Any] = {}
        self.open_positions_by_status: dict[str, list[Any]] = {}
        self.paper_trades_by_status: dict[tuple[int, str], list[Any]] = {}
        self.analyses: dict[int, Any] = {}
        self.analysis_error: Optional[Exception] = None
        self.actionable_before: dict[str, Any] = {}
        self.configs: dict[str, str] = {}
        self.activity_logs: list[dict[str, Any]] = []
        self.trading_events: list[dict[str, Any]] = []
        self.emit_error: Optional[Exception] = None

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        yield self.tx

    async def commit_tx(self, tx: object, *, label: str = "") -> None:
        await self.tx.commit()

    async def expire_stale_triggers(self, *, cutoff_time: datetime, trigger_types: Any, tx: object) -> int:
        return self.expired_count

    async def list_pending_triggers_with_analysis(self, *, tx: object) -> list[Any]:
        return list(self.pending)

    async def update_trigger_status(
        self, *, trigger_id: int, status: str, fired_at: Optional[datetime] = None, tx: object
    ) -> None:
        self.updated_statuses.append((trigger_id, status))

    async def get_asset_analysis_by_id(self, *, analysis_id: int, tx: object) -> Optional[Any]:
        if self.analysis_error is not None:
            raise self.analysis_error
        return self.analyses.get(analysis_id)

    async def get_latest_price_bar(
        self, *, symbols: Any, timeframes: Any = None, before_or_at: Optional[datetime] = None, tx: object
    ) -> Optional[Any]:
        if self.price_bar_error is not None:
            raise self.price_bar_error
        for sym in symbols:
            for tf in timeframes or []:
                k = f"{sym}:{tf}"
                if k in self.price_bars:
                    return self.price_bars[k]
            if sym in self.price_bars:
                return self.price_bars[sym]
        return None

    async def get_latest_indicator_row(
        self, *, symbols: Any, timeframe: str, indicator_name: str, tx: object
    ) -> Optional[Any]:
        for sym in symbols:
            k = f"{sym}:{indicator_name}"
            if k in self.indicator_rows:
                return self.indicator_rows[k]
        return self.indicator_rows.get(indicator_name)

    async def list_open_positions(
        self, *, is_paper: Optional[bool] = None, analysis_id: Optional[int] = None, status: str = "open", tx: object
    ) -> list[Any]:
        return list(self.open_positions_by_status.get(status, []))

    async def list_paper_trades_for_analysis(self, *, analysis_id: int, status: str, tx: object) -> list[Any]:
        return list(self.paper_trades_by_status.get((analysis_id, status), []))

    async def get_latest_actionable_analysis_before(
        self, *, symbol: str, opened_at: Optional[datetime], tx: object
    ) -> Optional[Any]:
        return self.actionable_before.get(symbol)

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        return self.configs.get(key)

    async def upsert_system_config(self, *, key: str, value: str, tx: object, commit: bool = True) -> None:
        self.configs[key] = value

    async def log_activity(
        self, *, category: str, description: str, actor: str, related_id: Optional[int] = None, tx: object
    ) -> None:
        self.activity_logs.append({"category": category, "description": description, "related_id": related_id})

    async def emit_trading_event(
        self, *, event_type: str, payload: Any, correlation_id: str, actor: str, tx: object
    ) -> None:
        if self.emit_error is not None:
            raise self.emit_error
        self.trading_events.append({"event_type": event_type, "correlation_id": correlation_id})


class _FakeBrokerGateway:
    def __init__(self) -> None:
        self.deals: list[Any] = []
        self.deals_by_ticket: dict[int, list[Any]] = {}
        self.deal_error: Optional[Exception] = None
        self.clock = SimpleNamespace()
        self.health = SimpleNamespace()
        self.idempotency = SimpleNamespace()
        self.order_flow = SimpleNamespace()
        self.throttler = SimpleNamespace()

    async def fetch_terminal_deal_history(
        self,
        client: object,
        broker_ticket: Optional[int] = None,
        *,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> list[Any]:
        if self.deal_error is not None:
            raise self.deal_error
        if broker_ticket is not None and broker_ticket in self.deals_by_ticket:
            return list(self.deals_by_ticket[broker_ticket])
        return list(self.deals)

    async def fetch_terminal_order_history(
        self,
        client: object,
        broker_ticket: Optional[int] = None,
        *,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> list[Any]:
        _ = (client, broker_ticket, symbol, date_from, date_to, as_dicts)
        return []

    def is_live_terminal_broker(self, adapter: object) -> bool:
        return True

    def create_heartbeat_manager(self, common_path: str = "", expected_magic: Optional[int] = None) -> object:
        return SimpleNamespace()

    def create_live_broker(self, client: object, *, settings: Any, dry_run: bool = True, service: Any = None) -> Any:
        return SimpleNamespace()

    def create_named_broker(self, name: str, **kwargs: object) -> Any:
        return SimpleNamespace()

    def create_rate_throttler(self, settings: Any) -> Any:
        return SimpleNamespace()

    def create_simulated_broker(self, *, initial_balance: float = 10000.0, atr_slippage_pips: float = 0.5) -> Any:
        return SimpleNamespace()

    def create_terminal_client(self, settings: Any) -> object:
        return SimpleNamespace()

    def resolve_broker(self, settings: Any, *, dry_run: Optional[bool] = None) -> Any:
        return None

    async def discover_broker_universe(
        self,
        client: object,
        *,
        include_equities: bool = False,
        base_watchlist: Any = (),
        max_symbols: int = 60,
    ) -> list[dict[str, Any]]:
        _ = (client, include_equities, base_watchlist, max_symbols)
        return []


@pytest.fixture
def risk_ports(monkeypatch, tmp_path):
    risk_store = _FakeRiskStore()
    trade_store = _FakeTradeStore()
    trigger_store = _FakeTriggerStore()
    notif = _FakeNotificationPort()
    provider = _FakeModelProvider()
    broker_gw = _FakeBrokerGateway()

    assert isinstance(risk_store, SchedulerRiskStorePort)
    assert isinstance(trade_store, SchedulerTradeStorePort)
    assert isinstance(trigger_store, SchedulerTriggerStorePort)
    assert isinstance(notif, NotificationPort)
    assert isinstance(provider, ModelProviderGatewayPort)
    assert isinstance(broker_gw, BrokerGatewayPort)

    container = get_container()
    container.register_instance("scheduler_risk_store", risk_store)
    container.register_instance("scheduler_trade_store", trade_store)
    container.register_instance("scheduler_trigger_store", trigger_store)
    container.register_instance("notification_port", notif)
    container.register_instance("model_provider_port", provider)
    container.register_instance("broker_gateway_port", broker_gw)

    import monika.core.paths as paths_mod
    import monika.domain.execution.order_emulator as emu_mod

    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: tmp_path)
    return SimpleNamespace(
        risk=risk_store,
        trade=trade_store,
        trigger=trigger_store,
        notif=notif,
        provider=provider,
        broker_gw=broker_gw,
        tmp_path=tmp_path,
        emu_mod=emu_mod,
    )


@pytest.mark.asyncio
async def test_position_state_cache_and_supervisor(risk_ports, monkeypatch):
    from monika.application.scheduler import position_state_cache as psc_mod
    from monika.application.scheduler.position_supervisor import PositionSupervisor

    psc_mod.reset_position_state_cache()
    cache = psc_mod.ActivePositionStateCache(ttl_seconds=10.0)
    assert cache.generation == 0
    assert cache.is_positions_fresh(1.0) is False
    assert cache.is_kill_fresh(1.0) is False
    cache.mark_symbol_open("")  # empty normalized -> no increment
    assert cache.generation == 0
    cache.update_snapshot()  # all None branches
    assert cache.generation == 1
    cache.update_snapshot(
        open_symbols={"EURUSD"}, orphan_symbols={"GBPUSD"}, kill_switch_active=False, disk_kill_active=True
    )
    assert cache.disk_kill_active is True
    assert cache.has_any_open_positions is True
    assert cache.open_symbols == {"EURUSD"}
    assert cache.orphan_symbols == {"GBPUSD"}
    assert cache.has_open_position("EURUSD") is True
    assert cache.has_orphan_position("GBPUSD") is True
    assert cache.has_active_or_orphan_position("GBPUSD") is True
    assert cache.is_positions_fresh(1e9) is False

    # ensure_fresh inner double-checked lock & failure
    cache.invalidate()
    risk_ports.risk.snapshot_error = RuntimeError("snap fail")
    await cache.ensure_fresh()
    assert cache.is_fresh() is False

    # Re-entrant double-check lock hit
    cache2 = psc_mod.ActivePositionStateCache(ttl_seconds=100.0)
    calls = 0

    def _stale_then_fresh():
        nonlocal calls
        calls += 1
        if calls == 1:
            return False
        return True

    monkeypatch.setattr(cache2, "is_fresh", _stale_then_fresh)
    monkeypatch.setattr(cache2, "is_kill_fresh", lambda: True)
    await cache2.ensure_fresh()
    assert calls == 2

    c_global1 = psc_mod.get_position_state_cache()
    c_global2 = psc_mod.get_position_state_cache()
    assert c_global1 is c_global2
    psc_mod.reset_position_state_cache()
    psc_mod.reset_position_state_cache()

    # PositionSupervisor full coverage
    sup_none = PositionSupervisor(mt5_client=None)
    await sup_none.poll_once()
    assert await sup_none.get_latest_snapshot() == ([], None, None)

    sup_disconn = PositionSupervisor(mt5_client=SimpleNamespace(is_connected=lambda: _const_coro(False)))
    await sup_disconn.poll_once()

    seen: list[str] = []

    async def _async_eval(pos, acct):
        seen.append(f"async:{len(pos)}")

    def _sync_eval(pos, acct):
        seen.append(f"sync:{acct['eq']}")

    def _sync_coro_eval(pos, acct):
        async def _inner():
            seen.append("awaitable")

        return _inner()

    def _bad_eval(pos, acct):
        raise RuntimeError("eval boom")

    client_ok = SimpleNamespace(
        is_connected=lambda: _const_coro(True),
        get_open_positions=lambda: _const_coro([{"ticket": 1}]),
        get_account_info=lambda: _const_coro({"eq": 500}),
    )
    sup = PositionSupervisor(mt5_client=client_ok, poll_interval_seconds=0.01)
    sup.register_evaluator("a", _async_eval)
    sup.register_evaluator("b", _sync_eval)
    sup.register_evaluator("c", _sync_coro_eval)
    sup.register_evaluator("bad", _bad_eval)
    sup.unregister_evaluator("missing")
    await sup.poll_once()
    assert seen == ["async:1", "sync:500", "awaitable"]
    pos_snap, acct_snap, ts = await sup.get_latest_snapshot()
    assert len(pos_snap) == 1 and acct_snap == {"eq": 500} and ts is not None

    # outer timeout/exception in poll_once
    sup_err = PositionSupervisor(mt5_client=SimpleNamespace(is_connected=lambda: _err_coro(RuntimeError("mt5 down"))))
    await sup_err.poll_once()

    # start with recovery timeout + loop wait_for timeout -> then stop
    ev_rec = asyncio.Event()
    sup_loop = PositionSupervisor(mt5_client=client_ok, poll_interval_seconds=1.0, recovery_event=ev_rec)
    wait_idx = 0

    async def _wait_for_sup(coro, timeout):
        nonlocal wait_idx
        coro.close()
        wait_idx += 1
        if wait_idx == 1:
            raise asyncio.TimeoutError()
        if wait_idx == 2:
            raise asyncio.TimeoutError()
        await sup_loop.stop()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wait_for_sup)
    await sup_loop.start()
    assert sup_loop._running is False

    # start with recovery already resolved (no timeout) + stop cancelling task
    sup_loop2 = PositionSupervisor(mt5_client=client_ok, recovery_event=asyncio.Event())
    wait2 = 0

    async def _wait_for_sup2(coro, timeout):
        nonlocal wait2
        coro.close()
        wait2 += 1
        if wait2 == 1:
            return True
        sup_loop2._running = False
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wait_for_sup2)
    await sup_loop2.start()

    # start with recovery_event=None (110->115)
    sup_no_rec = PositionSupervisor(mt5_client=client_ok, recovery_event=None)

    async def _wf_stop_once(coro, timeout):
        coro.close()
        sup_no_rec._running = False
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_stop_once)
    await sup_no_rec.start()

    async def _hang():
        await asyncio.Future()

    sup_loop2._task = asyncio.create_task(_hang())
    await sup_loop2.stop()
    assert sup_loop2._task.cancelled()


@pytest.mark.asyncio
async def test_position_exit_reviewer_full_coverage(risk_ports, monkeypatch):
    from monika.application.scheduler import position_exit_reviewer as per_mod

    now = datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(per_mod.clock, "now", lambda: now)

    per_mod._risk_store()
    rev = per_mod.PositionExitReviewer(
        settings={
            "trading": {"risk": {"max_position_holding_hours_intraday": 10}, "position_review": {"interval_hours": 4}}
        }
    )

    # _get_last_review_time bad ISO & naive ISO
    risk_ports.risk.configs["position_exit_review_last_1"] = "not-a-dt"
    assert await rev._get_last_review_time(risk_ports.risk.tx, 1) is None
    risk_ports.risk.configs["position_exit_review_last_1"] = now.replace(tzinfo=None).isoformat()
    assert await rev._get_last_review_time(risk_ports.risk.tx, 1) == now

    # _cleanup_stale_review_markers with non-int suffix + stale + zero deleted
    risk_ports.risk.prefix_rows = [
        ("position_exit_review_last_bad", "x"),
        ("position_exit_review_last_99", "y"),
        ("position_exit_review_last_2", "z"),
    ]
    await rev._cleanup_stale_review_markers(risk_ports.risk.tx, {2})
    assert "position_exit_review_last_99" in risk_ports.risk.deleted_keys
    risk_ports.risk.prefix_rows = []
    await rev._cleanup_stale_review_markers(risk_ports.risk.tx, {2})

    # review_open_positions: live position stays protected even when paper mode enabled
    risk_ports.risk.open_positions = [SimpleNamespace(id=1, is_paper=False)]
    assert [r["action"] for r in await rev.review_open_positions()] == ["no_reviewer"]

    # review_open_positions: 1 within interval (skipped), 1 due -> raises caught
    risk_ports.risk.configs["position_exit_review_last_1"] = (now - timedelta(hours=1)).isoformat()
    p_skip = SimpleNamespace(id=1, symbol="EURUSD", is_paper=True)
    p_err = SimpleNamespace(id=2, symbol="GBPUSD", is_paper=True)
    risk_ports.risk.open_positions = [p_skip, p_err]
    monkeypatch.setattr(rev, "_review_single_position", lambda _p: _err_coro(RuntimeError("rev err")))
    assert await rev.review_open_positions() == []

    # Restore real _review_single_position on new instance
    exec_ok = SimpleNamespace(
        mt5_client=SimpleNamespace(
            get_open_positions=lambda: _const_coro(
                [{"ticket": 101, "price_current": 1.15}, SimpleNamespace(ticket=102, price_current=1.18)]
            )
        ),
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": True}),
    )
    pa_stage = SimpleNamespace(run_one=lambda *a, **k: _const_coro({"decision": "sell", "rationale": "Bear"}))
    rev2 = per_mod.PositionExitReviewer(
        settings={
            "paper_trading": {"enabled": True},
            "trading": {
                "risk": {"max_position_holding_hours_intraday": 5},
                "position_review": {
                    "auto_close_on_invalidation": True,
                    "auto_close_min_holding_hours": 1.0,
                    "auto_close_max_loss_pct": 1.0,
                },
            },
        },
        per_asset_stage=pa_stage,
        execution_service=exec_ok,
    )

    # deterministic mechanical modes + non-matching override dict + strategy exit + bad json + no reviewer
    assert (
        await rev2._review_single_position(
            SimpleNamespace(id=1, trailing_override_json=json.dumps({"mode": "equity_sma5_d1"}))
        )
    )["action"] == "skipped_deterministic_exit"
    assert (
        await rev2._review_single_position(
            SimpleNamespace(id=2, trailing_override_json=json.dumps({"exempt_llm_exit_review": True}))
        )
    )["action"] == "skipped_deterministic_exit"
    assert (
        await rev2._review_single_position(
            SimpleNamespace(id=3, trailing_override_json="{bad", source_strategy_id="connors_rsi2_equity")
        )
    )["action"] == "skipped_deterministic_exit"
    rev_no_pa = per_mod.PositionExitReviewer(settings={})
    assert (await rev_no_pa._review_single_position(SimpleNamespace(id=4)))["action"] == "no_reviewer"

    # Extra PositionExitReviewer single-position edge branches (opened_at=None, young hold, jev no classify_json, current_price preset, bar=None/naive/tz-aware/invalid, jev raises, mt5 missing/unmatched/0-price)
    pa_avoid = SimpleNamespace(run_one=lambda *a, **k: _const_coro({"decision": "avoid", "rationale": "Exit"}))
    rev_edge = per_mod.PositionExitReviewer(
        settings={
            "paper_trading": {"enabled": True},
            "trading": {
                "risk": {"max_position_holding_hours_intraday": 24},
                "position_review": {"auto_close_on_invalidation": True, "auto_close_min_holding_hours": 0.0},
            },
        },
        per_asset_stage=pa_avoid,
        execution_service=SimpleNamespace(
            mt5_client=SimpleNamespace(get_open_positions=lambda: _const_coro([{"ticket": 555, "price_current": 0.0}])),
            close_position_by_ticket=lambda *a, **k: _err_coro(RuntimeError("ac fail")),
        ),
    )
    risk_ports.provider.role_clients["decision_exit_prescreen"] = SimpleNamespace()  # lacks classify_json (`164->209`)
    p_none_open = SimpleNamespace(
        id=20,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        sl=1.0,
        tp=1.2,
        opened_at=None,
        mt5_ticket=555,
        current_price=1.12,
        trailing_override_json=json.dumps({"note": "keep"}),
    )
    await rev_edge._review_single_position(p_none_open)  # opened_at=None + current_price preset + current=0 + ac raises

    # current_price preset WITH jev classify_json (`167->181`) + SELL with decision='sell' (`233->235`)
    risk_ports.provider.role_clients["decision_exit_prescreen"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"thesis_still_valid": False})
    )
    rev_edge._per_asset = SimpleNamespace(
        run_one=lambda *a, **k: _const_coro({"decision": "sell", "rationale": "Hold sell"})
    )
    res_sell_hold = await rev_edge._review_single_position(
        SimpleNamespace(
            id=24,
            symbol="EURUSD",
            direction="sell",
            entry_price=1.2,
            sl=1.3,
            tp=1.0,
            opened_at=now,
            mt5_ticket=None,
            current_price=1.18,
        )
    )
    assert res_sell_hold["should_exit"] is False
    rev_edge._per_asset = pa_avoid

    risk_ports.provider.role_clients["decision_exit_prescreen"] = SimpleNamespace(
        classify_json=lambda **_k: _err_coro(RuntimeError("jev fail"))
    )
    risk_ports.risk.price_bars.pop("MISSING", None)
    await rev_edge._review_single_position(
        SimpleNamespace(
            id=21,
            symbol="MISSING",
            direction="buy",
            entry_price=1.1,
            sl=1.0,
            tp=1.2,
            opened_at=now - timedelta(hours=1),
            mt5_ticket=999,
        )
    )  # bar None + unmatched ticket

    risk_ports.risk.price_bars["BARNONE"] = (1.12, None)
    await rev_edge._review_single_position(
        SimpleNamespace(
            id=22, symbol="BARNONE", direction="buy", entry_price=1.1, sl=1.0, tp=1.2, opened_at=now, mt5_ticket=None
        )
    )  # bar_ts None

    risk_ports.risk.price_bars["BARTZ"] = (1.12, datetime.now(timezone.utc))
    rev_edge._execution_service = SimpleNamespace(mt5_client=None)  # no cli
    await rev_edge._review_single_position(
        SimpleNamespace(
            id=23, symbol="BARTZ", direction="sell", entry_price=1.1, sl=1.2, tp=1.0, opened_at=now, mt5_ticket=10
        )
    )

    # Jev prescreen: bar error, stale bar, valid naive bar -> jev keeps
    risk_ports.risk.price_bar_error = RuntimeError("bar err")
    pos_buy = SimpleNamespace(
        id=10,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        sl=1.05,
        tp=1.20,
        opened_at=(now - timedelta(hours=10)).replace(tzinfo=None),
        mt5_ticket=101,
        trailing_override_json="{bad",
    )
    risk_ports.provider.role_clients["decision_exit_prescreen"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"thesis_still_valid": True, "exit_urgency": 1})
    )
    res_auto_close = await rev2._review_single_position(pos_buy)
    assert res_auto_close["should_exit"] is True

    # stale bar (> 7200s) + secondary model fallback + sell exit + close fail dict & exception + auto_close false notification
    risk_ports.risk.price_bar_error = None
    risk_ports.risk.price_bars["EURUSD"] = (
        1.12,
        (datetime.now(timezone.utc) - timedelta(hours=5)).replace(tzinfo=None),
    )
    pa_calls = 0

    async def _pa_fallback(session, symbol, **kw):
        nonlocal pa_calls
        pa_calls += 1
        if pa_calls == 1:
            raise RuntimeError("primary fail")
        return {"decision": "buy", "rationale": "Rev"}

    rev2._per_asset = SimpleNamespace(run_one=_pa_fallback)
    pos_sell = SimpleNamespace(
        id=11,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.20,
        sl=1.25,
        tp=1.10,
        opened_at=datetime.now(timezone.utc) - timedelta(hours=10),
        mt5_ticket=102,
    )
    exec_ok.close_position_by_ticket = lambda *a, **k: _const_coro({"success": False, "error": "rejected"})
    await rev2._review_single_position(pos_sell)

    # Fresh naive bar -> Jev prescreen skips full Stage 2
    import monika.core.primitives.clock as _clk

    risk_ports.risk.price_bars["EURUSD"] = (1.12, _clk.now().replace(tzinfo=None))
    kept = await rev2._review_single_position(pos_buy)
    assert kept == {"position_id": 10, "action": "kept", "reason": "decision_prescreen_intact"}

    # Decision pre-screen port resolution failure -> bypassed, falls through to full review (no crash)
    from unittest.mock import patch as _patch

    with _patch(
        "monika.core.primitives.decision_primitives.build_exit_review_prescreen", side_effect=RuntimeError("no q")
    ):
        bypass = await rev2._review_single_position(pos_buy)
    assert bypass != kept

    # review_open_positions full happy path persisting review time & cleanup
    risk_ports.risk.configs.clear()
    risk_ports.risk.open_positions = [pos_buy]
    rev_full = await rev2.review_open_positions()
    assert len(rev_full) == 1

    # Jev returns valid=False, auto-close disabled -> warning + pnl fail branch + close raises
    risk_ports.provider.role_clients["decision_exit_prescreen"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"thesis_still_valid": False})
    )
    rev2._per_asset = SimpleNamespace(
        run_one=lambda *a, **k: _const_coro({"decision": "avoid", "rationale": "Exit now"})
    )
    exec_ok.mt5_client = SimpleNamespace(get_open_positions=lambda: _err_coro(RuntimeError("pnl err")))
    rev2.settings["trading"]["position_review"]["auto_close_on_invalidation"] = False
    await rev2._review_single_position(pos_buy)

    exec_ok.mt5_client = SimpleNamespace(
        get_open_positions=lambda: _const_coro([{"ticket": 101, "price_current": 1.15}])
    )
    exec_ok.close_position_by_ticket = lambda *a, **k: _err_coro(RuntimeError("close boom"))
    rev2.settings["trading"]["position_review"]["auto_close_on_invalidation"] = True
    await rev2._review_single_position(pos_buy)

    # start / stop loop branches (recovery ok/timeout, CancelledError, exception, poll timeout/Cancelled, normal exit without running)
    ev_r = asyncio.Event()
    rev_loop = per_mod.PositionExitReviewer(settings={}, recovery_event=ev_r)
    step = 0

    async def _wf_rev(coro, timeout):
        nonlocal step
        coro.close()
        step += 1
        if step == 1:
            raise asyncio.TimeoutError()
        if step == 2:
            raise asyncio.TimeoutError()
        rev_loop.stop()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_rev)
    pass_n = 0

    async def _rev_op():
        nonlocal pass_n
        pass_n += 1
        if pass_n == 1:
            return [{"id": 1}]
        if pass_n == 2:
            raise RuntimeError("loop boom")
        raise asyncio.CancelledError()

    monkeypatch.setattr(rev_loop, "review_open_positions", _rev_op)
    await rev_loop.start()
    assert rev_loop._running is False

    # stop-event wait completes cleanly + recovery ok + stop during review finishes while loop cleanly
    rev_loop2 = per_mod.PositionExitReviewer(settings={}, recovery_event=asyncio.Event())

    async def _wf_rev2(coro, timeout):
        coro.close()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_rev2)
    monkeypatch.setattr(rev_loop2, "review_open_positions", lambda: _const_coro([]))
    await rev_loop2.start()

    rev_loop3 = per_mod.PositionExitReviewer(settings={})

    async def _rev_stop_in_body():
        rev_loop3._running = False
        return []

    async def _wf_timeout_once(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_timeout_once)
    monkeypatch.setattr(rev_loop3, "review_open_positions", _rev_stop_in_body)
    await rev_loop3.start()

    rev_loop4 = per_mod.PositionExitReviewer(settings={})
    monkeypatch.setattr(rev_loop4, "review_open_positions", lambda: _err_coro(asyncio.CancelledError()))
    await rev_loop4.start()


@pytest.mark.asyncio
async def test_position_guardian_and_friday_threat_full_coverage(risk_ports, monkeypatch):
    from monika.application.scheduler import position_guardian as pg_mod
    from monika.application.scheduler import position_state_cache as psc_mod

    psc_mod.reset_position_state_cache()
    now = datetime(2026, 8, 21, 20, 30, tzinfo=timezone.utc)  # Friday 20:30 UTC
    monkeypatch.setattr(pg_mod.clock, "now", lambda: now)

    pg_mod._trade_store()

    # Disabled guardian
    g_dis = pg_mod.PositionGuardian(settings={"trading": {"position_guardian": {"enabled": False}}})
    assert await g_dis.check_and_protect() == {"checked": True, "action_taken": False}

    # Kill-switch transition True -> re-checked True (skips duplicate call) -> False
    exec_svc = SimpleNamespace(
        kill_switch=lambda _r: _noop_coro(),
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": True}),
        modify_position_sl_tp=lambda *a, **k: _const_coro({"success": True}),
        get_current_price=lambda _s: _const_coro({"bid": 1.15, "ask": 1.16}),
        get_ticket_lock=lambda _t: asyncio.Lock(),
    )
    g = pg_mod.PositionGuardian(
        settings={
            "trading": {"position_guardian": {"enabled": True, "strategy": "close_before_news"}},
            "scheduler": {"position_guardian_threat_policy": "auto_tighten_sl"},
        },
        execution_service=exec_svc,
    )
    risk_ports.trade.kill_values = ["true"]
    assert (await g.check_and_protect())["kill_switch_active"] is True
    assert (await g.check_and_protect())["kill_switch_active"] is True

    # Empty active positions
    risk_ports.trade.kill_values = []
    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = []
    assert (await g.check_and_protect(emergency=True))["positions_checked"] == 0

    # Fast exit when cache fresh and flat
    assert (await g.check_and_protect(emergency=False))["fast_exit"] is True

    # Rich sweep: orphan retry close ok, paired orphan, tranche scale-out, threat tighten, news protect
    p_orphan_retry = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        status="orphan_pending_close",
        mt5_ticket=10,
        pair_group_id=None,
        direction="buy",
        entry_price=1.1,
        sl=1.0,
        tp=1.2,
        volume=0.1,
    )
    p_pair_orphan = SimpleNamespace(
        id=2,
        symbol="GBPUSD",
        status="open",
        mt5_ticket=11,
        pair_group_id="pair-12345678",
        direction="buy",
        entry_price=1.2,
        sl=1.1,
        tp=1.3,
        volume=0.1,
    )
    p_tranche_runner = SimpleNamespace(
        id=3,
        symbol="XAUUSD",
        status="open",
        mt5_ticket=12,
        pair_group_id="tranche_1",
        direction="buy",
        entry_price=2000.0,
        sl=1990.0,
        tp=2050.0,
        volume=0.1,
        trailing_override_json=json.dumps({"mode": "metals_m15_be65", "exempt_usd_news_close": True}),
    )
    p_bad_ov = SimpleNamespace(
        id=4,
        symbol="EURUSD",
        status="open",
        mt5_ticket=13,
        pair_group_id=None,
        direction="sell",
        entry_price=1.20,
        sl=1.25,
        tp=1.10,
        volume=0.1,
        trailing_override_json="{bad",
    )
    p_other = SimpleNamespace(
        id=5,
        symbol="USDJPY",
        status="open",
        mt5_ticket=14,
        pair_group_id=None,
        direction="buy",
        entry_price=140.0,
        sl=139.0,
        tp=145.0,
        volume=0.1,
    )

    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = [
        p_orphan_retry,
        p_pair_orphan,
        p_tranche_runner,
        p_bad_ov,
        p_other,
    ]
    risk_ports.trade.positions_by_status["closed"] = [SimpleNamespace(pair_group_id="tranche_1", status="closed")]
    risk_ports.trade.calendar_events = [
        SimpleNamespace(
            id=1, event_name="USD NFP", currency="USD", impact="high", event_time=now + timedelta(minutes=10)
        ),
        SimpleNamespace(id=2, event_name="JPY BOJ", currency="JPY", impact="high", event_time=None),
    ]
    risk_ports.provider.role_clients["decision_position_guard"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"sl_threat_level": 3})
    )

    res = await g.check_and_protect(
        emergency=True,
        prefetched_positions=[{"ticket": 14, "price_current": 141.0}, SimpleNamespace(ticket=11, price_current=1.22)],
    )
    assert res["action_taken"] is True

    # Tranche scale-out edge branches: len != 1, no entry_price, no closed_legs, already at BE (sell), get_ticket_lock returns coroutine, notif raises, modify raises
    await g._handle_tranche_scale_out(risk_ports.trade.tx, "tranche_x", [p_tranche_runner, p_pair_orphan])
    await g._handle_tranche_scale_out(risk_ports.trade.tx, "tranche_x", [SimpleNamespace(entry_price=None)])
    await g._handle_tranche_scale_out(risk_ports.trade.tx, "tranche_none", [SimpleNamespace(entry_price=1.0)])
    await g._handle_tranche_scale_out(
        risk_ports.trade.tx, "tranche_1", [SimpleNamespace(entry_price=1.2, sl=1.1, direction="sell", mt5_ticket=20)]
    )
    await g._handle_tranche_scale_out(
        risk_ports.trade.tx, "tranche_1", [SimpleNamespace(entry_price=1.2, sl=1.3, direction="buy", mt5_ticket=20)]
    )

    def _coro_lock(_t):
        return _noop_coro()

    exec_svc.get_ticket_lock = _coro_lock
    risk_ports.notif.info_error = RuntimeError("info err")
    await g._handle_tranche_scale_out(
        risk_ports.trade.tx,
        "tranche_1",
        [SimpleNamespace(symbol="EURUSD", entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=21)],
    )

    exec_svc.get_ticket_lock = lambda _t: (_ for _ in ()).throw(RuntimeError("lock err"))
    exec_svc.modify_position_sl_tp = lambda *a, **k: _err_coro(RuntimeError("mod err"))
    await g._handle_tranche_scale_out(
        risk_ports.trade.tx,
        "tranche_1",
        [SimpleNamespace(symbol="EURUSD", entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=22)],
    )

    # _close_paired_orphan exception + already_acted + close_failed + no_execution_service + alert_only + >500 cache eviction + notif/emit errors
    exec_svc.close_position_by_ticket = lambda *a, **k: _err_coro(RuntimeError("close pair err"))
    await g._close_paired_orphan(risk_ports.trade.tx, p_pair_orphan)
    ev_usd = SimpleNamespace(
        id=1, event_name="USD CPI", currency="USD", impact="high", event_time=now + timedelta(minutes=5)
    )
    assert (await g._protect_position(risk_ports.trade.tx, p_bad_ov, ev_usd, 5.0))["action"] == "already_acted"

    g._alerted_position_events = {(i, "ev") for i in range(505)}
    p_new_close = SimpleNamespace(
        id=50, symbol="EURUSD", mt5_ticket=500, direction="buy", volume=0.1, entry_price=1.1, sl=1.0, tp=1.2
    )
    assert (await g._protect_position(risk_ports.trade.tx, p_new_close, ev_usd, 5.0))["action"] == "close_failed"
    exec_svc.close_position_by_ticket = lambda *a, **k: _const_coro({"success": False})
    assert (await g._protect_position(risk_ports.trade.tx, p_new_close, ev_usd, 5.0))["action"] == "close_failed"
    exec_svc.close_position_by_ticket = lambda *a, **k: _const_coro({"success": True})
    assert (await g._protect_position(risk_ports.trade.tx, p_new_close, ev_usd, 5.0))["action"] == "closed"

    g.execution_service = None
    p_no_exec = SimpleNamespace(
        id=51, symbol="EURUSD", mt5_ticket=501, direction="buy", volume=0.1, entry_price=1.1, sl=1.0, tp=1.2
    )
    assert (await g._protect_position(risk_ports.trade.tx, p_no_exec, ev_usd, 5.0))["action"] == "no_execution_service"

    g.strategy = "alert_only"
    g._alerted_position_events = {(i, "ev") for i in range(505)}
    risk_ports.notif.warn_error = RuntimeError("warn fail")
    risk_ports.trade.emit_error = RuntimeError("emit fail")
    assert (await g._protect_position(risk_ports.trade.tx, p_no_exec, ev_usd, 5.0))["action"] == "alerted"

    # check_and_protect price resolution fallbacks (execution_service.mt5, MarketSnapshotService, bad execution_service.get_current_price)
    g.execution_service = SimpleNamespace(
        mt5=SimpleNamespace(get_current_price=lambda _s: _const_coro({"bid": 1.15, "ask": 1.16}))
    )
    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = [
        SimpleNamespace(
            id=60,
            symbol="EURUSD",
            status="open",
            mt5_ticket=60,
            pair_group_id=None,
            direction="buy",
            entry_price=1.1,
            sl=1.0,
            tp=1.2,
            volume=0.1,
        )
    ]
    risk_ports.trade.calendar_events = []
    risk_ports.provider.role_clients["decision_position_guard"] = SimpleNamespace(
        classify_json=lambda **_k: _err_coro(RuntimeError("jev boom"))
    )
    await g.check_and_protect(emergency=True)

    # Bad get_current_price & MarketSnapshotService fallback
    import monika.application.services.market_snapshot_service as mss_mod

    g.execution_service = SimpleNamespace(get_current_price=lambda _s: _err_coro(RuntimeError("px err")))
    monkeypatch.setattr(
        mss_mod.MarketSnapshotService,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(get_snapshot=lambda _s: SimpleNamespace(close=1.14))),
    )
    await g.check_and_protect(emergency=True)

    g.execution_service = SimpleNamespace(
        mt5=SimpleNamespace(get_current_price=lambda _s: _err_coro(RuntimeError("mt5 px err")))
    )
    monkeypatch.setattr(
        mss_mod.MarketSnapshotService,
        "get_instance",
        classmethod(
            lambda cls: SimpleNamespace(get_snapshot=lambda _s: (_ for _ in ()).throw(RuntimeError("mss err")))
        ),
    )
    await g.check_and_protect(emergency=True)

    # _guardian_threat_friday: check_friday_close_protection all branches
    monkeypatch.setattr(pg_mod.clock, "now", lambda: datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc))  # Wed
    assert await g.check_friday_close_protection() == {"skipped": True}

    monkeypatch.setattr(pg_mod.clock, "now", lambda: now)  # Friday 20:30
    g_fri = pg_mod.PositionGuardian(
        settings={
            "paper_trading": {"enabled": True},
            "trading": {"weekend_management": {"strategy": "close_if_profitable", "auto_close_friday_positions": True}},
        },
        execution_service=SimpleNamespace(
            close_position_by_ticket=lambda t, **k: (
                _err_coro(RuntimeError("boom")) if t == 702 else _const_coro({"success": True})
            )
        ),
    )
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(symbol="EURUSD", is_paper=False, mt5_ticket=700),
        SimpleNamespace(symbol="BTCUSD", is_paper=True, mt5_ticket=701),
        SimpleNamespace(
            symbol="GBPUSD",
            is_paper=True,
            mt5_ticket=702,
            trailing_override_json=json.dumps({"exempt_friday_close": True}),
        ),
        SimpleNamespace(
            symbol="USDJPY",
            is_paper=True,
            mt5_ticket=703,
            trailing_override_json=json.dumps({"friday_close_utc": "20:45"}),
        ),
    ]
    # Unconditional live protection: live EURUSD #700 remains guarded even when paper_trading.enabled=True
    assert (await g_fri.check_friday_close_protection())["positions_at_risk"] == 1

    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(
            symbol="EURUSD",
            is_paper=True,
            mt5_ticket=701,
            direction="buy",
            volume=0.1,
            entry_price=1.1,
            sl=1.0,
            unrealized_pnl=-5.0,
            trailing_override_json="{bad",
        ),
        SimpleNamespace(
            symbol="GBPUSD",
            is_paper=True,
            mt5_ticket=702,
            direction="buy",
            volume=0.1,
            entry_price=1.2,
            sl=1.1,
            unrealized_pnl=10.0,
        ),
        SimpleNamespace(
            symbol="USDJPY",
            is_paper=True,
            mt5_ticket=703,
            direction="sell",
            volume=0.1,
            entry_price=140.0,
            sl=141.0,
            pnl=15.0,
        ),
        SimpleNamespace(
            symbol="AUDUSD",
            is_paper=True,
            mt5_ticket=None,
            direction="buy",
            volume=0.1,
            entry_price=0.7,
            sl=0.6,
            pnl=5.0,
        ),
    ]
    risk_ports.notif.info_error = RuntimeError("fri info err")
    fri_res = await g_fri.check_friday_close_protection()
    assert fri_res["auto_closed"] == 1 and len(fri_res["close_errors"]) == 2

    g_fri_alert = pg_mod.PositionGuardian(
        settings={"paper_trading": {"enabled": True}, "trading": {"weekend_management": {"strategy": "alert_only"}}}
    )
    risk_ports.notif.crit_error = RuntimeError("crit err")
    assert (await g_fri_alert.check_friday_close_protection()) == {"positions_alerted": 4}

    # on_tick branches
    g.enabled = False
    await g.on_tick(SimpleNamespace(symbol="EURUSD"))
    g.enabled = True
    g.recovery_event = asyncio.Event()
    await g.on_tick(SimpleNamespace(symbol="EURUSD"))
    g.recovery_event.set()
    await g.on_tick(SimpleNamespace(symbol=""))

    # fresh state cache + disk kill -> liquidates once, throttled on 2nd tick within 1s
    g._kill_switch_triggered = False
    killed_msgs: list[str] = []
    g.execution_service = SimpleNamespace(
        kill_switch=lambda r: _const_coro(killed_msgs.append(r)),
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": True}),
        modify_position_sl_tp=lambda *a, **k: _const_coro({"success": True}),
    )
    (risk_ports.tmp_path / "kill_switch.flag").write_text("1", encoding="utf-8")
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now))
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=0.2)))
    assert len(killed_msgs) == 1
    (risk_ports.tmp_path / "kill_switch.flag").unlink()

    # stale cache -> ensure_fresh -> kill switch active in DB
    g.state_cache.invalidate()
    g._kill_switch_triggered = False
    risk_ports.risk.snapshot = PositionCacheRefreshSnapshot(
        db_kill_active=True, open_symbols=set(), orphan_symbols=set()
    )
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=2)))
    assert g._kill_switch_triggered is True

    # stale cache -> ensure_fresh fails -> fallback DB query -> no positions -> mark_symbol_closed
    g.state_cache.invalidate()
    risk_ports.risk.snapshot_error = RuntimeError("cache fail")
    risk_ports.trade.kill_values = ["true"]
    g._kill_switch_triggered = False
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=4)))
    assert g._kill_switch_triggered is True

    risk_ports.trade.kill_values = []
    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = []
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=6)))

    # orphan_pending_close retry on tick (>500 pruning, retries>=3, success)
    g._orphan_retries = {i: (1, 0.0) for i in range(505)}
    g._orphan_retries[900] = (3, 0.0)
    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = [
        SimpleNamespace(symbol="EURUSD", status="orphan_pending_close", mt5_ticket=900),
        SimpleNamespace(symbol="EURUSD", status="orphan_pending_close", mt5_ticket=901),
    ]
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=8)))

    # on_tick DB error branch & cache-fresh no-orphan skip
    risk_ports.trade.open_tx_error = RuntimeError("tick db fail")
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=10)))
    risk_ports.trade.open_tx_error = None

    g.state_cache.update_snapshot(
        open_symbols={"EURUSD"}, orphan_symbols=set(), kill_switch_active=False, disk_kill_active=False
    )
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=12)))

    g.state_cache.invalidate()
    risk_ports.risk.snapshot_error = None
    risk_ports.risk.snapshot = PositionCacheRefreshSnapshot(
        db_kill_active=False, open_symbols={"EURUSD"}, orphan_symbols=set()
    )
    await g.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=14)))

    # evaluate_position_threat_with_decision_model & handle_threat_policy direct edge cases
    risk_ports.provider.role_clients["decision_position_guard"] = SimpleNamespace()  # missing classify_json
    assert await g.evaluate_position_threat_with_decision_model(p_bad_ov) == {}

    actions: list[Any] = []
    await g._handle_threat_policy(SimpleNamespace(entry_price=0.0, direction="buy"), 1.2, "auto_tighten_sl", actions)
    await g._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.1, direction="buy", mt5_ticket=1, symbol="EURUSD"),
        1.0,
        "auto_tighten_sl",
        actions,
    )  # cannot tighten in loss
    g.execution_service = SimpleNamespace(modify_position_sl_tp=lambda *a, **k: _err_coro(RuntimeError("exec sl err")))
    await g._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "auto_tighten_sl",
        actions,
    )
    g.execution_service = None
    g.mt5 = SimpleNamespace(modify_position=lambda *a, **k: _const_coro({"success": True}))
    await g._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "auto_tighten_sl",
        actions,
    )
    g.mt5 = SimpleNamespace(modify_position=lambda *a, **k: _err_coro(RuntimeError("mt5 mod err")))
    await g._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "auto_tighten_sl",
        actions,
    )
    g.mt5 = None
    await g._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "auto_tighten_sl",
        actions,
    )

    # Extra PositionGuardian & _guardian_threat_friday remaining branch sweep
    g_extra = pg_mod.PositionGuardian(
        settings={
            "trading": {"position_guardian": {"enabled": True, "strategy": "alert_only"}},
            "scheduler": {"position_guardian_threat_policy": "ignore"},
        },
        execution_service=None,
    )
    # fast-exit NOT taken because state_cache fresh & has_any_open_positions=True + kill_switch with execution_service=None
    g_extra.state_cache.update_snapshot(open_symbols={"EURUSD"}, kill_switch_active=False)
    risk_ports.trade.kill_values = ["true"]
    assert (await g_extra.check_and_protect(emergency=False))["kill_switch_active"] is True

    risk_ports.trade.kill_values = []
    # orphan_pending_close with execution_service=None, paired group len==2, other json mode, non-matching news currency, non-dict trailing json
    p_orp_noexec = SimpleNamespace(
        id=80,
        symbol="EURUSD",
        status="orphan_pending_close",
        mt5_ticket=80,
        pair_group_id=None,
        direction="buy",
        entry_price=1.1,
        sl=1.0,
        tp=1.2,
        volume=0.1,
    )
    p_pr1 = SimpleNamespace(
        id=81,
        symbol="EURUSD",
        status="open",
        mt5_ticket=81,
        pair_group_id="pair2",
        direction="buy",
        entry_price=1.1,
        sl=1.0,
        tp=1.2,
        volume=0.1,
    )
    p_pr2 = SimpleNamespace(
        id=82,
        symbol="GBPUSD",
        status="open",
        mt5_ticket=82,
        pair_group_id="pair2",
        direction="sell",
        entry_price=1.2,
        sl=1.3,
        tp=1.1,
        volume=0.1,
        trailing_override_json=json.dumps({"other": 1}),
    )
    p_non_dict_ov = SimpleNamespace(
        id=83,
        symbol="EURUSD",
        status="open",
        mt5_ticket=83,
        pair_group_id=None,
        direction="buy",
        entry_price=1.1,
        sl=1.0,
        tp=1.2,
        volume=0.1,
        trailing_override_json=json.dumps([1, 2]),
    )
    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = [p_orp_noexec, p_pr1, p_pr2, p_non_dict_ov]
    risk_ports.trade.calendar_events = [
        SimpleNamespace(
            id=9, event_name="JPY Tankan", currency="JPY", impact="high", event_time=now + timedelta(minutes=10)
        )
    ]
    monkeypatch.setattr(
        mss_mod.MarketSnapshotService,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(get_snapshot=lambda _s: None)),
    )
    monkeypatch.setattr(
        g_extra, "evaluate_position_threat_with_decision_model", lambda *_a, **_k: _const_coro({"sl_threat_level": 4})
    )
    await g_extra.check_and_protect(emergency=True)  # cur_px=None & threat_policy=ignore

    # get_current_price non-dict return, mt5.get_current_price non-dict return, orphan close returns False, evaluate_position_threat raises directly
    g_extra.execution_service = SimpleNamespace(
        get_current_price=lambda _s: _const_coro(None),
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": False}),
    )
    monkeypatch.setattr(
        g_extra,
        "evaluate_position_threat_with_decision_model",
        lambda *_a, **_k: _err_coro(RuntimeError("threat direct boom")),
    )
    await g_extra.check_and_protect(emergency=True)

    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = [p_non_dict_ov]
    g_extra.execution_service = SimpleNamespace(mt5=SimpleNamespace(get_current_price=lambda _s: _const_coro(None)))
    await g_extra.check_and_protect(emergency=True)

    g_extra.execution_service = SimpleNamespace()  # neither get_current_price nor mt5 (`247->256`)
    await g_extra.check_and_protect(emergency=True)

    await g_extra._close_paired_orphan(risk_ports.trade.tx, SimpleNamespace(symbol="EURUSD", mt5_ticket=None))
    g_extra.execution_service = SimpleNamespace(
        modify_position_sl_tp=lambda *a, **k: _const_coro({"success": False}), get_ticket_lock=lambda _t: "not_async_cm"
    )
    await g_extra._handle_tranche_scale_out(
        risk_ports.trade.tx,
        "tranche_1",
        [SimpleNamespace(symbol="EURUSD", entry_price=1.2, sl=None, direction="buy", mt5_ticket=91)],
    )
    g_extra.execution_service = SimpleNamespace(modify_position_sl_tp=lambda *a, **k: _const_coro({"success": True}))
    await g_extra._handle_tranche_scale_out(
        risk_ports.trade.tx,
        "tranche_1",
        [SimpleNamespace(symbol="EURUSD", entry_price=1.2, sl=None, direction="buy", mt5_ticket=92)],
    )
    await g_extra._protect_position(
        risk_ports.trade.tx,
        p_non_dict_ov,
        SimpleNamespace(id=99, event_name="AlertSmall", currency="EUR", impact="high", event_time=now),
        5.0,
    )  # len<=500

    # _guardian_threat_friday remaining lines: non-dict ov & passed cutoff in Friday; on_tick kill/orphan/no-exec edges; handle_threat_policy fail dict
    monkeypatch.setattr(pg_mod.clock, "now", lambda: datetime(2026, 8, 21, 20, 30, tzinfo=timezone.utc))
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(
            symbol="EURUSD",
            is_paper=True,
            mt5_ticket=1,
            direction="buy",
            volume=0.1,
            entry_price=1.1,
            sl=1.0,
            unrealized_pnl=5.0,
            trailing_override_json=json.dumps([1]),
        ),
        SimpleNamespace(
            symbol="GBPUSD",
            is_paper=True,
            mt5_ticket=2,
            direction="buy",
            volume=0.1,
            entry_price=1.2,
            sl=1.1,
            unrealized_pnl=5.0,
            trailing_override_json=json.dumps({"friday_close_utc": "20:00"}),
        ),
    ]
    await g_fri_alert.check_friday_close_protection()

    delattr(g_extra, "_orphan_retries")
    getattr(g_extra, "_last_tick_check", {}).clear()
    g_extra.execution_service = None
    # fresh disk kill with _kill_switch_triggered=True and execution_service=None + non-killed tick with fresh orphan
    (risk_ports.tmp_path / "kill_switch.flag").write_text("1", encoding="utf-8")
    g_extra._kill_switch_triggered = False
    await g_extra.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now))  # triggers kill without exec_svc
    await g_extra.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=2))
    )  # already triggered -> 189->196
    (risk_ports.tmp_path / "kill_switch.flag").unlink()

    g_extra.state_cache.update_snapshot(
        open_symbols={"EURUSD"}, orphan_symbols={"EURUSD"}, kill_switch_active=False, disk_kill_active=False
    )
    risk_ports.trade.positions_by_status["open,orphan_pending_close"] = [
        SimpleNamespace(symbol="EURUSD", status="open", mt5_ticket=1),
        SimpleNamespace(symbol="EURUSD", status="orphan_pending_close", mt5_ticket=2),
    ]
    await g_extra.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=4))
    )  # no exec_svc orphan skip -> creates _orphan_retries

    g_extra.execution_service = SimpleNamespace(
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": False})
    )
    await g_extra.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=6)))  # close returns False

    # ensure_fresh kill paths (already triggered / with exec / without exec / orphan present)
    g_extra.execution_service = None
    g_extra.state_cache.invalidate()
    risk_ports.risk.snapshot_error = None
    risk_ports.risk.snapshot = PositionCacheRefreshSnapshot(
        db_kill_active=True, open_symbols=set(), orphan_symbols=set()
    )
    g_extra._kill_switch_triggered = True
    await g_extra.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=8)))  # 207->216
    g_extra._kill_switch_triggered = False
    g_extra.state_cache.invalidate()
    await g_extra.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=10))
    )  # 212->216 (execution_service=None)

    g_extra.state_cache.invalidate()
    g_extra._kill_switch_triggered = False
    g_extra.execution_service = SimpleNamespace(kill_switch=lambda _r: _noop_coro())
    await g_extra.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=11))
    )  # 212->213 (execution_service truthy)
    g_extra.execution_service = None

    g_extra.state_cache.invalidate()
    risk_ports.risk.snapshot = PositionCacheRefreshSnapshot(
        db_kill_active=False, open_symbols={"EURUSD"}, orphan_symbols={"EURUSD"}
    )
    await g_extra.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=12)))  # 218->221

    # DB kill_active when _kill_switch_triggered=True (`225->234`) and False with execution_service=None (`230->234`)
    g_extra.state_cache.invalidate()
    risk_ports.risk.snapshot_error = RuntimeError("fail")
    risk_ports.trade.kill_values = ["true"]
    g_extra._kill_switch_triggered = True
    await g_extra.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=14)))  # 225->234
    g_extra._kill_switch_triggered = False
    await g_extra.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=16)))  # 230->234

    # handle_threat_policy returning success=False / no modify_position / unknown policy
    g_extra.execution_service = SimpleNamespace(modify_position_sl_tp=lambda *a, **k: _const_coro({"success": False}))
    await g_extra._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "auto_tighten_sl",
        actions,
    )
    g_extra.execution_service = None
    g_extra.mt5 = SimpleNamespace(modify_position=lambda *a, **k: _const_coro({"success": False}))
    await g_extra._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "auto_tighten_sl",
        actions,
    )
    g_extra.mt5 = None
    await g_extra._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "auto_tighten_sl",
        actions,
    )
    await g_extra._handle_threat_policy(
        SimpleNamespace(entry_price=1.2, sl=1.3, direction="sell", mt5_ticket=1, symbol="EURUSD"),
        1.1,
        "other_policy",
        actions,
    )


@pytest.mark.asyncio
async def test_trailing_stop_manager_and_evaluators_full_coverage(risk_ports, monkeypatch):
    from monika.application.scheduler import position_state_cache as psc_mod
    from monika.application.scheduler import trailing_stop_manager as tsm_mod

    psc_mod.reset_position_state_cache()
    now = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)
    tsm_mod._trade_store()

    # Disabled & kill-switch skip
    tsm_dis = tsm_mod.TrailingStopManager(settings={"trading": {"trailing_stop": {"enabled": False}}})
    assert (await tsm_dis.run_once())["skipped"] is True

    exec_svc = SimpleNamespace(
        dry_run=False,
        mt5=SimpleNamespace(get_open_positions=lambda: _const_coro([{"ticket": 10, "price_current": 1.15}])),
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": True}),
        modify_position_sl_tp=lambda *a, **k: _const_coro({"success": True}),
        get_ticket_lock=lambda _t: asyncio.Lock(),
    )
    tsm = tsm_mod.TrailingStopManager(
        settings={"paper_trading": {"enabled": False}, "trading": {"trailing_stop": {"enabled": True}}},
        execution_service=exec_svc,
    )
    risk_ports.trade.kill_values = ["true"]
    assert (await tsm.run_once())["reason"] == "kill_switch_active"

    # Empty positions
    risk_ports.trade.kill_values = []
    assert await tsm.run_once(prefetched_positions=[]) == {"positions_checked": 0}

    # Weekend forex block allows crypto & skips pair non-tranche
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: datetime(2026, 8, 22, 12, 0, tzinfo=timezone.utc))  # Saturday
    risk_ports.trade.atr_indicator = 100.0
    p_fx = SimpleNamespace(symbol="EURUSD", is_paper=False, mt5_ticket=1, entry_price=1.1, sl=1.0, pair_group_id=None)
    p_pair = SimpleNamespace(
        symbol="BTCUSD", is_paper=False, mt5_ticket=2, entry_price=50000, sl=49000, pair_group_id="pair_1"
    )
    p_btc = SimpleNamespace(
        symbol="BTCUSD",
        is_paper=False,
        mt5_ticket=3,
        entry_price=50000,
        sl=49000,
        tp=55000,
        direction="buy",
        pair_group_id="tranche_1",
        opened_at=now - timedelta(hours=2),
        analysis_id=1,
    )
    risk_ports.trade.close_price = 52000.0
    res_sat = await tsm.run_once(prefetched_positions=[p_fx, p_pair, p_btc])
    assert res_sat["positions_checked"] == 3 and len(res_sat["adjustments"]) == 1

    # Restore Wednesday weekday for DB fetch run_once & check_position variants
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)
    p_btc2 = SimpleNamespace(
        symbol="BTCUSD",
        is_paper=False,
        mt5_ticket=30,
        entry_price=50000,
        sl=49000,
        tp=55000,
        direction="buy",
        pair_group_id=None,
        opened_at=now - timedelta(hours=2),
        analysis_id=1,
    )
    p_no_atr = SimpleNamespace(
        symbol="NOATR",
        is_paper=False,
        mt5_ticket=31,
        entry_price=1.1,
        sl=1.0,
        direction="buy",
        pair_group_id=None,
        opened_at=now - timedelta(hours=2),
    )
    risk_ports.trade.positions_by_status["open"] = [p_btc, p_btc2, p_no_atr]
    orig_get_atr = risk_ports.trade.get_latest_atr_indicator
    monkeypatch.setattr(
        risk_ports.trade,
        "get_latest_atr_indicator",
        lambda *, symbols, timeframes, tx: _const_coro(None if "NOATR" in symbols else 100.0),
    )
    res_db = await tsm.run_once()
    assert res_db["positions_checked"] == 3
    monkeypatch.setattr(risk_ports.trade, "get_latest_atr_indicator", orig_get_atr)

    # _close_position_with_paper_sync branches (exec fails/raises, paper sync valid & invalid stop, missing paper trade, live no exec, live commit, naive clock)
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now.replace(tzinfo=None))
    p_paper = SimpleNamespace(symbol="EURUSD", is_paper=True, mt5_ticket=9, analysis_id=77, status="open")
    risk_ports.trade.paper_trades_by_analysis[77] = SimpleNamespace(
        direction="buy", entry_price=1.10, stop_loss=1.09, initial_stop_loss=None, risk_pct=1.0, initial_risk_pct=None
    )
    assert (
        await tsm._close_position_with_paper_sync(
            risk_ports.trade.tx, p_paper, requested_by="t", reason="r", exit_price=1.12
        )
        is True
    )
    assert risk_ports.trade.paper_trades_by_analysis[77].accounting_status == "ok"

    # paper trade missing (`200->219`) & live position without exec_svc (`184->187`)
    assert (
        await tsm._close_position_with_paper_sync(
            risk_ports.trade.tx,
            SimpleNamespace(symbol="EURUSD", is_paper=True, mt5_ticket=9, analysis_id=9999, status="open"),
            requested_by="t",
            reason="r",
            exit_price=1.12,
        )
        is True
    )
    tsm.execution_service = None
    assert (
        await tsm._close_position_with_paper_sync(
            risk_ports.trade.tx,
            SimpleNamespace(symbol="EURUSD", is_paper=False, mt5_ticket=None, status="open"),
            requested_by="t",
            reason="r",
            exit_price=1.12,
        )
        is False
    )
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)

    # invalid stop distance -> invalid_initial_stop
    risk_ports.trade.paper_trades_by_analysis[78] = SimpleNamespace(
        direction="sell", entry_price=1.10, stop_loss=1.05, initial_stop_loss=None, risk_pct=1.0, initial_risk_pct=None
    )
    p_paper2 = SimpleNamespace(symbol="EURUSD", is_paper=True, mt5_ticket=None, analysis_id=78, status="open")
    tsm.execution_service = None
    assert (
        await tsm._close_position_with_paper_sync(
            risk_ports.trade.tx, p_paper2, requested_by="t", reason="r", exit_price=1.08
        )
        is True
    )
    assert risk_ports.trade.paper_trades_by_analysis[78].accounting_status == "invalid_initial_stop"

    # exec raises
    tsm.execution_service = SimpleNamespace(
        close_position_by_ticket=lambda *a, **k: _err_coro(RuntimeError("close boom"))
    )
    assert (
        await tsm._close_position_with_paper_sync(
            risk_ports.trade.tx, p_paper, requested_by="t", reason="r", exit_price=1.1
        )
        is False
    )

    # live commit path
    tsm.execution_service = exec_svc
    p_live = SimpleNamespace(symbol="EURUSD", is_paper=False, mt5_ticket=10, analysis_id=None)
    assert (
        await tsm._close_position_with_paper_sync(
            risk_ports.trade.tx, p_live, requested_by="t", reason="r", exit_price=1.15
        )
        is True
    )

    # check_position full branches
    import monika.application.analytics.paper_tracker as pt_mod
    from monika.application.scheduler import _trailing_stop_evaluators as tse_mod

    # Missing sl / <15m hold / calendar news block & error / mt5 error / missing close / disabled dict override / missing atr
    assert (
        await tse_mod.check_position(tsm, risk_ports.trade.tx, SimpleNamespace(sl=None, entry_price=1.1, mt5_ticket=1))
        == {}
    )
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                sl=1.0, entry_price=1.1, mt5_ticket=1, symbol="EURUSD", opened_at=now - timedelta(seconds=60)
            ),
        )
        == {}
    )

    risk_ports.trade.calendar_events = [SimpleNamespace(event_name="NFP", event_time=now + timedelta(minutes=5))]
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(sl=1.0, entry_price=1.1, mt5_ticket=1, symbol="EURUSD", opened_at=now - timedelta(hours=2)),
        )
        == {}
    )
    risk_ports.trade.calendar_events = [SimpleNamespace(event_name="NoTime", event_time=None)]
    assert (
        await tse_mod.check_position(
            tsm, risk_ports.trade.tx, SimpleNamespace(sl=1.0, entry_price=1.1, mt5_ticket=1, symbol="EURUSD")
        )
        == {}
    )
    risk_ports.trade.calendar_events = []
    risk_ports.trade.calendar_error = RuntimeError("cal boom")

    tsm.execution_service.mt5 = SimpleNamespace(get_open_positions=lambda: _err_coro(RuntimeError("mt5 err")))
    risk_ports.trade.close_price = None
    assert (
        await tse_mod.check_position(
            tsm, risk_ports.trade.tx, SimpleNamespace(sl=1.0, entry_price=1.1, mt5_ticket=1, symbol="EURUSD")
        )
        == {}
    )

    # disabled override (dict and JSON) + missing atr
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                sl=1.0, entry_price=1.1, mt5_ticket=1, symbol="EURUSD", trailing_override_json={"disabled": True}
            ),
            current_price_override=1.2,
        )
        == {}
    )
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                sl=1.0,
                entry_price=1.1,
                mt5_ticket=1,
                symbol="EURUSD",
                trailing_override_json=json.dumps({"enabled": False}),
            ),
            current_price_override=1.2,
        )
        == {}
    )
    risk_ports.trade.atr_indicator = None
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(sl=1.0, entry_price=1.1, mt5_ticket=1, symbol="EURUSD", trailing_override_json="{bad"),
            current_price_override=1.2,
        )
        == {}
    )

    # TimesFM volatility adjustment >= 1.30, <= 0.75, error + ATR trailing BUY & SELL + near_tp_lock + trade plan TP1 partial close + suicide rejection + emulator locks
    risk_ports.trade.atr_indicator = 0.0100
    tsm.execution_service = exec_svc
    monkeypatch.setattr(
        pt_mod,
        "PaperTracker",
        lambda _s: SimpleNamespace(update_paper_trade_sl=lambda *a: _err_coro(RuntimeError("pt sl err"))),
    )

    for tfm_val in (
        {"volatility_expansion_ratio": 1.5, "is_fallback": False},
        {"volatility_expansion_ratio": 0.5, "is_fallback": False},
        RuntimeError("tfm err"),
    ):
        if isinstance(tfm_val, Exception):
            risk_ports.trade.timesfm_error = tfm_val
        else:
            risk_ports.trade.timesfm_error = None
            risk_ports.trade.timesfm_forecast = tfm_val
        pos_b = SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            sl=1.0500,
            tp=1.1500,
            mt5_ticket=200,
            analysis_id=10,
            volume=1.0,
            is_paper=False,
        )
        await tse_mod.check_position(tsm, risk_ports.trade.tx, pos_b, current_price_override=1.1480)
        pos_s = SimpleNamespace(
            symbol="EURUSD",
            direction="sell",
            entry_price=1.2000,
            sl=1.2500,
            tp=1.1500,
            mt5_ticket=201,
            analysis_id=11,
            volume=1.0,
            is_paper=False,
        )
        await tse_mod.check_position(tsm, risk_ports.trade.tx, pos_s, current_price_override=1.1520)

    # static_pips BUY & SELL + suicide rejection (new_sl too close to price)
    risk_ports.trade.calendar_error = None
    pos_stat_b = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0900,
        tp=1.2000,
        mt5_ticket=202,
        analysis_id=12,
        volume=1.0,
        trailing_override_json=json.dumps(
            {"trailing_pips": 30, "breakeven_pips": 5, "trail_atr_multiple": 1.5, "breakeven_atr_multiple": 1.0}
        ),
    )
    assert (await tse_mod.check_position(tsm, risk_ports.trade.tx, pos_stat_b, current_price_override=1.1060))[
        "success"
    ] is True
    pos_stat_s = SimpleNamespace(
        symbol="EURUSD",
        direction="sell",
        entry_price=1.2000,
        sl=1.2100,
        tp=1.1000,
        mt5_ticket=203,
        analysis_id=13,
        volume=1.0,
        trailing_override_json=json.dumps({"pips": 30, "breakeven_pips": 5}),
    )
    assert (await tse_mod.check_position(tsm, risk_ports.trade.tx, pos_stat_s, current_price_override=1.1940))[
        "success"
    ] is True

    # Suicide rejection BUY & SELL + TradePlan partial TP1 (custom .get() with coro, partial close error, min lot skip, tp status error)
    class _WeirdRes:
        def get(self, k, d=None):
            return _noop_coro() if k == "success" else d

    risk_ports.trade.trade_plans[(14, "EURUSD")] = SimpleNamespace(
        id=1,
        status="PROBE_FILLED",
        legs=[SimpleNamespace(leg_type="probe", status="filled", volume=0.3, allocated_lots=0.3)],
    )
    exec_svc.close_position_by_ticket = lambda *a, **k: _const_coro(_WeirdRes())
    pos_tp1_b = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0900,
        tp=None,
        mt5_ticket=204,
        analysis_id=14,
        volume=1.0,
        is_paper=True,
        trailing_override_json=json.dumps({"trailing_pips": 1}),
    )
    await tse_mod.check_position(
        tsm, risk_ports.trade.tx, pos_tp1_b, current_price_override=1.1002
    )  # triggers suicide BUY rejection + partial TP1 close

    # min lot skip (vol <= probe) + sell suicide rejection
    pos_tp1_min = SimpleNamespace(
        symbol="EURUSD",
        direction="sell",
        entry_price=1.2000,
        sl=1.2100,
        tp=None,
        mt5_ticket=205,
        analysis_id=14,
        volume=0.3,
        is_paper=True,
        trailing_override_json=json.dumps({"trailing_pips": 1}),
    )
    await tse_mod.check_position(tsm, risk_ports.trade.tx, pos_tp1_min, current_price_override=1.1998)

    # partial close raises + trade_plan_error
    exec_svc.close_position_by_ticket = lambda *a, **k: _err_coro(RuntimeError("tp1 close err"))
    await tse_mod.check_position(tsm, risk_ports.trade.tx, pos_tp1_b, current_price_override=1.1200)
    risk_ports.trade.trade_plan_error = RuntimeError("tp err")
    await tse_mod.check_position(tsm, risk_ports.trade.tx, pos_tp1_b, current_price_override=1.1200)
    risk_ports.trade.trade_plan_error = None
    risk_ports.trade.trade_plans.clear()

    # Emulator tracking branches: is_modifying=True skip, get_tracked_position raises, tracked_positions dict, freshest_sl BUY & SELL, modify raises, ticket_lock coroutine/raises
    tsm.order_emulator = SimpleNamespace(
        get_tracked_position=lambda _t: SimpleNamespace(is_modifying=True),
        _lock=asyncio.Lock(),
    )
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                symbol="EURUSD", direction="buy", entry_price=1.1, sl=1.05, tp=1.5, mt5_ticket=301, volume=1.0
            ),
            current_price_override=1.13,
        )
        == {}
    )

    tsm.order_emulator = SimpleNamespace(
        tracked_positions={301: SimpleNamespace(is_modifying=False, current_sl=1.20)},
        _lock=asyncio.Lock(),
    )
    exec_svc.get_ticket_lock = lambda _t: _noop_coro()
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                symbol="EURUSD", direction="buy", entry_price=1.1, sl=1.05, tp=1.5, mt5_ticket=301, volume=1.0
            ),
            current_price_override=1.13,
        )
        == {}
    )

    tsm.order_emulator = SimpleNamespace(
        tracked_positions={302: SimpleNamespace(is_modifying=False, current_sl=1.00)},
        _lock=asyncio.Lock(),
    )
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                symbol="EURUSD", direction="sell", entry_price=1.2, sl=1.25, tp=1.0, mt5_ticket=302, volume=1.0
            ),
            current_price_override=1.17,
        )
        == {}
    )

    tsm.order_emulator = SimpleNamespace(get_tracked_position=lambda _t: (_ for _ in ()).throw(RuntimeError("trk err")))
    exec_svc.get_ticket_lock = lambda _t: (_ for _ in ()).throw(RuntimeError("lock err"))
    exec_svc.modify_position_sl_tp = lambda *a, **k: _err_coro(RuntimeError("mod sl err"))
    err_adj = await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(symbol="EURUSD", direction="buy", entry_price=1.1, sl=1.05, tp=1.5, mt5_ticket=303, volume=1.0),
        current_price_override=1.13,
    )
    assert "error" in err_adj

    # Restore clean emulator & PaperTracker success
    from monika.domain.execution.order_emulator import ClientOrderEmulator

    tsm.order_emulator = ClientOrderEmulator(execution_service=exec_svc, settings=tsm.settings)
    exec_svc.modify_position_sl_tp = lambda *a, **k: _const_coro({"success": True})
    monkeypatch.setattr(
        pt_mod, "PaperTracker", lambda _s: SimpleNamespace(update_paper_trade_sl=lambda *a: _noop_coro())
    )
    ok_live = await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.05,
            tp=1.5,
            mt5_ticket=304,
            analysis_id=5,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.13,
    )
    assert ok_live["success"] is True

    # Custom exit modes: equity_sma5_d1, metals_m15_be65, metals_h4_ema20_trail, unknown
    # 1) equity_sma5_d1: opened 10 days ago -> max_hold exit + before-15:55 close bar skip + close_exit
    monkeypatch.setattr(
        tsm_mod.clock, "now", lambda: datetime(2026, 8, 19, 14, 0, tzinfo=timezone.utc)
    )  # 10:00 NY (<15:55)
    risk_ports.trade.ohlcv_bars["D1"] = [
        SimpleNamespace(
            timestamp=datetime(2026, 8, 19, 14, 0, tzinfo=timezone.utc), close=200.0
        ),  # skipped same-day before 15:55
        *[
            SimpleNamespace(timestamp=datetime(2026, 8, 10 + i, 20, 0, tzinfo=timezone.utc), close=100.0 + i)
            for i in range(6)
        ],
    ]
    handled, _, _, early = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(
            symbol="AAPL", direction="buy", mt5_ticket=401, is_paper=True, opened_at=datetime(2026, 8, 10, 14, 0)
        ),
        override_cfg={"mode": "equity_sma5_d1", "max_hold_trading_days": 4},
        current_price=110.0,
        entry=100.0,
        current_sl=95.0,
        atr=2.0,
    )
    assert handled and early and early["action"] == "closed"

    # BUY close > sma5 exit (not max hold) & no exit when SELL and price > sma5
    risk_ports.trade.ohlcv_bars["D1"] = [
        SimpleNamespace(
            timestamp=datetime(2026, 8, 18 - i, 20, 0, tzinfo=timezone.utc), close=120.0 if i == 0 else 100.0
        )
        for i in range(6)
    ]
    handled2, _, _, early2 = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(
            symbol="AAPL", direction="buy", mt5_ticket=402, is_paper=True, opened_at=datetime(2026, 8, 18, 14, 0)
        ),
        override_cfg={"mode": "equity_sma5_d1", "max_hold_trading_days": 5},
        current_price=120.0,
        entry=110.0,
        current_sl=95.0,
        atr=2.0,
    )
    assert handled2 and early2 and "close_exit" in early2["reason"]
    handled3, _, _, early3 = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="AAPL", direction="sell", mt5_ticket=403, is_paper=True),
        override_cfg={"mode": "equity_sma5_d1"},
        current_price=120.0,
        entry=130.0,
        current_sl=140.0,
        atr=2.0,
    )
    assert handled3 and early3 is None

    # 2) metals_m15_be65: friday_close, max_hold, risk_dist=0, ratchet_sl resolved via analysis_id & current_sl
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: datetime(2026, 8, 21, 21, 0, tzinfo=timezone.utc))  # Fri 21:00
    _, _, _, early_fri = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(
            symbol="XAUUSD", direction="buy", mt5_ticket=404, is_paper=True, opened_at=datetime(2026, 8, 21, 20, 0)
        ),
        override_cfg={"mode": "metals_m15_be65"},
        current_price=2010.0,
        entry=2000.0,
        current_sl=1990.0,
        atr=5.0,
    )
    assert early_fri and "friday_close" in early_fri["reason"]

    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)
    _, _, _, early_hold = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(
            symbol="XAUUSD", direction="buy", mt5_ticket=405, is_paper=True, opened_at=now - timedelta(hours=20)
        ),
        override_cfg={"mode": "metals_m15_be65", "max_hold_hours": 12},
        current_price=2010.0,
        entry=2000.0,
        current_sl=1990.0,
        atr=5.0,
    )
    assert early_hold and "max_hold" in early_hold["reason"]

    assert (
        await tse_mod.evaluate_custom_exit_mode(
            tsm,
            session=risk_ports.trade.tx,
            pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=406),
            override_cfg={"mode": "metals_m15_be65"},
            current_price=2010.0,
            entry=2000.0,
            current_sl=None,
            atr=5.0,
        )
    ) == (True, None, "", None)
    risk_ports.trade.initial_stops[88] = 1990.0
    p_rat = SimpleNamespace(
        symbol="XAUUSD", direction="buy", mt5_ticket=407, analysis_id=88, opened_at=now - timedelta(hours=1)
    )
    _, r_sl, _, _ = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=p_rat,
        override_cfg={"mode": "metals_m15_be65"},
        current_price=2015.0,
        entry=2000.0,
        current_sl=1990.0,
        atr=5.0,
    )
    assert r_sl is not None
    assert (
        await tse_mod.evaluate_custom_exit_mode(
            tsm,
            session=risk_ports.trade.tx,
            pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=408, opened_at=now),
            override_cfg={"mode": "metals_m15_be65", "initial_sl": 1990.0},
            current_price=2000.5,
            entry=2000.0,
            current_sl=1990.0,
            atr=5.0,
        )
    ) == (True, None, "", None)

    # 3) metals_h4_ema20_trail: max_hold, insufficient profit, < ema_period, full H4 ATR/EMA BUY & SELL, unknown fallback
    _, _, _, early_h4 = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(
            symbol="XAUUSD", direction="buy", mt5_ticket=409, is_paper=True, opened_at=now - timedelta(hours=250)
        ),
        override_cfg={"mode": "metals_h4_ema20_trail"},
        current_price=2050.0,
        entry=2000.0,
        current_sl=1990.0,
        atr=5.0,
    )
    assert early_h4 and "max_hold" in early_h4["reason"]
    assert (
        await tse_mod.evaluate_custom_exit_mode(
            tsm,
            session=risk_ports.trade.tx,
            pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=410),
            override_cfg={"mode": "metals_h4_ema20_trail"},
            current_price=2001.0,
            entry=2000.0,
            current_sl=1990.0,
            atr=5.0,
        )
    ) == (True, None, "", None)

    risk_ports.trade.ohlcv_bars["H4"] = [SimpleNamespace(high=2005, low=1995, close=2000)] * 5
    assert (
        await tse_mod.evaluate_custom_exit_mode(
            tsm,
            session=risk_ports.trade.tx,
            pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=411),
            override_cfg={"mode": "metals_h4_ema20_trail"},
            current_price=2050.0,
            entry=2000.0,
            current_sl=1990.0,
            atr=0.0,
        )
    ) == (True, None, "", None)

    risk_ports.trade.ohlcv_bars["H4"] = [SimpleNamespace(high=2025.0, low=2015.0, close=2020.0)] * 25
    _, h4_buy_sl, _, _ = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=412),
        override_cfg={"mode": "metals_h4_ema20_trail"},
        current_price=2050.0,
        entry=2000.0,
        current_sl=1990.0,
        atr=0.0,
    )
    assert h4_buy_sl is not None and h4_buy_sl > 1990.0
    _, h4_sell_sl, _, _ = await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="sell", mt5_ticket=413),
        override_cfg={"mode": "metals_h4_ema20_trail"},
        current_price=2000.0,
        entry=2050.0,
        current_sl=2060.0,
        atr=5.0,
    )
    assert h4_sell_sl is not None and h4_sell_sl < 2060.0
    assert (
        await tse_mod.evaluate_custom_exit_mode(
            tsm,
            session=risk_ports.trade.tx,
            pos=SimpleNamespace(symbol="XAUUSD", direction="hold", mt5_ticket=414),
            override_cfg={"mode": "metals_h4_ema20_trail"},
            current_price=2000.0,
            entry=2050.0,
            current_sl=2060.0,
            atr=5.0,
        )
    ) == (True, None, "", None)
    assert (
        await tse_mod.evaluate_custom_exit_mode(
            tsm,
            session=risk_ports.trade.tx,
            pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=415),
            override_cfg={"mode": "unknown_mode"},
            current_price=2000.0,
            entry=2050.0,
            current_sl=2060.0,
            atr=5.0,
        )
    ) == (False, None, "", None)

    # Extra _trailing_stop_evaluators branches:
    # 78-79 (mt5 price match), 90->95 & 127->142 (list JSON override), 139-140 (dict trailing_override_json raises in json.loads), 172->177 (vr=1.0), near_tp_lock (236-237 & 259-260), allocated_lots & dict close_res & empty/non-dict cases
    tsm.execution_service = SimpleNamespace(
        mt5=SimpleNamespace(get_open_positions=lambda: _const_coro([{"ticket": 501, "price_current": 1.1480}])),
        modify_position_sl_tp=lambda *a, **k: _const_coro({"success": False}),
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": True}),
    )
    risk_ports.trade.timesfm_error = None
    risk_ports.trade.timesfm_forecast = {"volatility_expansion_ratio": 1.0, "is_fallback": False}
    risk_ports.trade.atr_indicator = 0.0100
    # BUY with wide trail_atr_multiple so 0.45*tp_dist beats trailing_sl & fails when current_sl already above both
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            sl=1.0500,
            tp=1.1500,
            mt5_ticket=501,
            volume=1.0,
            trailing_override_json=json.dumps({"trail_atr_multiple": 4.0}),
        ),
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            sl=1.0500,
            tp=1.1500,
            mt5_ticket=512,
            volume=1.0,
            trailing_override_json=json.dumps([1]),
        ),
        current_price_override=1.1480,
    )
    # SELL near_tp_lock (`257-260`) and SELL trailing_sl >= current_sl (`252->260`)
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="sell",
            entry_price=1.2000,
            sl=1.2500,
            tp=1.1500,
            mt5_ticket=502,
            volume=1.0,
            trailing_override_json=json.dumps({"trail_atr_multiple": 4.0}),
        ),
        current_price_override=1.1520,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD", direction="sell", entry_price=1.2000, sl=1.1550, tp=None, mt5_ticket=513, volume=1.0
        ),
        current_price_override=1.1520,
    )
    # dict trailing_override_json (`139-140`) + no execution_service (`337->418` False)
    tsm_no_ex = tsm_mod.TrailingStopManager(
        settings={"trading": {"trailing_stop": {"enabled": True}}}, execution_service=None
    )
    await tse_mod.check_position(
        tsm_no_ex,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            sl=1.0900,
            tp=1.2000,
            mt5_ticket=503,
            trailing_override_json={"trailing_pips": 30},
        ),
        current_price_override=1.1200,
    )
    # check_position with metals_m15_be65 and small move -> (True, None, "", None) (`153->156`; held >15m so doesn't exit at line 45!)
    await tse_mod.check_position(
        tsm_no_ex,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="XAUUSD",
            direction="buy",
            entry_price=2000.0,
            sl=1990.0,
            tp=2050.0,
            mt5_ticket=514,
            opened_at=now - timedelta(hours=1),
            trailing_override_json=json.dumps({"mode": "metals_m15_be65", "initial_sl": 1990.0}),
        ),
        current_price_override=2000.5,
    )

    # Static pips edge branches (`185->192`, `187->192`, `192->262`, `199->262`, `201->208`, `203->208`, `208->262`) & ATR edge branches (`219->226`, `228->231`, `231->262`, `240->249`, `242->249`, `251->254`, `254->262`)
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            sl=1.0900,
            mt5_ticket=504,
            tp=None,
            trailing_override_json=json.dumps({"trailing_pips": 50, "breakeven_pips": 50}),
        ),
        current_price_override=1.1010,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            sl=1.1020,
            mt5_ticket=505,
            tp=None,
            trailing_override_json=json.dumps({"trailing_pips": 50, "breakeven_pips": 5}),
        ),
        current_price_override=1.1025,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="sell",
            entry_price=1.2000,
            sl=1.2100,
            mt5_ticket=506,
            tp=None,
            trailing_override_json=json.dumps({"trailing_pips": 50, "breakeven_pips": 50}),
        ),
        current_price_override=1.1990,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="sell",
            entry_price=1.2000,
            sl=1.1980,
            mt5_ticket=507,
            tp=None,
            trailing_override_json=json.dumps({"trailing_pips": 50, "breakeven_pips": 5}),
        ),
        current_price_override=1.1975,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="hold",
            entry_price=1.1000,
            sl=1.0900,
            mt5_ticket=508,
            tp=None,
            trailing_override_json=json.dumps({"trailing_pips": 10}),
        ),
        current_price_override=1.1200,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(symbol="EURUSD", direction="buy", entry_price=1.1000, sl=1.1350, tp=1.2000, mt5_ticket=509),
        current_price_override=1.1400,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(symbol="EURUSD", direction="sell", entry_price=1.2000, sl=1.1950, tp=1.1000, mt5_ticket=510),
        current_price_override=1.1900,
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(symbol="EURUSD", direction="sell", entry_price=1.2000, sl=1.1650, tp=1.1000, mt5_ticket=511),
        current_price_override=1.1600,
    )

    # Fresh TradePlan per call: sync .get() (`296->298`), async .get() (`297`), non-dict non-.get (`294->299, 310->320`), no exec (`304->310`), min lot (`305-306`), bad lock (`359->364`)
    class _AsyncCloseRes:
        def get(self, *_a):
            return _const_coro(True)

    class _SyncCloseRes:
        def get(self, *_a):
            return False

    risk_ports.trade.trade_plans[(520, "EURUSD")] = SimpleNamespace(
        id=2,
        status="PROBE_FILLED",
        legs=[
            SimpleNamespace(leg_type="scale", status="filled"),
            SimpleNamespace(leg_type="probe", status="filled", volume=None, allocated_lots=0.2),
        ],
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            sl=1.05,
            tp=None,
            mt5_ticket=520,
            analysis_id=520,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.15,
    )
    risk_ports.trade.trade_plans[(521, "EURUSD")] = SimpleNamespace(
        id=3,
        status="PROBE_FILLED",
        legs=[SimpleNamespace(leg_type="probe", status="filled", volume=None, allocated_lots=0.2)],
    )
    tsm.execution_service.close_position_by_ticket = lambda *a, **k: _const_coro(_SyncCloseRes())
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            sl=1.05,
            tp=None,
            mt5_ticket=521,
            analysis_id=521,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.15,
    )
    risk_ports.trade.trade_plans[(5210, "EURUSD")] = SimpleNamespace(
        id=30,
        status="PROBE_FILLED",
        legs=[SimpleNamespace(leg_type="probe", status="filled", volume=None, allocated_lots=0.2)],
    )
    tsm.execution_service.close_position_by_ticket = lambda *a, **k: _const_coro(_AsyncCloseRes())
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            sl=1.05,
            tp=None,
            mt5_ticket=5210,
            analysis_id=5210,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.15,
    )
    risk_ports.trade.trade_plans[(522, "EURUSD")] = SimpleNamespace(
        id=4,
        status="PROBE_FILLED",
        legs=[SimpleNamespace(leg_type="probe", status="filled", volume=None, allocated_lots=0.2)],
    )
    tsm.execution_service.close_position_by_ticket = lambda *a, **k: _const_coro("raw_non_get_str")
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            sl=1.05,
            tp=None,
            mt5_ticket=522,
            analysis_id=522,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.15,
    )
    risk_ports.trade.trade_plans[(524, "EURUSD")] = SimpleNamespace(
        id=5,
        status="PROBE_FILLED",
        legs=[SimpleNamespace(leg_type="probe", status="filled", volume=None, allocated_lots=0.2)],
    )
    await tse_mod.check_position(
        tsm_no_ex,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            sl=1.05,
            tp=None,
            mt5_ticket=524,
            analysis_id=524,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.15,
    )
    risk_ports.trade.trade_plans[(525, "EURUSD")] = SimpleNamespace(
        id=6,
        status="PROBE_FILLED",
        legs=[SimpleNamespace(leg_type="probe", status="filled", volume=None, allocated_lots=0.2)],
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            sl=1.05,
            tp=None,
            mt5_ticket=525,
            analysis_id=525,
            volume=0.2,
            is_paper=False,
        ),
        current_price_override=1.15,
    )
    risk_ports.trade.trade_plans.clear()

    tsm.execution_service = SimpleNamespace(
        get_ticket_lock=lambda _t: "not_ctx_not_coro",
        modify_position_sl_tp=lambda *a, **k: _const_coro({"success": True}),
    )
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            sl=1.05,
            tp=1.20,
            mt5_ticket=523,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.14,
    )

    # Custom exit remaining edges (`436`, `480->484`, `614->618`, `616->618`)
    monkeypatch.setattr(
        tsm_mod.clock, "now", lambda: datetime(2026, 8, 19, 19, 56, 0)
    )  # naive (`436`) + same day (`480->484`)
    risk_ports.trade.ohlcv_bars["D1"] = [SimpleNamespace(timestamp=None, close=100.0)]
    await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="AAPL", direction="buy", mt5_ticket=530, opened_at=datetime(2026, 8, 19, 14, 0)),
        override_cfg={"mode": "equity_sma5_d1", "max_hold_trading_days": 5},
        current_price=105.0,
        entry=100.0,
        current_sl=95.0,
        atr=1.0,
    )
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)

    risk_ports.trade.initial_stops[531] = 0.0  # falsy init stop falls back to current_sl
    await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=531, analysis_id=531, opened_at=now),
        override_cfg={"mode": "ai_r_ratchet", "initial_sl": 1990.0},
        current_price=2020.0,
        entry=2000.0,
        current_sl=1990.0,
        atr=5.0,
    )
    await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=532, analysis_id=531, opened_at=now),
        override_cfg={"mode": "ai_r_ratchet"},
        current_price=2020.0,
        entry=2000.0,
        current_sl=1990.0,
        atr=5.0,
    )

    # H4 ema20_trail: SELL trail_sl >= current_sl (`616->618`) & unknown dir (`614->618`) with positive initial_sl
    risk_ports.trade.ohlcv_bars["H4"] = [SimpleNamespace(high=2002.0, low=1998.0, close=2000.0)]
    await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="buy", mt5_ticket=533, opened_at=now),
        override_cfg={"mode": "metals_h4_ema20_trail", "initial_sl": 1990.0, "trail_ema_period": 1},
        current_price=2050.0,
        entry=2000.0,
        current_sl=2045.0,
        atr=0.0,
    )
    risk_ports.trade.ohlcv_bars["H4"] = [SimpleNamespace(high=2025.0, low=2015.0, close=2020.0)] * 25
    await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="sell", mt5_ticket=534, opened_at=now),
        override_cfg={"mode": "metals_h4_ema20_trail", "initial_sl": 2060.0},
        current_price=2000.0,
        entry=2050.0,
        current_sl=2010.0,
        atr=5.0,
    )
    await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="sell", mt5_ticket=535, opened_at=now),
        override_cfg={"mode": "metals_h4_ema20_trail"},
        current_price=2020.0,
        entry=2050.0,
        current_sl=2060.0,
        atr=5.0,
    )
    await tse_mod.evaluate_custom_exit_mode(
        tsm,
        session=risk_ports.trade.tx,
        pos=SimpleNamespace(symbol="XAUUSD", direction="hold", mt5_ticket=536, opened_at=now),
        override_cfg={"mode": "metals_h4_ema20_trail", "initial_sl": 2060.0},
        current_price=2000.0,
        entry=2050.0,
        current_sl=2060.0,
        atr=5.0,
    )
    # Missing execution_service + non-buy/sell direction + FIXED_HORIZON_MODE (opened_at=None, under & over max_hold with naive clock/opened_at)
    tsm.execution_service = None
    risk_ports.trade.close_price = None
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(symbol="EURUSD", direction="flat", entry_price=1.1, sl=1.05, mt5_ticket=537),
        )
        == {}
    )
    risk_ports.trade.close_price = 1.11
    risk_ports.trade.atr_indicator = 0.01
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(symbol="EURUSD", direction="flat", entry_price=1.1, sl=1.05, mt5_ticket=538),
            current_price_override=1.11,
        )
        == {}
    )
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: datetime(2026, 8, 19, 19, 56, 0))
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                sl=1.05,
                mt5_ticket=539,
                trailing_override_json=json.dumps({"mode": "macro_council_fixed_horizon", "max_hold_hours": 10.0}),
            ),
            current_price_override=1.11,
        )
        == {}
    )
    assert (
        await tse_mod.check_position(
            tsm,
            risk_ports.trade.tx,
            SimpleNamespace(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                sl=1.05,
                mt5_ticket=540,
                opened_at=datetime(2026, 8, 19, 14, 0, 0),
                trailing_override_json=json.dumps({"mode": "macro_council_fixed_horizon", "max_hold_hours": 10.0}),
            ),
            current_price_override=1.11,
        )
        == {}
    )
    fh_closed = await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.05,
            mt5_ticket=541,
            opened_at=datetime(2026, 8, 18, 0, 0, 0),
            trailing_override_json=json.dumps({"mode": "macro_council_fixed_horizon", "max_hold_hours": 10.0}),
        ),
        current_price_override=1.12,
    )
    assert fh_closed["action"] == "closed"
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)

    tsm.execution_service = exec_svc
    fh_aware = await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.05,
            mt5_ticket=542,
            opened_at=now - timedelta(hours=12),
            trailing_override_json=json.dumps({"mode": "macro_council_fixed_horizon", "max_hold_hours": 10.0}),
        ),
        current_price_override=None,
    )
    assert fh_aware["action"] == "closed"

    orig_emul = tsm.order_emulator
    tsm.order_emulator = SimpleNamespace()
    await tse_mod.check_position(
        tsm,
        risk_ports.trade.tx,
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.05,
            tp=None,
            mt5_ticket=543,
            analysis_id=None,
            volume=1.0,
            is_paper=False,
        ),
        current_price_override=1.14,
    )
    tsm.order_emulator = orig_emul

    # TrailingStopManager.on_tick + start/stop branches
    tsm.enabled = False
    await tsm.on_tick(SimpleNamespace(symbol="EURUSD"))
    tsm.enabled = True
    tsm.order_emulator = SimpleNamespace(
        on_tick=lambda _e: _const_coro(["adj"]),
        get_all_tracked=lambda: {},
        register_position=lambda **_k: _err_coro(RuntimeError("reg err")),
    )
    await tsm.on_tick(SimpleNamespace(symbol="EURUSD"))

    tsm.order_emulator = SimpleNamespace(
        on_tick=lambda _e: _const_coro([]),
        get_all_tracked=lambda: {1: SimpleNamespace(symbol="EURUSD")},
        register_position=lambda **_k: _noop_coro(),
    )
    await tsm.on_tick(SimpleNamespace(symbol=""))
    await tsm.on_tick(SimpleNamespace(symbol="EURUSD"))  # tracked by emulator -> early return

    tsm.order_emulator = SimpleNamespace(
        on_tick=lambda _e: _const_coro([]),
        get_all_tracked=lambda: {},
        register_position=lambda **_k: _err_coro(RuntimeError("reg")),
    )
    tsm.state_cache.update_snapshot(open_symbols=set(), kill_switch_active=False)
    await tsm.on_tick(SimpleNamespace(symbol="EURUSD"))  # cache flat skip

    # stale cache + ensure_fresh sees flat -> return; then ensure_fresh sees BTCUSD open -> runs DB tick check & emulator registration (`331, 344->351, 351->355, 369-426`)
    tsm._last_tick_check = {f"S{i}": 0.0 for i in range(520)}
    tsm.state_cache.invalidate()
    risk_ports.risk.snapshot = PositionCacheRefreshSnapshot(
        db_kill_active=False, open_symbols=set(), orphan_symbols=set()
    )
    await tsm.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now, last=1.12))

    # Empty DB -> mark closed (`365-367`), then throttled (`334-335`)
    tsm._last_tick_check = {f"S{i}": 0.0 for i in range(520)}
    tsm.state_cache.update_snapshot(open_symbols={"EURUSD"}, kill_switch_active=False)
    risk_ports.trade.positions_by_status["open"] = []
    await tsm.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now))  # empty DB -> mark closed
    await tsm.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=0.2)))  # throttled

    # Fresh object without _last_tick_check + ensure_fresh sees BTCUSD open + small _last_tick_check (<=512) + register_position succeeds
    tsm_fresh_tick = tsm_mod.TrailingStopManager(
        settings={"paper_trading": {"enabled": False}, "trading": {"trailing_stop": {"enabled": True}}},
        execution_service=exec_svc,
    )
    tsm_fresh_tick._is_forex_blocked = True
    tsm_fresh_tick.order_emulator = SimpleNamespace(
        on_tick=lambda _e: _const_coro([]), get_all_tracked=lambda: {}, register_position=lambda **_k: _noop_coro()
    )
    tsm_fresh_tick.state_cache.invalidate()
    risk_ports.risk.snapshot = PositionCacheRefreshSnapshot(
        db_kill_active=False, open_symbols={"BTCUSD"}, orphan_symbols=set()
    )
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(symbol="BTCUSD", pair_group_id="pair_1", mt5_ticket=1),
        SimpleNamespace(symbol="EURUSD", pair_group_id=None, mt5_ticket=2),
        SimpleNamespace(
            symbol="BTCUSD",
            pair_group_id=None,
            direction="sell",
            entry_price=50000.0,
            sl=51000.0,
            tp=45000.0,
            mt5_ticket=3,
            analysis_id=1,
            trailing_override_json=json.dumps({"trailing_pips": 300}),
        ),
        SimpleNamespace(
            symbol="BTCUSD",
            pair_group_id=None,
            direction="buy",
            entry_price=50000.0,
            sl=49000.0,
            tp=55000.0,
            mt5_ticket=4,
            analysis_id=None,
        ),
    ]
    await tsm_fresh_tick.on_tick(
        SimpleNamespace(symbol="BTCUSD", timestamp=now + timedelta(seconds=2), last=0.0, bid=0.0, ask=0.0)
    )  # invalid price + registers if not continued
    await tsm_fresh_tick.on_tick(SimpleNamespace(symbol="BTCUSD", timestamp=now + timedelta(seconds=4), last=48000.0))

    # Also hit emulator register exception (`423-424`) and >512 eviction (`351-353`) + outer DB error (`425-426`)
    tsm._last_tick_check = {f"S{i}": 0.0 for i in range(520)}
    tsm.state_cache.update_snapshot(open_symbols={"BTCUSD"}, kill_switch_active=False)
    tsm._is_forex_blocked = True
    await tsm.on_tick(SimpleNamespace(symbol="BTCUSD", timestamp=now + timedelta(seconds=4), last=48000.0))

    risk_ports.trade.open_tx_error = RuntimeError("tick db boom")
    await tsm.on_tick(SimpleNamespace(symbol="BTCUSD", timestamp=now + timedelta(seconds=6), last=48000.0))
    risk_ports.trade.open_tx_error = None

    # start / stop (disabled wake break, disabled timeout+cancel, disabled normal exit; enabled with/without recovery + loop exception)
    tsm_l0 = tsm_mod.TrailingStopManager(settings={"trading": {"trailing_stop": {"enabled": False}}})

    async def _wf_wake(coro, timeout):
        coro.close()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_wake)
    await tsm_l0.start()

    tsm_l1 = tsm_mod.TrailingStopManager(settings={"trading": {"trailing_stop": {"enabled": False}}})
    wf_i = 0

    async def _wf_dis(coro, timeout):
        nonlocal wf_i
        coro.close()
        wf_i += 1
        if wf_i == 1:
            tsm_l1._running = False
            raise asyncio.TimeoutError()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_dis)
    await tsm_l1.start()

    tsm_l2 = tsm_mod.TrailingStopManager(
        settings={"trading": {"trailing_stop": {"enabled": True}}}, recovery_event=asyncio.Event()
    )
    wf_i2 = 0

    async def _wf_en(coro, timeout):
        nonlocal wf_i2
        coro.close()
        wf_i2 += 1
        if wf_i2 in (1, 2):
            raise asyncio.TimeoutError()
        tsm_l2.stop()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_en)
    run_calls = 0

    async def _tsm_run():
        nonlocal run_calls
        run_calls += 1
        if run_calls == 1:
            return {"adjustments": ["x"]}
        raise RuntimeError("tsm boom")

    monkeypatch.setattr(tsm_l2, "run_once", _tsm_run)
    await tsm_l2.start()

    # Additional TrailingStopManager on_tick + start edge lines (`258-259`, `268`, `272->exit`, `304->310`, `320->326`, `335`, `377`, `395->371`)
    tsm_no_emu = tsm_mod.TrailingStopManager(
        settings={"paper_trading": {"enabled": False}, "trading": {"trailing_stop": {"enabled": True}}},
        execution_service=exec_svc,
    )
    tsm_no_emu.order_emulator = None
    tsm_no_emu.state_cache.update_snapshot(open_symbols={"BTCUSD", "EURUSD"}, kill_switch_active=False)
    tsm_no_emu._is_forex_blocked = True
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(symbol="EURUSD", pair_group_id=None, mt5_ticket=2),
        SimpleNamespace(
            symbol="BTCUSD",
            pair_group_id=None,
            direction="buy",
            entry_price=50000.0,
            sl=None,
            tp=None,
            mt5_ticket=None,
            analysis_id=None,
        ),
    ]
    await tsm_no_emu.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=10), last=1.10)
    )  # 304->310, 320->326, 377
    await tsm_no_emu.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=10.2), last=1.10)
    )  # throttled while open in cache -> 335
    await tsm_no_emu.on_tick(
        SimpleNamespace(symbol="BTCUSD", timestamp=now + timedelta(seconds=12), last=50000.0)
    )  # 395->371 (mt5_ticket None)

    tsm_l1c = tsm_mod.TrailingStopManager(settings={"trading": {"trailing_stop": {"enabled": False}}})

    async def _wf_cancel(coro, timeout):
        coro.close()
        raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "wait_for", _wf_cancel)
    await tsm_l1c.start()  # 258-259

    tsm_l2b = tsm_mod.TrailingStopManager(
        settings={"trading": {"trailing_stop": {"enabled": True}}}, recovery_event=asyncio.Event()
    )
    wfb = 0

    async def _wf_rec_ok_then_exit(coro, timeout):
        nonlocal wfb
        coro.close()
        wfb += 1
        if wfb == 1:
            return True  # 268 recovery complete!
        tsm_l2b._running = False
        raise asyncio.TimeoutError()  # 272->exit!

    monkeypatch.setattr(asyncio, "wait_for", _wf_rec_ok_then_exit)
    monkeypatch.setattr(tsm_l2b, "run_once", lambda: _const_coro({}))
    await tsm_l2b.start()

    tsm_l3 = tsm_mod.TrailingStopManager(
        settings={"trading": {"trailing_stop": {"enabled": True}}}, recovery_event=None
    )

    async def _wf_no_rec(coro, timeout):
        coro.close()
        tsm_l3.stop()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_no_rec)
    monkeypatch.setattr(tsm_l3, "run_once", lambda: _const_coro({}))
    await tsm_l3.start()


@pytest.mark.asyncio
async def test_trigger_checker_actions_and_evaluators_full_coverage(risk_ports, monkeypatch):
    from monika.application.scheduler import _trigger_actions, _trigger_evaluators
    from monika.application.scheduler import trigger_checker as tc_mod

    now = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(tc_mod.clock, "now", lambda: now)
    tc_mod._trigger_store()

    # Properties fallbacks
    cs_stub = SimpleNamespace(_mt5="cs_mt5", dry_run=True, asset_universe=["CS_SYM"], _cycle_lock=asyncio.Lock())
    ex_stub = SimpleNamespace(mt5_client="ex_mt5", dry_run=True)
    tc1 = tc_mod.TriggerChecker(
        settings={"trading": {"asset_universe": ["SET_SYM"]}}, cycle_scheduler=cs_stub, execution_service=ex_stub
    )
    assert (
        tc1._mt5 == "cs_mt5"
        and tc1.execution_service is ex_stub
        and tc1.dry_run is True
        and tc1.asset_universe == ["CS_SYM"]
    )

    tc2 = tc_mod.TriggerChecker(settings={"trading": {"symbols": ["SYM_ONLY"]}}, execution_service=ex_stub)
    assert tc2._mt5 == "ex_mt5" and tc2.dry_run is True and tc2.asset_universe == ["SYM_ONLY"]

    tc3 = tc_mod.TriggerChecker(settings={})
    assert tc3._mt5 is None and tc3.dry_run is False and tc3.asset_universe == []

    # Empty pending triggers
    risk_ports.trigger.expired_count = 2
    assert await tc1.run_once() == {"checked": 0, "fired": 0, "symbols_reanalyzed": []}

    # _trigger_evaluators: all trigger types & edge cases
    assert (
        await _trigger_evaluators.evaluate_trigger(
            tc1, SimpleNamespace(id=1, trigger_type="price_breakout", condition_json="{bad")
        )
        == "invalid"
    )
    assert (
        await _trigger_evaluators.evaluate_trigger(
            tc1, SimpleNamespace(id=2, trigger_type="unknown_t", condition_json="{}")
        )
        == "invalid"
    )
    assert (
        await _trigger_evaluators.evaluate_trigger(
            tc1, SimpleNamespace(id=3, trigger_type="news", condition_json="{}", created_at=None)
        )
        is False
    )
    assert (
        await _trigger_evaluators.evaluate_trigger(
            tc1,
            SimpleNamespace(
                id=4,
                trigger_type="news",
                condition_json="{}",
                created_at=(now - timedelta(hours=100)).replace(tzinfo=None),
            ),
        )
        == "expired"
    )
    assert (
        await _trigger_evaluators.evaluate_trigger(
            tc1, SimpleNamespace(id=5, trigger_type="macro", condition_json="{}")
        )
        is False
    )

    # check_macro_event branches
    assert _trigger_evaluators.check_macro_event(SimpleNamespace(id=1), {"event_time": now.timestamp() - 1000}) is True
    assert (
        _trigger_evaluators.check_macro_event(
            SimpleNamespace(id=1), {"event_time": (now - timedelta(hours=5)).replace(tzinfo=None).isoformat()}
        )
        == "expired"
    )
    assert _trigger_evaluators.check_macro_event(SimpleNamespace(id=1), {"event_time": "not-a-date"}) is False

    # _resolve_trigger_symbol via analysis attr raises + DB fallback & raises
    class _BadAnalysisTrig:
        asset_analysis_id = 55

        @property
        def analysis(self):
            raise RuntimeError("rel boom")

    risk_ports.trigger.analyses[55] = SimpleNamespace(symbol="GBPUSD")
    assert await _trigger_evaluators._resolve_trigger_symbol(_BadAnalysisTrig(), {}, risk_ports.trigger) == "GBPUSD"
    risk_ports.trigger.analysis_error = RuntimeError("db err")
    assert await _trigger_evaluators._resolve_trigger_symbol(_BadAnalysisTrig(), {}, risk_ports.trigger) is None
    risk_ports.trigger.analysis_error = None

    # check_price_level: detail regex above/below/bad, bad price, missing/stale/bad bar, below with mt5, min_volume
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"detail": "breaks above 1.25", "symbol": "EURUSD"}
        )
        is False
    )  # no bar yet
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"detail": "drop to 1,234.50", "symbol": "EURUSD"}
        )
        is False
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"detail": "above ,", "symbol": "EURUSD"}
        )
        == "invalid"
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"detail": "below ,", "symbol": "EURUSD"}
        )
        == "invalid"
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"price": "bad", "direction": "above", "symbol": "EURUSD"}
        )
        == "invalid"
    )

    risk_ports.trigger.price_bars["EURUSD"] = SimpleNamespace(
        timestamp=(now - timedelta(hours=5)).replace(tzinfo=None), close=1.20, volume=100
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"price": 1.10, "direction": "above", "symbol": "EURUSD"}
        )
        is False
    )  # stale

    risk_ports.trigger.price_bars["EURUSD"] = SimpleNamespace(timestamp=now, close="bad", volume=100)
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"price": 1.10, "direction": "above", "symbol": "EURUSD"}
        )
        is False
    )

    risk_ports.trigger.price_bars["EURUSD"] = SimpleNamespace(timestamp=now, close=1.05, volume=5.0)
    tc_mt5_err = tc_mod.TriggerChecker(
        settings={},
        execution_service=SimpleNamespace(
            mt5=SimpleNamespace(get_current_price=lambda _s: _err_coro(RuntimeError("q err")))
        ),
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc_mt5_err,
            SimpleNamespace(id=1),
            {"price": 1.10, "direction": "below", "symbol": "EURUSD", "min_volume": "10"},
        )
        is False
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc_mt5_err,
            SimpleNamespace(id=1),
            {"price": 1.10, "direction": "below", "symbol": "EURUSD", "min_volume": "bad_num"},
        )
        is True
    )

    # check_indicator all indicator families & branches
    assert await _trigger_evaluators.check_indicator(SimpleNamespace(id=1), {"indicator": "RSI"}) == "invalid"
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "RSI", "symbol": "EURUSD", "direction": "above", "threshold": "bad"}
        )
        == "invalid"
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "RSI", "symbol": "EURUSD", "direction": "above", "threshold": 50}
        )
        is False
    )

    risk_ports.trigger.indicator_rows["RSI"] = SimpleNamespace(
        timestamp=(now - timedelta(days=2)).replace(tzinfo=None), value_json="70"
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "RSI", "symbol": "EURUSD", "direction": "above", "threshold": 50}
        )
        is False
    )

    risk_ports.trigger.indicator_rows["BBANDS"] = SimpleNamespace(
        timestamp=now, value_json=json.dumps({"lower": 1.1, "upper": 1.3, "middle": 1.2})
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "BBANDS", "symbol": "EURUSD", "direction": "above", "threshold": 1.0}
        )
        is True
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "BBANDS", "symbol": "EURUSD", "direction": "below", "threshold": 1.4}
        )
        is True
    )
    risk_ports.trigger.indicator_rows["BBANDS"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"middle": 1.2}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "BBANDS", "symbol": "EURUSD", "direction": "above", "threshold": 1.0}
        )
        is True
    )
    risk_ports.trigger.indicator_rows["BBANDS"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"other": 1.5}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "BBANDS", "symbol": "EURUSD", "direction": "above", "threshold": 1.0}
        )
        is True
    )

    risk_ports.trigger.indicator_rows["MACD"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"hist": 0.5}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "MACD", "symbol": "EURUSD", "direction": "above", "threshold": 0.2}
        )
        is True
    )
    risk_ports.trigger.indicator_rows["MACD"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"macd": 0.4}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "MACD", "symbol": "EURUSD", "direction": "above", "threshold": 0.2}
        )
        is True
    )
    risk_ports.trigger.indicator_rows["MACD"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"sig": 0.3}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "MACD", "symbol": "EURUSD", "direction": "above", "threshold": 0.2}
        )
        is True
    )

    risk_ports.trigger.indicator_rows["STOCH"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"slowk": 80}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "STOCH", "symbol": "EURUSD", "direction": "above", "threshold": 70}
        )
        is True
    )
    risk_ports.trigger.indicator_rows["STOCH"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"d": 85}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "STOCH", "symbol": "EURUSD", "direction": "above", "threshold": 70}
        )
        is True
    )

    risk_ports.trigger.indicator_rows["ADX"] = SimpleNamespace(timestamp=now, value_json=json.dumps(["not_num"]))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "ADX", "symbol": "EURUSD", "direction": "above", "threshold": 10}
        )
        is False
    )
    risk_ports.trigger.indicator_rows["ADX"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"val": 30}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "ADX", "symbol": "EURUSD", "direction": "other", "threshold": 10}
        )
        is False
    )
    assert (
        _trigger_evaluators.check_time(
            SimpleNamespace(created_at=now), {"fire_at": (now - timedelta(minutes=1)).replace(tzinfo=None).isoformat()}
        )
        is True
    )
    assert _trigger_evaluators.check_time(SimpleNamespace(created_at=now), {"fire_at": "bad"}) == "invalid"

    # validate_trigger_with_decision_model naive created_at + exception
    risk_ports.provider.role_clients["decision_trigger_validator"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"is_still_valid": False, "invalidation_risk": 3})
    )
    assert (
        await _trigger_evaluators.validate_trigger_with_decision_model(
            tc1,
            SimpleNamespace(
                id=1,
                trigger_type="price_level",
                condition_json="{}",
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                symbol="EURUSD",
            ),
        )
    )["invalidation_risk"] == 3
    risk_ports.provider.role_clients["decision_trigger_validator"] = SimpleNamespace(
        classify_json=lambda **_k: _err_coro(RuntimeError("jev boom"))
    )
    assert (
        await _trigger_evaluators.validate_trigger_with_decision_model(
            tc1, SimpleNamespace(id=1, trigger_type="price_level", condition_json="{}", created_at=None)
        )
        == {}
    )

    # _trigger_evaluators extra missing lines (`32`, `62->65`, `73`, `87`, `97->101`, `125->132`, `175-176`, `183->186`, `193->198`, `254`, `270`, `277`, `291-292`)
    assert (
        await _trigger_evaluators.evaluate_trigger(
            tc1,
            SimpleNamespace(id=6, trigger_type="indicator", condition_json="{}", created_at=datetime.now(timezone.utc)),
        )
        == "invalid"
    )
    assert (
        _trigger_evaluators.check_macro_event(
            SimpleNamespace(id=1), {"event_time": (now + timedelta(minutes=30)).isoformat()}
        )
        is False
    )
    assert (
        await _trigger_evaluators._resolve_trigger_symbol(
            SimpleNamespace(analysis=SimpleNamespace(symbol="XAUUSD"), asset_analysis_id=None), {}, risk_ports.trigger
        )
        == "XAUUSD"
    )
    risk_ports.trigger.analyses.pop(55, None)
    assert (
        await _trigger_evaluators._resolve_trigger_symbol(
            SimpleNamespace(analysis=None, asset_analysis_id=55), {}, risk_ports.trigger
        )
        is None
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc3, SimpleNamespace(id=1), {"detail": "no price tokens here", "symbol": "EURUSD"}
        )
        == "invalid"
    )
    risk_ports.trigger.price_bars["EURUSD"] = SimpleNamespace(timestamp=now, close=1.20, volume=20.0)
    tc_mt5_ask = tc_mod.TriggerChecker(
        settings={},
        execution_service=SimpleNamespace(mt5=SimpleNamespace(get_current_price=lambda _s: _const_coro({"ask": 1.09}))),
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc_mt5_ask,
            SimpleNamespace(id=1),
            {"price": 1.10, "direction": "below", "symbol": "EURUSD", "min_volume": 10},
        )
        is True
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc_mt5_ask, SimpleNamespace(id=1), {"price": 1.10, "direction": "other", "symbol": "EURUSD"}
        )
        is False
    )
    tc_mt5_none = tc_mod.TriggerChecker(
        settings={},
        execution_service=SimpleNamespace(mt5=SimpleNamespace(get_current_price=lambda _s: _const_coro(None))),
    )
    assert (
        await _trigger_evaluators.check_price_level(
            tc_mt5_none, SimpleNamespace(id=1), {"price": 1.25, "direction": "below", "symbol": "EURUSD"}
        )
        is True
    )
    risk_ports.trigger.indicator_rows["MACD"] = SimpleNamespace(
        timestamp=now, value_json=json.dumps({"macd": 0.5, "custom": 0.9})
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1),
            {"indicator": "MACD", "field": "custom", "symbol": "EURUSD", "direction": "above", "threshold": 0.5},
        )
        is True
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1),
            {"indicator": "MACD", "field": "missing_f", "symbol": "EURUSD", "direction": "above", "threshold": 0.4},
        )
        is True
    )
    risk_ports.trigger.indicator_rows["STOCH"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"k": 82}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "STOCH", "symbol": "EURUSD", "direction": "above", "threshold": 70}
        )
        is True
    )
    risk_ports.trigger.indicator_rows["ADX"] = SimpleNamespace(timestamp=now, value_json=json.dumps({"only": None}))
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=1), {"indicator": "ADX", "symbol": "EURUSD", "direction": "above", "threshold": 10}
        )
        is False
    )

    # _trigger_actions: MarketSnapshotService, RingBufferHub, DB bar, preplanned, per_asset + reactive_graph + check_invalidation + force_close + cancel_pending
    import monika.application.graph.reactive_graph as rg_mod
    import monika.application.services.market_snapshot_service as mss_mod
    import monika.domain.market.candle_ring_buffer as rbh_mod

    monkeypatch.setattr(
        mss_mod.MarketSnapshotService,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(get_snapshot=lambda *_a: SimpleNamespace(close=1.15))),
    )
    risk_ports.provider.role_clients["decision_trigger_validator"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"is_still_valid": False, "invalidation_risk": 4})
    )
    assert (
        await _trigger_actions.validate_non_exit_trigger_with_decision_model(
            tc1,
            SimpleNamespace(id=10, symbol="EURUSD", trigger_type="price_level", condition_json="{}", created_at=now),
            risk_ports.trigger,
        )
        is False
    )

    monkeypatch.setattr(
        mss_mod.MarketSnapshotService,
        "get_instance",
        classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("mss fail"))),
    )
    monkeypatch.setattr(
        rbh_mod.RingBufferHub,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(get_latest_candles=lambda *_a: [{"close": 1.15}])),
    )
    risk_ports.provider.role_clients["decision_trigger_validator"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"is_still_valid": True})
    )
    assert (
        await _trigger_actions.validate_non_exit_trigger_with_decision_model(
            tc1,
            SimpleNamespace(id=11, symbol="EURUSD", trigger_type="price_level", condition_json="{}", created_at=now),
            risk_ports.trigger,
        )
        is True
    )

    monkeypatch.setattr(
        rbh_mod.RingBufferHub, "get_instance", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("rbh fail")))
    )
    risk_ports.trigger.price_bar_error = RuntimeError("px err")
    monkeypatch.setattr(
        tc1, "validate_trigger_with_decision_model", lambda *a, **k: _err_coro(RuntimeError("jev outer"))
    )
    assert (
        await _trigger_actions.validate_non_exit_trigger_with_decision_model(
            tc1,
            SimpleNamespace(id=12, symbol="EURUSD", trigger_type="price_level", condition_json="{}", created_at=now),
            risk_ports.trigger,
        )
        is True
    )
    assert (
        await _trigger_actions.validate_non_exit_trigger_with_decision_model(
            tc1,
            SimpleNamespace(
                id=13, analysis=None, symbol=None, trigger_type="price_level", condition_json="{}", created_at=now
            ),
            risk_ports.trigger,
        )
        is True
    )
    risk_ports.trigger.price_bar_error = None
    risk_ports.trigger.price_bars["EURUSD"] = SimpleNamespace(timestamp=now, close=1.18, volume=10.0)
    monkeypatch.setattr(
        tc1,
        "validate_trigger_with_decision_model",
        lambda *a, **k: tc_mod.TriggerChecker.validate_trigger_with_decision_model(tc1, *a, **k),
    )
    assert (
        await _trigger_actions.validate_non_exit_trigger_with_decision_model(
            tc1,
            SimpleNamespace(id=14, symbol="EURUSD", trigger_type="price_level", condition_json="{}", created_at=now),
            risk_ports.trigger,
        )
        is True
    )

    # dispatch_fired_trigger_actions: user alert + error, plain user alert without note/reanalysis (`99->101, 103, 107->111`), preplanned + error
    reanalyzed: list[str] = []
    risk_ports.notif.alert_error = None
    await _trigger_actions.dispatch_fired_trigger_actions(
        tc1,
        SimpleNamespace(
            id=19,
            asset_analysis_id=None,
            condition_json=json.dumps({"is_user_alert": True, "price": 1.1, "note": "", "trigger_reanalysis": False}),
        ),
        "EURUSD",
        risk_ports.trigger,
        reanalyzed,
    )
    risk_ports.notif.alert_error = RuntimeError("alert fail")
    pa_mock = SimpleNamespace(
        run_one=lambda *_a, **_k: _const_coro(
            {"decision": "buy", "analysis_id": 9, "confidence": 0.9, "stop_loss": 1.0, "take_profit": 1.2}
        )
    )
    tc_act = tc_mod.TriggerChecker(
        settings={"trading": {"auto_execute": True}},
        per_asset_stage=pa_mock,
        execution_service=SimpleNamespace(
            execute_preplanned_order=lambda **_k: _const_coro(SimpleNamespace(summary=lambda: "OK"))
        ),
        cycle_scheduler=SimpleNamespace(_cycle_lock=None, _mt5=None),
    )
    risk_ports.trigger.emit_error = RuntimeError("emit fail")
    await _trigger_actions.dispatch_fired_trigger_actions(
        tc_act,
        SimpleNamespace(
            id=20,
            asset_analysis_id=5,
            condition_json=json.dumps(
                {
                    "is_user_alert": True,
                    "price": 1.1,
                    "note": "Watch",
                    "trigger_reanalysis": True,
                    "preplanned_order": {"side": "buy"},
                }
            ),
        ),
        "EURUSD",
        risk_ports.trigger,
        reanalyzed,
    )
    await asyncio.sleep(0)

    # Cancel pending background task via stop
    tc_act._spawn_background_reanalysis("EURUSD")
    tc_act.stop()

    # preplanned raises + condition_json dict + truthy preplanned (`137-142`) + None symbol / no per_asset
    tc_act._execution_service = SimpleNamespace(
        execute_preplanned_order=lambda **_k: _err_coro(RuntimeError("pp fail"))
    )
    await _trigger_actions.dispatch_fired_trigger_actions(
        tc_act,
        SimpleNamespace(id=21, asset_analysis_id=5, condition_json={"preplanned_order": {"side": "buy"}}),
        "EURUSD",
        risk_ports.trigger,
        reanalyzed,
    )
    await _trigger_actions.dispatch_fired_trigger_actions(
        tc_act,
        SimpleNamespace(id=24, asset_analysis_id=5, condition_json={"preplanned_order": {"side": "buy"}}),
        None,
        risk_ports.trigger,
        reanalyzed,
    )
    await asyncio.sleep(0)

    # _per_asset reanalysis: auto_execute=True (rg fails) + proposal kb & notif errors; then auto_execute=False
    monkeypatch.setattr(
        rg_mod,
        "get_reactive_graph",
        lambda: SimpleNamespace(ainvoke=lambda *a, **k: _err_coro(RuntimeError("rg boom"))),
    )
    risk_ports.notif.kb_error = RuntimeError("kb fail")
    risk_ports.notif.prop_error = RuntimeError("prop fail")
    await _trigger_actions.dispatch_fired_trigger_actions(
        tc_act,
        SimpleNamespace(id=22, asset_analysis_id=5, condition_json="{bad"),
        "GBPUSD",
        risk_ports.trigger,
        reanalyzed,
    )
    tc_act.settings["trading"]["auto_execute"] = False
    tc_act._cycle_scheduler = cs_stub
    await _trigger_actions.dispatch_fired_trigger_actions(
        tc_act,
        SimpleNamespace(id=23, asset_analysis_id=5, condition_json="{}"),
        "USDJPY",
        risk_ports.trigger,
        reanalyzed,
    )

    # _background_reanalysis branches
    tc_no_pa = tc_mod.TriggerChecker(settings={})
    await _trigger_actions.dispatch_fired_trigger_actions(
        tc_no_pa,
        SimpleNamespace(id=25, asset_analysis_id=5, condition_json={"preplanned_order": {"side": "buy"}}),
        "EURUSD",
        risk_ports.trigger,
        reanalyzed,
    )
    await tc_no_pa._background_reanalysis("EURUSD")
    tc_act._cycle_scheduler = None
    await tc_act._background_reanalysis("EURUSD")
    tc_act._per_asset = SimpleNamespace(run_one=lambda *a, **k: _err_coro(RuntimeError("bg boom")))
    await tc_act._background_reanalysis("EURUSD")

    # check_invalidation_conditions: full coverage of live tick fail -> DB bar stale/bad/valid, structured above/hold & text buy/sell/ValueError, alert cooldown, warn fail, auto_close False/fail
    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(id=1, symbol="NONE", opened_at=now),
        SimpleNamespace(
            id=2, symbol="STALE", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=2, opened_at=now
        ),
        SimpleNamespace(
            id=3, symbol="BADPX", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=3, opened_at=now
        ),
        SimpleNamespace(
            id=4, symbol="BADINV", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=4, opened_at=now
        ),
        SimpleNamespace(
            id=5, symbol="TXTSELL", direction="sell", entry_price=1.1, volume=0.1, mt5_ticket=5, opened_at=now
        ),
        SimpleNamespace(
            id=6, symbol="UNPARSE", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=6, opened_at=now
        ),
        SimpleNamespace(id=7, symbol="COOL", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=7, opened_at=now),
        SimpleNamespace(
            id=9, symbol="NOBAR", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=9, opened_at=now
        ),
        SimpleNamespace(
            id=10, symbol="STRABV", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=10, opened_at=now
        ),
        SimpleNamespace(
            id=11, symbol="STRHLD", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=11, opened_at=now
        ),
        SimpleNamespace(
            id=12, symbol="NOINV", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=12, opened_at=now
        ),
        SimpleNamespace(
            id=13, symbol="TXTBUY", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=13, opened_at=now
        ),
        SimpleNamespace(
            id=14, symbol="TXTBUYBAD", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=14, opened_at=now
        ),
        SimpleNamespace(
            id=15, symbol="TXTSELLBAD", direction="sell", entry_price=1.1, volume=0.1, mt5_ticket=15, opened_at=now
        ),
        SimpleNamespace(
            id=16, symbol="TXTHOLD", direction="hold", entry_price=1.1, volume=0.1, mt5_ticket=16, opened_at=now
        ),
        SimpleNamespace(
            id=17, symbol="TXTSELLBIG", direction="sell", entry_price=1.1, volume=0.1, mt5_ticket=17, opened_at=now
        ),
        SimpleNamespace(
            id=18, symbol="TXTBUYNO", direction="buy", entry_price=1.1, volume=0.1, mt5_ticket=18, opened_at=now
        ),
    ]
    risk_ports.trigger.actionable_before = {
        "STALE": SimpleNamespace(invalidation_price=1.0, invalidation_direction="below", invalidation="below 1.0"),
        "BADPX": SimpleNamespace(invalidation_price=1.0, invalidation_direction="below", invalidation="below 1.0"),
        "BADINV": SimpleNamespace(invalidation_price=float("nan"), invalidation_direction="below", invalidation="nan"),
        "TXTSELL": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="closes above 1.15"
        ),
        "UNPARSE": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="close below 999999"
        ),
        "COOL": SimpleNamespace(invalidation_price=1.05, invalidation_direction="below", invalidation="below 1.05"),
        "NOBAR": SimpleNamespace(invalidation_price=1.05, invalidation_direction="below", invalidation="below 1.05"),
        "STRABV": SimpleNamespace(invalidation_price=1.15, invalidation_direction="above", invalidation="above 1.15"),
        "STRHLD": SimpleNamespace(invalidation_price=1.15, invalidation_direction="hold", invalidation="hold"),
        "NOINV": SimpleNamespace(invalidation_price=None, invalidation_direction=None, invalidation=None),
        "TXTBUY": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="close below 1.09"
        ),
        "TXTBUYBAD": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="close below ,"
        ),
        "TXTSELLBAD": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="close above ,"
        ),
        "TXTHOLD": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="close below 1.09"
        ),
        "TXTSELLBIG": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="closes above 1,000,000"
        ),
        "TXTBUYNO": SimpleNamespace(
            invalidation_price=None, invalidation_direction=None, invalidation="close below 1.09"
        ),
    }
    risk_ports.trigger.price_bars["STALE:H1"] = SimpleNamespace(
        timestamp=(now - timedelta(days=3)).replace(tzinfo=None), close=1.0
    )
    risk_ports.trigger.price_bars["BADPX:H1"] = SimpleNamespace(timestamp=now, close=0.0)
    risk_ports.trigger.price_bars["BADINV:H1"] = SimpleNamespace(timestamp=now, close=1.0)
    risk_ports.trigger.price_bars["TXTSELL:H1"] = SimpleNamespace(timestamp=now, close=1.20)
    risk_ports.trigger.price_bars["UNPARSE:H1"] = SimpleNamespace(timestamp=now, close=1.0)
    risk_ports.trigger.price_bars["COOL:H1"] = SimpleNamespace(timestamp=now, close=1.0)
    risk_ports.trigger.price_bars["STRABV:H1"] = SimpleNamespace(timestamp=now, close=1.20)
    risk_ports.trigger.price_bars["STRHLD:H1"] = SimpleNamespace(timestamp=now, close=1.20)
    risk_ports.trigger.price_bars["NOINV:H1"] = SimpleNamespace(timestamp=now, close=1.20)
    risk_ports.trigger.price_bars["TXTBUY:H1"] = SimpleNamespace(timestamp=now, close=1.05)
    risk_ports.trigger.price_bars["TXTBUYBAD:H1"] = SimpleNamespace(timestamp=now, close=1.05)
    risk_ports.trigger.price_bars["TXTSELLBAD:H1"] = SimpleNamespace(timestamp=now, close=1.20)
    risk_ports.trigger.price_bars["TXTHOLD:H1"] = SimpleNamespace(timestamp=now, close=1.05)
    risk_ports.trigger.price_bars["TXTSELLBIG:H1"] = SimpleNamespace(timestamp=now, close=1.20)
    risk_ports.trigger.price_bars["TXTBUYNO:H1"] = SimpleNamespace(timestamp=now, close=1.15)
    risk_ports.trigger.configs["invalidation_alerted_7"] = (now - timedelta(hours=1)).replace(tzinfo=None).isoformat()
    risk_ports.trigger.configs["invalidation_alerted_5"] = "bad-dt"

    tc_inv = tc_mod.TriggerChecker(
        settings={"trading": {"position_review": {"auto_close_on_invalidation": True}}},
        execution_service=SimpleNamespace(
            mt5=SimpleNamespace(get_tick=lambda _s: _err_coro(RuntimeError("tick err"))),
            close_position_by_ticket=lambda **_k: _err_coro(RuntimeError("inv close err")),
        ),
    )
    risk_ports.notif.warn_error = RuntimeError("warn fail")
    inv_alerts = await tc_inv.check_invalidation_conditions()
    risk_ports.notif.warn_error = None
    assert len(inv_alerts) == 4

    # Empty tick (`256->264`), tick without ask/bid (`259->264`), auto_close False (`405`), live ask tick, mt5_inst=None
    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(
            id=8, symbol="TXTSELL", direction="sell", entry_price=1.2, volume=0.1, mt5_ticket=8, opened_at=now
        ),
    ]
    risk_ports.trigger.actionable_before["TXTSELL"] = SimpleNamespace(
        invalidation_price=None, invalidation_direction=None, invalidation="above 1.15"
    )
    tc_inv_no_auto = tc_mod.TriggerChecker(
        settings={"trading": {"position_review": {"auto_close_on_invalidation": False}}},
        execution_service=SimpleNamespace(mt5=SimpleNamespace(get_tick=lambda _s: _const_coro(None))),
    )
    assert len(await tc_inv_no_auto.check_invalidation_conditions()) == 1
    tc_inv_no_auto._execution_service = SimpleNamespace(
        mt5=SimpleNamespace(get_tick=lambda _s: _const_coro({"other": 1}))
    )
    assert len(await tc_inv_no_auto.check_invalidation_conditions()) == 1
    tc_inv._execution_service = SimpleNamespace(mt5=SimpleNamespace(get_tick=lambda _s: _const_coro({"ask": 1.25})))
    assert len(await tc_inv.check_invalidation_conditions()) == 1
    tc_inv._execution_service = None
    assert len(await tc_inv.check_invalidation_conditions()) == 1

    # handle_force_close & handle_cancel_pending_order & fire_trigger
    risk_ports.trigger.open_positions_by_status["open"] = []
    t_fc = SimpleNamespace(id=30, asset_analysis_id=50, trigger_type="force_close", condition_json="{}")
    assert await _trigger_actions.handle_force_close(tc_inv, t_fc) is True  # empty -> True

    # naive clock (`429`), paper pos with mt5_ticket and _execution_service=None (`456->489`), close_res success=False, exec raises, live non-paper mt5_ticket=None + _execution_service=None
    monkeypatch.setattr(tc_mod.clock, "now", lambda: now.replace(tzinfo=None))
    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(mt5_ticket=123, is_paper=True, symbol="EURUSD", status="open", closed_at=None)
    ]
    risk_ports.trigger.paper_trades_by_status[(50, "open")] = []
    assert await _trigger_actions.handle_force_close(tc_inv, t_fc) is True
    monkeypatch.setattr(tc_mod.clock, "now", lambda: now)

    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(mt5_ticket=None, is_paper=False, symbol="EURUSD")
    ]
    assert await _trigger_actions.handle_force_close(tc_no_pa, t_fc) is False
    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(mt5_ticket=124, is_paper=False, symbol="EURUSD")
    ]
    assert await _trigger_actions.handle_force_close(tc_no_pa, t_fc) is False
    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(mt5_ticket=None, is_paper=True, symbol="EURUSD", status="open", closed_at=None)
    ]
    assert await _trigger_actions.handle_force_close(tc_no_pa, t_fc) is True
    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(mt5_ticket=83, is_paper=False, symbol="EURUSD")
    ]
    tc_inv._execution_service = SimpleNamespace(close_position_by_ticket=lambda *a, **k: _const_coro({"success": True}))
    assert await _trigger_actions.handle_force_close(tc_inv, t_fc) is True

    tc_inv._execution_service = SimpleNamespace(
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": False, "error": "nope"})
    )
    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(mt5_ticket=82, is_paper=False, symbol="EURUSD")
    ]
    assert await _trigger_actions.handle_force_close(tc_inv, t_fc) is False

    tc_inv._execution_service = SimpleNamespace(
        close_position_by_ticket=lambda *a, **k: _err_coro(RuntimeError("fc boom"))
    )
    assert await _trigger_actions.handle_force_close(tc_inv, t_fc) is False

    risk_ports.trigger.open_positions_by_status["open"] = [
        SimpleNamespace(mt5_ticket=81, is_paper=True, analysis_id=50, symbol="EURUSD")
    ]
    risk_ports.trigger.paper_trades_by_status[(50, "open")] = [
        SimpleNamespace(
            id=1,
            symbol="EURUSD",
            analysis_id=50,
            direction="buy",
            entry_price=1.10,
            stop_loss=1.05,
            initial_stop_loss=None,
            risk_pct=1.0,
            initial_risk_pct=None,
        ),
        SimpleNamespace(
            id=2,
            symbol="NOBAR",
            analysis_id=51,
            direction="sell",
            entry_price=1.10,
            stop_loss=1.15,
            initial_stop_loss=None,
            risk_pct=1.0,
            initial_risk_pct=None,
        ),
    ]
    tc_inv._execution_service = SimpleNamespace(
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": True, "paper_record_id": 99})
    )
    assert await _trigger_actions.handle_force_close(tc_inv, t_fc) is True
    assert risk_ports.trigger.paper_trades_by_status[(50, "open")][1].accounting_status == "invalid_exit_price"

    # cancel pending order failure / success / paper / no-exec / no-adapter / analysis_id=None
    risk_ports.trigger.open_positions_by_status["pending"] = [SimpleNamespace(mt5_ticket=91, is_paper=False)]
    tc_inv._execution_service = SimpleNamespace(
        broker_adapter=SimpleNamespace(cancel_order=lambda _t: _err_coro(RuntimeError("cancel boom")))
    )
    assert await _trigger_actions.handle_cancel_pending_order(tc_inv, t_fc) is False
    risk_ports.trigger.open_positions_by_status["pending"] = [
        SimpleNamespace(mt5_ticket=92, is_paper=True, status="pending", closed_at=None),
        SimpleNamespace(mt5_ticket=93, is_paper=False, status="pending", closed_at=None),
    ]
    risk_ports.trigger.paper_trades_by_status[(50, "pending")] = [
        SimpleNamespace(status="pending", exit_reason="", closed_at=None)
    ]
    tc_inv._execution_service = SimpleNamespace(
        broker_adapter=SimpleNamespace(cancel_order=lambda _t: _const_coro({"success": True}))
    )
    assert await _trigger_actions.handle_cancel_pending_order(tc_inv, t_fc) is True
    tc_inv._execution_service = None
    assert (
        await _trigger_actions.handle_cancel_pending_order(
            tc_inv, SimpleNamespace(id=31, asset_analysis_id=None, trigger_type="cancel_pending", condition_json="{}")
        )
        is False
    )
    tc_inv._execution_service = SimpleNamespace(broker_adapter=None)
    assert (
        await _trigger_actions.handle_cancel_pending_order(
            tc_inv, SimpleNamespace(id=32, asset_analysis_id=None, trigger_type="cancel_pending", condition_json="{}")
        )
        is False
    )

    # fire_trigger analysis None + invalid JSON
    risk_ports.trigger.analyses.clear()
    assert (
        await _trigger_actions.fire_trigger(
            risk_ports.trigger.tx,
            SimpleNamespace(id=40, asset_analysis_id=999, trigger_type="time", condition_json="{bad"),
        )
        is None
    )

    # run_once triggering invalid, expired, jev invalidated, force_close false, cancel_pending false, eval exception, cancel ok + fired_count > 0
    risk_ports.trigger.pending = [
        SimpleNamespace(id=1, trigger_type="time", asset_analysis_id=None, condition_json="{bad", created_at=now),
        SimpleNamespace(
            id=2,
            trigger_type="news",
            asset_analysis_id=None,
            condition_json="{}",
            created_at=(now - timedelta(hours=100)).replace(tzinfo=None),
        ),
        SimpleNamespace(
            id=3,
            trigger_type="price_level",
            asset_analysis_id=None,
            condition_json=json.dumps({"price": 1.0, "direction": "above", "symbol": "TXTSELL", "timeframe": "H1"}),
            created_at=datetime.now(timezone.utc),
        ),
        SimpleNamespace(
            id=4,
            trigger_type="force_close",
            asset_analysis_id=50,
            condition_json=json.dumps({"fire_at": now.isoformat()}),
            created_at=now,
        ),
        SimpleNamespace(
            id=5,
            trigger_type="cancel_pending",
            asset_analysis_id=50,
            condition_json=json.dumps({"fire_at": now.isoformat()}),
            created_at=now,
        ),
        SimpleNamespace(
            id=6,
            trigger_type="cancel_pending",
            asset_analysis_id=51,
            condition_json=json.dumps({"fire_at": now.isoformat(), "symbol": "EURUSD"}),
            created_at=now,
        ),
        SimpleNamespace(id=7, trigger_type="raise", asset_analysis_id=None, condition_json="{}", created_at=now),
    ]
    risk_ports.trigger.open_positions_by_status["open"] = []
    risk_ports.trigger.open_positions_by_status["pending"] = [SimpleNamespace(mt5_ticket=91, is_paper=False)]
    risk_ports.provider.role_clients["decision_trigger_validator"] = SimpleNamespace(
        classify_json=lambda **_k: _const_coro({"is_still_valid": False, "invalidation_risk": 4})
    )
    tc_run = tc_mod.TriggerChecker(
        settings={"trading": {"auto_execute": False}}, execution_service=SimpleNamespace(broker_adapter=None)
    )
    orig_eval = tc_run._evaluate_trigger

    async def _eval_swallow(tr):
        if tr.id == 4:
            return True
        if tr.id == 7:
            raise RuntimeError("eval boom")
        return await orig_eval(tr)

    monkeypatch.setattr(tc_run, "_evaluate_trigger", _eval_swallow)
    monkeypatch.setattr(tc_run, "_handle_force_close", lambda _t: _const_coro(False))
    monkeypatch.setattr(tc_run, "check_invalidation_conditions", lambda: _const_coro([]))
    orig_cancel_action = _trigger_actions.handle_cancel_pending_order

    async def _cancel_seq(chk, tr):
        if tr.id == 6:
            return True
        return await orig_cancel_action(chk, tr)

    monkeypatch.setattr(_trigger_actions, "handle_cancel_pending_order", _cancel_seq)
    r_once = await tc_run.run_once()
    assert r_once["fired"] == 1

    # start loop (recovery ok + fired=0 + normal while exit `190->198, 194, 198->exit, 201->206`; plus recovery timeout + wait_for timeout -> stop)
    tc_loop2 = tc_mod.TriggerChecker(settings={}, recovery_event=None)
    monkeypatch.setattr(tc_loop2, "run_once", lambda: setattr(tc_loop2, "_running", False) or _const_coro({"fired": 0}))

    async def _wf_break(coro, timeout):
        coro.close()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_break)
    await tc_loop2.start()

    tc_loop3 = tc_mod.TriggerChecker(settings={}, recovery_event=asyncio.Event())
    monkeypatch.setattr(tc_loop3, "run_once", lambda: setattr(tc_loop3, "_running", False) or _const_coro({"fired": 0}))
    wf3_calls = 0

    async def _wf3_exit(coro, timeout):
        nonlocal wf3_calls
        coro.close()
        wf3_calls += 1
        if wf3_calls == 1:
            return True  # recovery succeeds -> 194
        raise asyncio.TimeoutError()  # sleep wait times out -> catches TimeoutError -> while self._running False -> 198->exit!

    monkeypatch.setattr(asyncio, "wait_for", _wf3_exit)
    await tc_loop3.start()
    tc_loop = tc_mod.TriggerChecker(settings={}, recovery_event=asyncio.Event())
    step = 0

    async def _wf_tc(coro, timeout):
        nonlocal step
        coro.close()
        step += 1
        if step in (1, 2):
            raise asyncio.TimeoutError()
        tc_loop.stop()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_tc)
    rc = 0

    async def _tc_once():
        nonlocal rc
        rc += 1
        if rc == 1:
            return {"fired": 2}
        raise RuntimeError("loop err")

    monkeypatch.setattr(tc_loop, "run_once", _tc_once)
    await tc_loop.start()


@pytest.mark.asyncio
async def test_flash_crash_detector_and_order_reconciler_full_coverage(risk_ports, monkeypatch):
    from monika.application.scheduler import flash_crash_detector as fc_mod
    from monika.application.scheduler import order_reconciler as or_mod
    import monika.application.agent.estop as estop_mod
    import monika.application.analysis.strategies.decay_monitor as dm_mod
    import monika.core.primitives.event_bus as eb_mod

    now = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(fc_mod.clock, "now", lambda: now)
    monkeypatch.setattr(or_mod.clock, "now", lambda: now)
    monkeypatch.setattr(estop_mod, "get_estop_file_path", lambda: risk_ports.tmp_path / "ESTOP")
    monkeypatch.setattr(estop_mod, "get_estop_candidate_paths", lambda: [risk_ports.tmp_path / "ESTOP"])

    fc_mod._risk_store()
    or_mod._trade_store()

    # === FlashCrashDetector ===
    fc = fc_mod.FlashCrashDetector(
        settings={
            "trading": {
                "asset_universe": ["EURUSD"],
                "quant_universe": ["GBPUSD", ""],
                "risk": {"flash_crash": {"symbol_rules": {"GBPUSD": {"atr_multiplier": 2.0, "min_pct_move": 1.0}}}},
            }
        }
    )
    fc.set_breakeven_callback(lambda **k: None)
    fc.set_breakeven_callback(lambda **k: _noop_coro(), mt5_client=SimpleNamespace())
    assert fc.get_symbol_thresholds("GBPUSD") == (2.0, 1.0)
    assert fc.get_symbol_thresholds("UNKNOWN_PAIR") == (5.0, 2.0)

    # get_latest_atr error
    risk_ports.risk.atr_error = RuntimeError("atr err")
    assert await fc.get_latest_atr(risk_ports.risk.tx, "EURUSD") is None
    risk_ports.risk.atr_error = None

    # load_persisted_blocks (empty, active naive/aware, expired, bad iso, delete/commit error)
    risk_ports.risk.prefix_rows = [
        ("flash_crash_blocked_EMPTY", None),
        ("flash_crash_blocked_EURUSD", (now + timedelta(minutes=10)).replace(tzinfo=None).isoformat()),
        ("flash_crash_blocked_OLD", (now - timedelta(minutes=10)).isoformat()),
        ("flash_crash_blocked_BAD", "not-iso"),
    ]
    await fc.load_persisted_blocks(risk_ports.risk.tx)
    assert "flash_crash_blocked_OLD" in risk_ports.risk.deleted_keys
    risk_ports.risk.prefix_rows = []
    await fc.load_persisted_blocks(risk_ports.risk.tx)  # empty expired -> commit
    risk_ports.risk.prefix_error = RuntimeError("prefix err")
    await fc.load_persisted_blocks(risk_ports.risk.tx)
    risk_ports.risk.prefix_error = None

    # ensure_blocks_loaded
    await fc.ensure_blocks_loaded()  # already loaded
    fc._persisted_loaded = False
    risk_ports.risk.tx_initialized = False
    await fc.ensure_blocks_loaded()
    risk_ports.risk.tx_initialized = True
    await fc.ensure_blocks_loaded()
    fc._persisted_loaded = False
    await fc.ensure_blocks_loaded(session_factory=risk_ports.risk.open_tx)

    # is_symbol_blocked tz branches
    fc._blocked_symbols["NZDUSD"] = (now + timedelta(minutes=5)).replace(tzinfo=None)
    assert fc.is_symbol_blocked("NZDUSD") is True
    monkeypatch.setattr(fc_mod.clock, "now", lambda: now.replace(tzinfo=None))
    fc._blocked_symbols["AUDUSD"] = now + timedelta(minutes=5)
    assert fc.is_symbol_blocked("AUDUSD") is True
    fc._blocked_symbols["EXP"] = now - timedelta(minutes=1)
    assert fc.is_symbol_blocked("EXP") is False
    monkeypatch.setattr(fc_mod.clock, "now", lambda: now)

    # record_tick
    assert fc.record_tick("EURUSD", -1.0) is False
    assert fc.record_tick("EURUSD", 1.10, now_ts=100.0) is False
    assert fc.record_tick("EURUSD", 1.20, atr_h1=0.001, now_ts=135.0) is False  # old point pruned > 30s -> len < 2
    assert fc.record_tick("EURUSD", 1.25, atr_h1=0.001, now_ts=136.0) is True
    assert fc.record_tick("EURUSD", 1.25, atr_h1=None, now_ts=137.0) is True

    # check() full branches
    fc.enabled = False
    assert await fc.check(risk_ports.risk.tx) == []
    fc.enabled = True
    fc._persisted_loaded = False
    fc._blocked_symbols.clear()
    risk_ports.risk.open_pos_syms_error = RuntimeError("open sym err")
    risk_ports.risk.atr_by_symbol = {"EURUSD": 0.0, "GBPUSD": 0.005}
    risk_ports.risk.candles_by_key[("GBPUSD", "M5")] = [
        FlashCrashCandlePoint(open=1.20, high=1.30, low=1.20, close=1.20)
    ]
    risk_ports.risk.upsert_error = RuntimeError("up err")
    risk_ports.risk.audit_error = RuntimeError("aud err")
    monkeypatch.setattr(
        fc_mod, "get_event_bus", lambda: SimpleNamespace(publish=lambda _e: _err_coro(RuntimeError("bus err")))
    )
    fc.notifier = SimpleNamespace(send=lambda _m: _err_coro(RuntimeError("notif err")))
    alerts = await fc.check(risk_ports.risk.tx)
    assert len(alerts) == 1

    # notifier.send_critical + M15 current_price <= 0 + already blocked + outer error
    fc.notifier = SimpleNamespace(send_critical=lambda _m: _noop_coro())
    risk_ports.risk.open_pos_syms_error = None
    risk_ports.risk.open_position_symbols = ["GBPUSD", "BADSYM", "ZEROCPX"]
    risk_ports.risk.atr_by_symbol["BADSYM"] = None
    risk_ports.risk.atr_by_symbol["ZEROCPX"] = 0.001
    risk_ports.risk.candles_by_key[("ZEROCPX", "M15")] = [FlashCrashCandlePoint(open=0.0, high=1.0, low=0.0, close=0.0)]
    await fc.check(risk_ports.risk.tx)
    risk_ports.risk.upsert_error = None

    # _protect_open_positions all price sources & BE tighten BUY/SELL + error
    fc.execution_service = SimpleNamespace(get_current_price=lambda _s: _const_coro((1.15, 1.16)))
    risk_ports.risk.open_positions = [
        SimpleNamespace(symbol="EURUSD", mt5_ticket=None),
        SimpleNamespace(symbol="EURUSD", mt5_ticket=1, direction="buy", entry_price=None, sl=1.0),
        SimpleNamespace(symbol="EURUSD", mt5_ticket=2, direction="buy", entry_price=1.10, sl=1.05, tp=1.20),
    ]
    await fc._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)

    fc.execution_service = SimpleNamespace(
        get_current_price=lambda _s: _const_coro({"bid": 1.05, "ask": 1.06}),
        mt5=SimpleNamespace(get_current_price=lambda _s: _const_coro({"bid": 1.05, "ask": 1.06})),
    )
    risk_ports.risk.open_positions = [
        SimpleNamespace(symbol="EURUSD", mt5_ticket=3, direction="sell", entry_price=1.10, sl=1.15, tp=1.00)
    ]
    await fc._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)

    fc.execution_service = SimpleNamespace(get_current_price=lambda _s: _err_coro(RuntimeError("p1")))
    fc._mt5 = SimpleNamespace(get_current_price=lambda _s: _err_coro(RuntimeError("p2")))
    risk_ports.risk.open_positions = [
        SimpleNamespace(
            symbol="EURUSD", mt5_ticket=4, direction="buy", entry_price=1.10, sl=1.05, tp=1.20, current_price="bad_px"
        )
    ]
    await fc._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)

    fc._mt5 = SimpleNamespace(get_current_price=lambda _s: _const_coro(1.15))
    fc._breakeven_callback = lambda **_k: _err_coro(RuntimeError("cb boom"))
    await fc._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)

    # on_tick FlashCrashDetector (disabled, empty symbol, blocked, bad price, stale _tick_history replaced, min_pct filtered by ATR, fallback direct quarantine + commit err)
    fc.enabled = False
    await fc.on_tick(SimpleNamespace(symbol="EURUSD"))
    fc.enabled = True
    await fc.on_tick(SimpleNamespace(symbol=""))
    await fc.on_tick(SimpleNamespace(symbol="EURUSD", last=-1))
    await fc.on_tick(SimpleNamespace(symbol="GBPUSD", last=1.25))  # blocked
    fc._blocked_symbols.clear()
    fc._tick_history = {"EURUSD": "corrupt_non_deque"}  # replaced with deque
    await fc.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now.replace(tzinfo=None), bid=1.10, ask=1.12))
    risk_ports.risk.atr_by_symbol["EURUSD"] = 10.0  # > move_pct filter -> returns early
    await fc.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=1), bid=1.20, ask=1.22))

    # Direct sub-second quarantine when check() returns [] & upsert fails & publish fails
    risk_ports.risk.atr_by_symbol["EURUSD"] = 0.001
    risk_ports.risk.candles_by_key.clear()
    risk_ports.risk.upsert_error = RuntimeError("cfg err")
    await fc.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=2), bid=1.25, ask=1.25))
    risk_ports.risk.upsert_error = None

    # === OrderReconciler & _order_reconciler_helpers ===
    rec_ex = SimpleNamespace(
        mt5="ex_mt5",
        _closing_tickets={888},
        gate=SimpleNamespace(update_risk_state=lambda *a, **k: _err_coro(RuntimeError("gate err"))),
        effect_gate=SimpleNamespace(require_reconciliation=lambda _r: None, mark_reconciled=lambda: None),
    )
    rec = or_mod.OrderReconciler(settings={"trading": {"dry_run": False}}, execution_service=rec_ex, dry_run=None)
    assert rec.dry_run is False and rec.is_running is True

    # get_terminal_orders / get_terminal_positions via broker_adapter, mt5_client, errors, none, disconnected fail-closed
    rec.broker_adapter = SimpleNamespace(get_orders=lambda: _const_coro([]), get_positions=lambda: _const_coro([]))
    assert await rec.get_terminal_orders() == [] and await rec.get_terminal_positions() == []
    rec.broker_adapter = SimpleNamespace(
        get_orders=lambda: _const_coro([]),
        get_positions=lambda: _const_coro([]),
        is_connected=lambda: _const_coro(False),
    )
    assert await rec.get_terminal_orders() is None and await rec.get_terminal_positions() is None
    rec.broker_adapter = SimpleNamespace(
        get_orders=lambda: _const_coro([{"ticket": 1}]),
        get_positions=lambda: _const_coro([{"ticket": 2}]),
        is_connected=lambda: _const_coro(False),
    )
    assert len(await rec.get_terminal_orders() or []) == 1 and len(await rec.get_terminal_positions() or []) == 1
    rec.broker_adapter = SimpleNamespace(
        get_orders=lambda: _err_coro(RuntimeError("o err")), get_positions=lambda: _err_coro(RuntimeError("p err"))
    )
    assert await rec.get_terminal_orders() is None and await rec.get_terminal_positions() is None
    rec.broker_adapter = None
    rec.mt5_client = SimpleNamespace(get_orders=lambda: _const_coro([]), get_open_positions=lambda: _const_coro([]))
    assert await rec.get_terminal_orders() == [] and await rec.get_terminal_positions() == []
    rec.mt5_client = SimpleNamespace(
        get_orders=lambda: _const_coro([]),
        get_open_positions=lambda: _const_coro([]),
        is_connected=lambda: _const_coro(False),
    )
    assert await rec.get_terminal_orders() is None and await rec.get_terminal_positions() is None
    rec.mt5_client = None
    assert await rec.get_terminal_orders() == [] and await rec.get_terminal_positions() == []

    # reconcile_orders: Case 1 (ACCEPTED + PARTIALLY_FILLED), Case 2 (FILLED -> create pos + TradePlan legs + sync err), Case 3 (grace, deal history adapters + gateway + fail, order history expired/state=5/fail, MID_ORDER_AMBIGUOUS + estop, cancelled)
    class _FakeOrder:
        def __init__(self, **kw):
            self.id = kw["id"]
            self.symbol = kw.get("symbol", "EURUSD")
            self.direction = kw.get("direction", "buy")
            self.status = kw["status"]
            self.mt5_ticket = kw.get("mt5_ticket")
            self.client_order_id = kw.get("client_order_id")
            self.requested_volume = kw.get("requested_volume", 1.0)
            self.requested_price = kw.get("requested_price", 1.10)
            self.filled_volume = kw.get("filled_volume", 0.0)
            self.analysis_id = kw.get("analysis_id")
            self.created_at = kw.get("created_at")
            self.updated_at = kw.get("updated_at")
            self.is_paper = kw.get("is_paper")

        def transition_to(self, new_st, **_kw):
            self.status = new_st
            return SimpleNamespace(state=new_st.value)

    monkeypatch.setattr(
        or_mod, "get_event_bus", lambda: SimpleNamespace(publish=lambda _e: _err_coro(RuntimeError("eb err")))
    )
    o1 = _FakeOrder(id="o1", status=or_mod.OrderStatus.SUBMITTED, mt5_ticket=101, requested_volume=1.0)
    o2 = _FakeOrder(
        id="o2",
        status=or_mod.OrderStatus.ACCEPTED,
        client_order_id="cid-2",
        mt5_ticket=None,
        requested_volume=0.5,
        analysis_id=10,
    )
    o_grace = _FakeOrder(
        id="o3",
        status=or_mod.OrderStatus.SUBMITTED,
        mt5_ticket=103,
        created_at=(now - timedelta(seconds=5)).replace(tzinfo=None),
    )
    o_deals = _FakeOrder(
        id="o4",
        status=or_mod.OrderStatus.SUBMITTED,
        mt5_ticket=104,
        created_at=(now - timedelta(hours=2)).replace(tzinfo=None),
        analysis_id=11,
    )
    o_exp = _FakeOrder(id="o5", status=or_mod.OrderStatus.ACCEPTED, mt5_ticket=105, created_at=now - timedelta(hours=2))
    o_amb = _FakeOrder(
        id="o6", status=or_mod.OrderStatus.SUBMITTED, mt5_ticket=106, created_at=now - timedelta(hours=2)
    )

    risk_ports.trade.inflight_orders = [o1, o2, o_grace, o_deals, o_exp, o_amb]
    risk_ports.trade.trade_plans[(10, None)] = SimpleNamespace(
        status="PENDING_PROBE",
        legs=[SimpleNamespace(status="pending", position_id=None, actual_entry=None, filled_at=None)],
    )
    risk_ports.broker_gw.deals_by_ticket[104] = [SimpleNamespace(price=1.12, profit=25.0, volume=0.5, sl=1.08, tp=1.20)]
    risk_ports.trade.add_outcome_error = RuntimeError("out err")

    # Configure different adapters per test
    rec.mt5_client = SimpleNamespace(
        _run=lambda: None,
        get_order_history=lambda t: _const_coro([{"state": 5}]) if t == 105 else _const_coro([]),
    )
    monkeypatch.setattr(estop_mod, "arm_estop", lambda **_k: (_ for _ in ()).throw(RuntimeError("estop fail")))

    term_orders = [
        {"ticket": "bad_t"},
        {"ticket": 101, "client_order_id": "c1", "price_open": 1.11, "volume_initial": 1.0, "volume_current": 0.6},
    ]
    term_positions = [
        {"ticket": "bad_p", "identifier": "bad_i"},
        {"ticket": 202, "identifier": 999, "comment": "cid-2", "price_open": 1.15, "volume": 0.5, "sl": 1.1, "tp": 1.2},
    ]
    ord_stats = await rec.reconcile_orders(risk_ports.trade.tx, term_orders, term_positions)
    assert (
        ord_stats["orders_accepted"] == 1
        and ord_stats["orders_partially_filled"] == 1
        and ord_stats["orders_filled"] == 2
    )

    # Additional missing order branches: deal_fetch_failed, hist_fetch_failed, cancelled state, broker_adapter deal/hist adapters
    o_derr = _FakeOrder(
        id="o7", status=or_mod.OrderStatus.ACCEPTED, mt5_ticket=107, created_at=now - timedelta(hours=2)
    )
    risk_ports.trade.inflight_orders = [o_derr]
    rec.broker_adapter = SimpleNamespace(get_deal_history=lambda _t: _err_coro(RuntimeError("deal err")))
    await rec.reconcile_orders(risk_ports.trade.tx, [], [])

    rec.broker_adapter = SimpleNamespace(
        get_deals=lambda _t: _const_coro([]), get_order_history=lambda _t: _err_coro(RuntimeError("hist err"))
    )
    await rec.reconcile_orders(risk_ports.trade.tx, [], [])

    rec.broker_adapter = None
    rec.mt5_client = SimpleNamespace(
        get_deal_history=lambda _t: _const_coro([]), get_order_history=lambda _t: _const_coro([])
    )
    await rec.reconcile_orders(risk_ports.trade.tx, [], [])

    # TradePlan error on FILLED
    risk_ports.trade.inflight_orders = [
        _FakeOrder(id="o8", status=or_mod.OrderStatus.ACCEPTED, mt5_ticket=108, analysis_id=12)
    ]
    risk_ports.trade.trade_plan_error = RuntimeError("tp fail")
    await rec.reconcile_orders(risk_ports.trade.tx, [], [{"ticket": 108, "price_open": 1.1, "volume": 0.1}])
    risk_ports.trade.trade_plan_error = None
    risk_ports.trade.add_outcome_error = None

    # Cover reconciliation.interval_seconds (117->119) + reconciliation_interval_seconds + foreign node pending order (294)
    rec_explicit = or_mod.OrderReconciler(
        settings={"execution": {"reconciliation": {"interval_seconds": 10}}}, execution_service=rec_ex, dry_run=False
    )
    assert rec_explicit.interval_seconds == 10.0
    rec_fallback = or_mod.OrderReconciler(
        settings={"execution": {"reconciliation_interval_seconds": 12}}, execution_service=rec_ex, dry_run=False
    )
    assert rec_fallback.interval_seconds == 12.0
    risk_ports.trade.inflight_orders = []
    monkeypatch.setattr(or_mod, "detect_foreign_node_tag", lambda _s, o: "zzzz" if o.get("ticket") == 9901 else None)
    monkeypatch.setattr(or_mod, "handle_foreign_node_detected", lambda *_a, **_kw: _noop_coro())
    await rec.reconcile_orders(risk_ports.trade.tx, [{"ticket": 9901, "symbol": "EURUSD"}], [])

    # reconcile_positions: paper skip, None ticket, closing_tickets skip, external close (deals+outcome+decay), modified sl/tp/vol, untracked adopt (buy, sell, type=0, type=1, invalid dir)
    p_paper = SimpleNamespace(id=1, is_paper=True, mt5_ticket=1)
    p_notkt = SimpleNamespace(id=2, is_paper=False, mt5_ticket=None)
    p_closing = SimpleNamespace(id=3, is_paper=False, mt5_ticket=888)
    p_closed_ext = SimpleNamespace(
        id=4,
        is_paper=False,
        mt5_ticket=401,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        sl=1.05,
        tp=1.20,
        opened_at=now.replace(tzinfo=None),
        pnl=None,
        analysis_id=20,
    )
    p_mod = SimpleNamespace(
        id=5,
        is_paper=False,
        mt5_ticket=402,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        sl=1.05,
        tp=1.20,
        volume=0.1,
    )

    risk_ports.trade.positions_by_status["open"] = [p_paper, p_notkt, p_closing, p_closed_ext, p_mod]
    risk_ports.trade.analyses[20] = SimpleNamespace(
        confluence_score=8,
        priced_in_score=2,
        confidence=0.8,
        was_debate_modified=True,
        decision_source="edge",
        source_strategy_id="s1",
    )
    rec.broker_adapter = SimpleNamespace(
        get_deals=lambda _t: _const_coro([SimpleNamespace(profit=12.0, reason="sl", price=1.12)]),
        get_account_info=lambda: _const_coro({"equity": 10000}),
    )
    monkeypatch.setattr(
        dm_mod,
        "get_strategy_decay_monitor",
        lambda: SimpleNamespace(
            record_trade_outcome=lambda **_k: None, save_to_db=lambda _s: _err_coro(RuntimeError("dm fail"))
        ),
    )

    pos_stats = await rec.reconcile_positions(
        risk_ports.trade.tx,
        [
            {"ticket": "bad_t"},
            {"ticket": 402, "sl": 1.06, "tp": 1.25, "volume": 0.2},
            {"ticket": 501, "symbol": "GBPUSD", "type": 0, "volume": 0.1, "price_open": 1.25},
            {"ticket": 502, "symbol": "USDJPY", "type": 1, "volume": 0.1, "price_open": 140.0},
            {"ticket": 503, "symbol": "AUDUSD", "type": 9, "direction": None},  # unknown dir fail-closed
        ],
    )
    assert (
        pos_stats["positions_closed"] == 1
        and pos_stats["positions_modified"] == 1
        and pos_stats["untracked_adopted"] == 2
    )

    # Also test broker_adapter.get_deal_history error + mt5_client._run deal gateway fallback + get_account_info error in reconcile_positions
    rec.broker_adapter = SimpleNamespace(
        get_deal_history=lambda _t: _err_coro(RuntimeError("gd fail")),
        get_account_info=lambda: _err_coro(RuntimeError("acc fail")),
    )
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(
            id=6,
            is_paper=False,
            mt5_ticket=403,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.0,
            tp=1.2,
            opened_at=None,
            pnl=None,
            analysis_id=None,
        )
    ]
    await rec.reconcile_positions(risk_ports.trade.tx, [])

    rec.broker_adapter = None
    rec.mt5_client = SimpleNamespace(_run=lambda: None, get_account_info=lambda: _const_coro({"equity": 9000}))
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(
            id=7,
            is_paper=False,
            mt5_ticket=404,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.0,
            tp=1.2,
            opened_at=now,
            pnl=None,
            analysis_id=None,
        )
    ]
    await rec.reconcile_positions(risk_ports.trade.tx, [])

    # reconcile_once: terminal_unavailable, external session + advisory locked/unlocked, new session + pending_action_manager ok & err
    monkeypatch.setattr(rec, "get_terminal_orders", lambda: _const_coro(None))
    assert (await rec.reconcile_once())["reason"] == "terminal_unavailable"

    monkeypatch.setattr(rec, "get_terminal_orders", lambda: _const_coro([]))
    monkeypatch.setattr(rec, "get_terminal_positions", lambda: _const_coro([]))
    risk_ports.trade.advisory_locked = False
    assert (await rec.reconcile_once(session=risk_ports.trade.tx))["reason"] == "advisory_lock_unavailable"
    assert (await rec.reconcile_once())["reason"] == "advisory_lock_unavailable"

    risk_ports.trade.advisory_locked = True
    rec.mt5_client = SimpleNamespace(
        pending_action_manager=SimpleNamespace(
            reconcile_at_boot=lambda _c: _noop_coro(), has_ambiguous_actions=lambda: False
        )
    )
    assert "orders_checked" in await rec.reconcile_once(session=risk_ports.trade.tx)

    rec.mt5_client = SimpleNamespace(
        pending_action_manager=SimpleNamespace(reconcile_at_boot=lambda _c: _err_coro(RuntimeError("pam fail")))
    )
    await rec.reconcile_once()

    # Additional FlashCrashDetector & OrderReconciler / _order_reconciler_helpers missing branches
    fc2 = fc_mod.FlashCrashDetector(
        settings={
            "trading": {
                "asset_universe": ["EURUSD"],
                "risk": {"flash_crash": {"symbol_rules": {"EURUSD": {"atr_multiplier": 10.0, "min_pct_move": 10.0}}}},
            }
        }
    )
    fc2.enabled = False
    assert fc2.is_symbol_blocked("EURUSD") is False
    fc2.enabled = True
    # small move -> is_flash_crash=False (`281->238`) + exception per symbol (`367-368`) + notifier=None (`331->350`) + send_critical error (`344-345`)
    risk_ports.risk.atr_by_symbol = {"EURUSD": 1.0, "CRASHSYM": 0.001, "ERRSYM": 0.001}
    risk_ports.risk.candles_by_key[("EURUSD", "M15")] = [
        FlashCrashCandlePoint(open=1.10, high=1.101, low=1.10, close=1.10)
    ]
    risk_ports.risk.candles_by_key[("CRASHSYM", "M15")] = [
        FlashCrashCandlePoint(open=1.00, high=1.20, low=1.00, close=1.00)
    ]
    fc2.settings["trading"]["asset_universe"] = ["EURUSD", "CRASHSYM", "ERRSYM"]
    orig_candles = risk_ports.risk.list_recent_candles_since
    monkeypatch.setattr(
        risk_ports.risk,
        "list_recent_candles_since",
        lambda *, symbol, timeframe, since, tx: (
            _err_coro(RuntimeError("c err"))
            if symbol == "ERRSYM"
            else orig_candles(symbol=symbol, timeframe=timeframe, since=since, tx=tx)
        ),
    )
    fc2.notifier = SimpleNamespace(send_critical=lambda _m: _err_coro(RuntimeError("crit")))
    await fc2.check(risk_ports.risk.tx)
    fc2.notifier = SimpleNamespace()
    fc2._blocked_symbols.clear()
    await fc2.check(risk_ports.risk.tx)
    fc2.notifier = None
    fc2._blocked_symbols.clear()
    await fc2.check(risk_ports.risk.tx)
    monkeypatch.setattr(risk_ports.risk, "list_recent_candles_since", orig_candles)

    # _protect_open_positions remaining branches (`399->410`, `407`, `414`, `424->429`, `436->444`, `439->444`, `440->444`, `451->453`, `458-459`)
    fc2.execution_service = None
    fc2._mt5 = SimpleNamespace(get_current_price=lambda _s: _const_coro({"bid": 1.05, "ask": 1.06}))
    sync_be: list[float] = []
    fc2._breakeven_callback = lambda ticket, sl, tp, requested_by: sync_be.append(sl)
    risk_ports.risk.open_positions = [
        SimpleNamespace(symbol="EURUSD", mt5_ticket=1, direction="buy", entry_price=1.10, sl=1.11, tp=1.20),
        SimpleNamespace(symbol="EURUSD", mt5_ticket=2, direction="sell", entry_price=1.10, sl=1.09, tp=1.00),
        SimpleNamespace(symbol="EURUSD", mt5_ticket=3, direction="sell", entry_price=1.10, sl=1.15, tp=1.00),
        SimpleNamespace(symbol="EURUSD", mt5_ticket=4, direction="buy", entry_price=1.10, sl=1.05, tp=1.20),
    ]
    # buy with current_price=1.05 <= entry, sell with current_price=1.06 < entry and sl=1.09 <= entry
    await fc2._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)
    assert sync_be == [1.10]

    fc2._mt5 = SimpleNamespace(get_current_price=lambda _s: _err_coro(RuntimeError("x")))
    risk_ports.risk.open_positions = [
        SimpleNamespace(
            symbol="EURUSD", mt5_ticket=5, direction="buy", entry_price=1.10, sl=1.05, tp=1.20, current_price=None
        )
    ]
    await fc2._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)

    fc2.execution_service = SimpleNamespace(get_current_price=lambda _s: _const_coro(1.15))
    risk_ports.risk.open_positions = [
        SimpleNamespace(symbol="EURUSD", mt5_ticket=6, direction="buy", entry_price=1.10, sl=1.12, tp=1.20)
    ]
    await fc2._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)
    risk_ports.risk.open_positions = [
        SimpleNamespace(
            symbol="EURUSD", mt5_ticket=5, direction="buy", entry_price=1.10, sl=1.05, tp=1.20, current_price=None
        )
    ]
    await fc2._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)

    orig_list_open = risk_ports.risk.list_open_positions
    monkeypatch.setattr(risk_ports.risk, "list_open_positions", lambda **kw: _err_coro(RuntimeError("lop err")))
    await fc2._protect_open_positions(risk_ports.risk.tx, "EURUSD", now)
    monkeypatch.setattr(risk_ports.risk, "list_open_positions", orig_list_open)

    # on_tick remaining branches (`485`, `500`, `512->exit`, `521->exit`, `548-551`)
    fc3 = fc_mod.FlashCrashDetector(settings={"trading": {"asset_universe": ["EURUSD"]}})
    await fc3.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now - timedelta(minutes=30), last=1.10))
    await fc3.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now, last=1.101)
    )  # old popped (`500`) + len < 2 or small move (`512->exit`)
    await fc3.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=1), last=1.102)
    )  # len>=2, small move (`512->exit`)

    # alerts non-empty inside on_tick (`521->exit`) & publish raises (`548-549`) & outer session raises (`550-551`)
    risk_ports.risk.atr_by_symbol["EURUSD"] = 0.001
    risk_ports.risk.candles_by_key[("EURUSD", "M15")] = [FlashCrashCandlePoint(open=1.0, high=1.3, low=1.0, close=1.0)]
    await fc3.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=2), last=1.30))

    fc4 = fc_mod.FlashCrashDetector(settings={"trading": {"asset_universe": ["EURUSD"]}})
    risk_ports.risk.candles_by_key.clear()
    monkeypatch.setattr(
        eb_mod, "get_event_bus", lambda: SimpleNamespace(publish=lambda _e: _err_coro(RuntimeError("bus2")))
    )
    await fc4.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now, last=1.00))
    await fc4.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=1), last=1.30))

    fc4._blocked_symbols.clear()
    monkeypatch.setattr(fc_mod, "get_session", lambda **kw: _err_ctx(RuntimeError("sess fail")))
    await fc4.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=now + timedelta(seconds=2), last=1.50))
    monkeypatch.undo()
    monkeypatch.setattr(fc_mod.clock, "now", lambda: now)
    monkeypatch.setattr(or_mod.clock, "now", lambda: now)
    monkeypatch.setattr(estop_mod, "get_estop_file_path", lambda: risk_ports.tmp_path / "ESTOP")
    monkeypatch.setattr(estop_mod, "get_estop_candidate_paths", lambda: [risk_ports.tmp_path / "ESTOP"])
    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: risk_ports.tmp_path)

    # OrderReconciler & _order_reconciler_helpers remaining branches
    rec_min = or_mod.OrderReconciler(settings=None, execution_service=None, dry_run=True, recovery_event=None)
    assert rec_min.dry_run is True

    o_part_same = _FakeOrder(
        id="o9", status=or_mod.OrderStatus.PARTIALLY_FILLED, mt5_ticket=201, requested_volume=1.0, filled_volume=0.4
    )
    o_part_noop = _FakeOrder(
        id="o9b", status=or_mod.OrderStatus.ACCEPTED, mt5_ticket=209, requested_volume=1.0, filled_volume=0.0
    )
    o_cid_miss = _FakeOrder(
        id="o10", status=or_mod.OrderStatus.CANCELLED, client_order_id="miss-cid", mt5_ticket=None, requested_volume=1.0
    )
    o_exist = _FakeOrder(
        id="o11",
        status=or_mod.OrderStatus.ACCEPTED,
        mt5_ticket=202,
        analysis_id=None,
        created_at=now - timedelta(hours=2),
    )
    o_noplan = _FakeOrder(
        id="o12",
        status=or_mod.OrderStatus.ACCEPTED,
        mt5_ticket=203,
        analysis_id=99,
        created_at=now - timedelta(hours=2),
    )
    o_doneplan = _FakeOrder(
        id="o13",
        status=or_mod.OrderStatus.ACCEPTED,
        mt5_ticket=204,
        analysis_id=100,
        created_at=now - timedelta(hours=2),
    )

    risk_ports.trade.pos_by_order["o11"] = SimpleNamespace(id=777)
    risk_ports.trade.trade_plans[(100, None)] = SimpleNamespace(
        status="ACTIVE", legs=[SimpleNamespace(status="filled")]
    )
    risk_ports.trade.inflight_orders = [o_part_same, o_part_noop, o_cid_miss, o_exist, o_noplan, o_doneplan]
    rec_min.mt5_client = SimpleNamespace(get_order_history=lambda _t: _const_coro([SimpleNamespace(state="other")]))

    await rec_min.reconcile_orders(
        risk_ports.trade.tx,
        [
            {"ticket": None, "client_order_id": None},
            {"ticket": 209, "volume_initial": 1.0, "volume_current": 1.0},
            {"ticket": 201, "volume_initial": 1.0, "volume_current": 0.6},
        ],
        [
            {"ticket": None, "identifier": None, "comment": "other-cmt"},
            {"ticket": 202, "price_open": 1.1, "volume": 0.1},
            {"ticket": 203, "price_open": 1.1, "volume": 0.1},
            {"ticket": 204, "price_open": 1.1, "volume": 0.1},
        ],
    )

    # missing_terminal_order with naive now_dt + existing_pos None (`92->93, 123`) + gate (`145->153, 148->153`) + hist state 5/1 (`180->182, 182->194`)
    monkeypatch.setattr(or_mod.clock, "now", lambda: now.replace(tzinfo=None))
    rec_min.broker_adapter = SimpleNamespace(
        get_deals=lambda _t: _const_coro([SimpleNamespace(price=1.1, profit=5.0, volume=0.1)])
    )
    from monika.application.scheduler import _order_reconciler_helpers as orh_mod

    orig_create_pos = risk_ports.trade.create_position_record
    monkeypatch.setattr(
        risk_ports.trade,
        "create_position_record",
        lambda **kw: _const_coro(
            SimpleNamespace(id=889, opened_at=None, closed_at=now, sl=1.0, tp=1.2, mt5_ticket=kw.get("broker_ticket"))
        ),
    )
    await orh_mod.reconcile_missing_terminal_order(
        rec_min,
        risk_ports.trade.tx,
        risk_ports.trade,
        _FakeOrder(
            id="o_ext_none_gate",
            status=or_mod.OrderStatus.ACCEPTED,
            mt5_ticket=301,
            analysis_id=20,
            created_at=now - timedelta(hours=2),
        ),
        301,
        {
            "orders_filled": 0,
            "orders_cancelled": 0,
            "delta_classification": {k.value: 0 for k in or_mod.ReconciliationDeltaType},
        },
    )
    rec_min.execution_service = SimpleNamespace(gate=None)
    await orh_mod.reconcile_missing_terminal_order(
        rec_min,
        risk_ports.trade.tx,
        risk_ports.trade,
        _FakeOrder(
            id="o_ext_no_gate",
            status=or_mod.OrderStatus.ACCEPTED,
            mt5_ticket=301,
            analysis_id=20,
            created_at=now - timedelta(hours=2),
        ),
        301,
        {
            "orders_filled": 0,
            "orders_cancelled": 0,
            "delta_classification": {k.value: 0 for k in or_mod.ReconciliationDeltaType},
        },
    )
    rec_min.execution_service = SimpleNamespace(gate=SimpleNamespace(update_risk_state=lambda *_a, **_k: _noop_coro()))
    await orh_mod.reconcile_missing_terminal_order(
        rec_min,
        risk_ports.trade.tx,
        risk_ports.trade,
        _FakeOrder(
            id="o_ext_with_gate",
            status=or_mod.OrderStatus.ACCEPTED,
            mt5_ticket=301,
            analysis_id=20,
            created_at=now - timedelta(hours=2),
        ),
        301,
        {
            "orders_filled": 0,
            "orders_cancelled": 0,
            "delta_classification": {k.value: 0 for k in or_mod.ReconciliationDeltaType},
        },
    )
    monkeypatch.setattr(risk_ports.trade, "create_position_record", orig_create_pos)
    risk_ports.trade.pos_by_order["o_ext_existing"] = SimpleNamespace(id=890)
    await orh_mod.reconcile_missing_terminal_order(
        rec_min,
        risk_ports.trade.tx,
        risk_ports.trade,
        _FakeOrder(
            id="o_ext_existing",
            status=or_mod.OrderStatus.ACCEPTED,
            mt5_ticket=301,
            analysis_id=20,
            created_at=now - timedelta(hours=2),
        ),
        301,
        {
            "orders_filled": 0,
            "orders_cancelled": 0,
            "delta_classification": {k.value: 0 for k in or_mod.ReconciliationDeltaType},
        },
    )
    # Without deals + no execution_service -> 214->216; plus mt5_client hist SimpleNamespace(state=5) & state=1 (`180->182, 182->194`)
    rec_min.execution_service = None
    rec_min.broker_adapter = None
    rec_min.mt5_client = None
    await orh_mod.reconcile_missing_terminal_order(
        rec_min,
        risk_ports.trade.tx,
        risk_ports.trade,
        _FakeOrder(
            id="o_amb_noex", status=or_mod.OrderStatus.SUBMITTED, mt5_ticket=None, created_at=now - timedelta(hours=2)
        ),
        None,
        {
            "orders_filled": 0,
            "orders_cancelled": 0,
            "delta_classification": {k.value: 0 for k in or_mod.ReconciliationDeltaType},
        },
    )
    rec_min.mt5_client = SimpleNamespace(get_order_history=lambda _t: _const_coro([SimpleNamespace(state=5)]))
    await orh_mod.reconcile_missing_terminal_order(
        rec_min,
        risk_ports.trade.tx,
        risk_ports.trade,
        _FakeOrder(
            id="o_hist_exp", status=or_mod.OrderStatus.ACCEPTED, mt5_ticket=302, created_at=now - timedelta(hours=2)
        ),
        302,
        {
            "orders_filled": 0,
            "orders_cancelled": 0,
            "delta_classification": {k.value: 0 for k in or_mod.ReconciliationDeltaType},
        },
    )
    rec_min.mt5_client = SimpleNamespace(get_order_history=lambda _t: _const_coro([SimpleNamespace(state=1)]))
    await orh_mod.reconcile_missing_terminal_order(
        rec_min,
        risk_ports.trade.tx,
        risk_ports.trade,
        _FakeOrder(
            id="o_hist_can", status=or_mod.OrderStatus.ACCEPTED, mt5_ticket=303, created_at=now - timedelta(hours=2)
        ),
        303,
        {
            "orders_filled": 0,
            "orders_cancelled": 0,
            "delta_classification": {k.value: 0 for k in or_mod.ReconciliationDeltaType},
        },
    )
    monkeypatch.setattr(or_mod.clock, "now", lambda: now)

    # reconcile_positions remaining branches (`330->335`, `435`) + reconcile_once `508->518, 511->518, 513->518`
    risk_ports.trade.has_outcome_ids = {701, 705}
    risk_ports.trade.pos_by_ticket[599] = SimpleNamespace(id=999)
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(
            id=701,
            is_paper=False,
            mt5_ticket=701,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.0,
            tp=1.2,
            opened_at=now,
            pnl=10.0,
            analysis_id=None,
        ),
        SimpleNamespace(
            id=702,
            is_paper=False,
            mt5_ticket=702,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.05,
            tp=1.20,
            volume=0.1,
            opened_at=now,
            pnl=None,
            analysis_id=None,
        ),
        SimpleNamespace(
            id=705,
            is_paper=False,
            mt5_ticket=705,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.0,
            tp=1.2,
            opened_at=now,
            pnl=10.0,
            analysis_id=None,
        ),
    ]
    rec_min.execution_service = SimpleNamespace(gate=None, _closing_tickets=set(), effect_gate=None)
    await rec_min.reconcile_positions(
        risk_ports.trade.tx,
        [
            {"ticket": None},
            {"ticket": 702, "sl": 1.05, "tp": 1.20, "volume": 0.1},  # unmodified
            {"ticket": 599, "direction": "buy", "symbol": "EURUSD"},  # already found via find_position_by_ticket
            {"ticket": 598, "direction": "SELL", "symbol": "EURUSD", "volume": 0.1, "price_open": 1.1},  # 435
        ],
    )
    rec_min.execution_service = None
    risk_ports.trade.positions_by_status["open"] = [
        SimpleNamespace(
            id=703,
            is_paper=False,
            mt5_ticket=703,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.0,
            tp=1.2,
            opened_at=now,
            pnl=None,
            analysis_id=None,
        )
    ]
    monkeypatch.setattr(
        risk_ports.trade, "has_trade_outcome_for_position", lambda **_k: _err_coro(RuntimeError("hto fail"))
    )
    await rec_min.reconcile_positions(risk_ports.trade.tx, [])

    # reconcile_once pam branches: no pam (508->518), ambiguous (511->518), no effect_gate (513->518)
    monkeypatch.setattr(rec_min, "get_terminal_orders", lambda: _const_coro([]))
    monkeypatch.setattr(rec_min, "get_terminal_positions", lambda: _const_coro([]))
    rec_min.mt5_client = None
    await rec_min.reconcile_once(session=risk_ports.trade.tx)
    rec_min.mt5_client = SimpleNamespace(
        pending_action_manager=SimpleNamespace(
            reconcile_at_boot=lambda _c: _noop_coro(), has_ambiguous_actions=lambda: True
        )
    )
    await rec_min.reconcile_once(session=risk_ports.trade.tx)
    rec_min.mt5_client = SimpleNamespace(
        pending_action_manager=SimpleNamespace(
            reconcile_at_boot=lambda _c: _noop_coro(), has_ambiguous_actions=lambda: False
        )
    )
    await rec_min.reconcile_once(session=risk_ports.trade.tx)

    # OrderReconciler.start recovery ok (`414`) & stats zero (`421->433`)
    rec_l2 = or_mod.OrderReconciler(settings={}, recovery_event=asyncio.Event(), execution_service=None)
    wf_or2 = 0

    async def _wf_or2(coro, timeout):
        nonlocal wf_or2
        coro.close()
        wf_or2 += 1
        if wf_or2 == 1:
            return True  # recovery ok!
        rec_l2.stop()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_or2)
    monkeypatch.setattr(rec_l2, "reconcile_once", lambda: _const_coro({"orders_accepted": 0}))
    await rec_l2.start()

    # OrderReconciler.start without recovery_event (`410->418`)
    rec_l3 = or_mod.OrderReconciler(settings={}, recovery_event=None, execution_service=None)

    async def _wf_or3(coro, timeout):
        coro.close()
        rec_l3.stop()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_or3)
    monkeypatch.setattr(rec_l3, "reconcile_once", lambda: _const_coro({}))
    await rec_l3.start()

    # OrderReconciler.start & stop loops
    rec_l = or_mod.OrderReconciler(settings={}, recovery_event=asyncio.Event(), execution_service=rec_ex)
    wf = 0

    async def _wf_or(coro, timeout):
        nonlocal wf
        coro.close()
        wf += 1
        if wf in (1, 2):
            raise asyncio.TimeoutError()
        rec_l.stop()
        return True

    monkeypatch.setattr(asyncio, "wait_for", _wf_or)
    pass_or = 0

    async def _or_once():
        nonlocal pass_or
        pass_or += 1
        if pass_or == 1:
            return {"orders_accepted": 1}
        raise RuntimeError("rec boom")

    monkeypatch.setattr(rec_l, "reconcile_once", _or_once)
    await rec_l.start()
    assert rec_l.is_running is False


@pytest.mark.asyncio
async def test_trailing_stop_sqlalchemy_session_branches_100(
    risk_ports: Any, db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover _trailing_stop_evaluators.py Phase 1.5 isolated-tx branches under real SQLAlchemy AsyncSession."""
    from contextlib import asynccontextmanager

    from monika.application.analytics import paper_tracker as pt_mod
    from monika.application.scheduler import _trailing_stop_evaluators as tse_mod
    from monika.application.scheduler import trailing_stop_manager as tsm_mod

    @asynccontextmanager
    async def _db_ctx():
        yield db_session

    monkeypatch.setattr(tsm_mod, "get_session", _db_ctx)
    monkeypatch.setattr(
        pt_mod, "PaperTracker", lambda _s: SimpleNamespace(update_paper_trade_sl=lambda *a: _noop_coro())
    )

    exec_svc = SimpleNamespace(
        dry_run=False,
        close_position_by_ticket=lambda *a, **k: _const_coro({"success": True}),
        modify_position_sl_tp=lambda *a, **k: _const_coro({"success": True}),
    )
    tsm = tsm_mod.TrailingStopManager(
        settings={
            "paper_trading": {"enabled": False},
            "trading": {"trailing_stop": {"enabled": True, "tp1_partial_close_pct": 0.5}},
        },
        execution_service=exec_svc,
    )

    # 1) Real SQLAlchemy session TP1 milestone -> isolated tx updates fresh_plan & filled probe leg (311-325)
    risk_ports.trade.atr_indicator = 0.005
    leg_probe = SimpleNamespace(leg_type="probe", status="filled", volume=0.3, allocated_lots=0.3)
    leg_other = SimpleNamespace(leg_type="scale", status="pending", volume=0.3, allocated_lots=0.3)
    plan_rec = SimpleNamespace(id=77, status="PROBE_FILLED", legs=[leg_probe, leg_other])
    risk_ports.trade.trade_plans[(901, "EURUSD")] = plan_rec
    pos_tp1 = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0900,
        tp=None,
        mt5_ticket=701,
        analysis_id=901,
        volume=1.0,
        is_paper=True,
        trailing_override_json=json.dumps({"trailing_pips": 1}),
    )
    await tse_mod.check_position(tsm, db_session, pos_tp1, current_price_override=1.1200)
    assert plan_rec.status == "PARTIAL_TP1_HIT"
    assert leg_probe.status == "tp_hit"
    assert leg_other.status == "pending"

    # 2) Isolated tx returns fresh_plan=None on second lookup (320->326)
    calls = {"n": 0}
    orig_get_plan = risk_ports.trade.get_latest_trade_plan_with_legs

    async def _vanishing_plan(**kw: Any) -> Any:
        calls["n"] += 1
        return plan_rec if calls["n"] == 1 else None

    plan_rec.status = "PROBE_FILLED"
    monkeypatch.setattr(risk_ports.trade, "get_latest_trade_plan_with_legs", _vanishing_plan)
    await tse_mod.check_position(tsm, db_session, pos_tp1, current_price_override=1.1200)
    monkeypatch.setattr(risk_ports.trade, "get_latest_trade_plan_with_legs", orig_get_plan)
    risk_ports.trade.trade_plans.clear()

    # 3) Real SQLAlchemy session live SL trail -> isolated tx updates PaperTracker SL (412-417)
    pos_live = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0500,
        tp=1.5000,
        mt5_ticket=702,
        analysis_id=902,
        volume=1.0,
        is_paper=False,
    )
    res_live = await tse_mod.check_position(tsm, db_session, pos_live, current_price_override=1.1300)
    assert res_live.get("symbol") == "EURUSD"


@pytest.mark.asyncio
async def test_position_supervisor_timeout_warning_and_blank_exception_format(caplog: pytest.LogCaptureFixture) -> None:
    """PositionSupervisor logs concise warning on TimeoutError and non-empty type name on blank Exception."""
    import logging
    from unittest.mock import AsyncMock
    from monika.application.scheduler.position_supervisor import PositionSupervisor

    ps_to = PositionSupervisor(
        mt5_client=SimpleNamespace(get_open_positions=AsyncMock(side_effect=TimeoutError())),
    )
    with caplog.at_level(logging.WARNING, logger="TradingAgent.Scheduler.PositionSupervisor"):
        await ps_to.poll_once()
    assert any(r.levelno == logging.WARNING and "Poll cycle timed out after 10.0s" in r.message for r in caplog.records)

    caplog.clear()
    ps_err = PositionSupervisor(
        mt5_client=SimpleNamespace(get_open_positions=AsyncMock(side_effect=RuntimeError())),
    )
    with caplog.at_level(logging.ERROR, logger="TradingAgent.Scheduler.PositionSupervisor"):
        await ps_err.poll_once()
    assert any(r.levelno == logging.ERROR and "Poll cycle error: RuntimeError" in r.message for r in caplog.records)

    # Evaluator blank TimeoutError() and non-blank RuntimeError("boom") formatting
    caplog.clear()
    ps_eval = PositionSupervisor(
        mt5_client=SimpleNamespace(
            is_connected=AsyncMock(return_value=True),
            get_open_positions=AsyncMock(return_value=[]),
            get_account_info=AsyncMock(return_value={"equity": 10000.0}),
        ),
    )

    async def _timeout_eval(_pos, _acct):
        raise TimeoutError()

    async def _msg_eval(_pos, _acct):
        raise RuntimeError("boom")

    ps_eval.register_evaluator("trailing_stop_manager", _timeout_eval)
    ps_eval.register_evaluator("guardian_boom", _msg_eval)
    with caplog.at_level(logging.WARNING, logger="TradingAgent.Scheduler.PositionSupervisor"):
        await ps_eval.poll_once()
    assert any("Evaluator 'trailing_stop_manager' raised error: TimeoutError" in r.message for r in caplog.records)
    assert any("Evaluator 'guardian_boom' raised error: RuntimeError: boom" in r.message for r in caplog.records)
