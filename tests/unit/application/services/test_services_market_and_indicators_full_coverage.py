from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
import threading
import time
from types import ModuleType
from typing import Any, AsyncGenerator, Mapping, Optional, Sequence

import numpy as np
import pandas as pd
import pytest

from monika.application.plugins.engine.engine import PluginEngine
from monika.application.services import (
    MarketDataService,
    MarketIntelService,
    PortfolioService,
    SystemStatusService,
)
from monika.application.services.market_data_service import (
    _extract_float,
    _get_yf_executor,
    _shutdown_yf_executor,
    _tf_to_yfinance_interval,
    _to_yfinance_symbol,
)
from monika.application.services.market_snapshot_service import MarketSnapshotService
from monika.application.services.market_structure_service import MarketStructureService
from monika.application.services.market_workspace_service import MarketWorkspaceService
from monika.application.services.order_flow_service import OrderFlowService
from monika.application.services.technical_indicator_service import TechnicalIndicatorService
from monika.application.services.vector_factor_service import VectorFactorService
from monika.application.services.workspace_chart import (
    evaluator as wc_eval,
    presets as wc_presets,
    serializer as wc_ser,
)
from monika.core.container import ServiceContainer, get_container
from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity
from monika.domain.indicators.smc.models import FVGData, LiquidityZoneData, OrderBlockData, StructureBreakData
from monika.domain.market.market_data_bus import MarketDataBus
from monika.domain.ports.auth_mcp_port import AlphaCatalogPort
from monika.domain.ports.indicator_store_port import MarketStructureStorePort, TechnicalIndicatorStorePort
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort
from monika.domain.ports.service_trading_store_port import ServiceTradingStorePort


class _FakeAlphaCatalog:
    def __init__(self) -> None:
        self.hydrated = 0

    def load_catalog_dict(self, catalog_path: Optional[Path] = None) -> dict[str, object]:
        return {"factors": []}

    def hydrate_factor_registry(self, catalog_path: Optional[Path] = None) -> int:
        self.hydrated += 1
        return 1

    def read_factor_source(self, file_path: Path) -> str:
        return ""

    def discover_factor_sources(self, factors_dir: Path) -> list[tuple[Path, str]]:
        return []

    def load_factor_compute(self, module_name: str, file_path: Path) -> object:
        return lambda df: pd.Series(0.0, index=df.index)


class _FakePositionRepo:
    def __init__(self, logs: Sequence[object]) -> None:
        self._logs = list(logs)

    async def get_recent_order_logs(self, *, limit: int = 50, action: Optional[str] = None) -> Sequence[object]:
        return self._logs[:limit]


class _FakeTradingStore:
    def __init__(self) -> None:
        self.order_logs: list[object] = [{"id": 1, "action": "BUY"}]

    def resolve_position_store(self, tx: object) -> Any:
        return _FakePositionRepo(self.order_logs)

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


class _FakeMarketStore:
    def __init__(self) -> None:
        self.db_ok: bool = True
        self.open_positions: list[PositionEntity] = []
        self.closed_positions: list[PositionEntity] = []
        self.metrics: dict[str, object] = {"total_trades": 1}
        self.orders: list[OrderEntity] = []
        self.ohlcv_rows: list[dict[str, object]] = []
        self.raise_ohlcv: bool = False
        self.calendar_rows: list[dict[str, object]] = []
        self.dom_books: list[object] = []
        self.order_flow_json: Optional[str] = None
        self.raise_order_flow: bool = False
        self.tech_rows: tuple[dict[str, object], bool] = ({}, False)
        self.tech_snapshot_fallback: dict[str, object] = {"RSI_14": 55.0}
        self.smc_snapshot: dict[str, object] = {}
        self.ws_bundle: dict[str, object] = {}
        self.ws_config: dict[str, object] = {}
        self.ws_db_bundle: dict[str, object] = {}
        self.saved_ws: list[tuple[str, Mapping[str, object]]] = []
        self.deleted_ws: list[str] = []

    async def probe_db_connectivity(self, *, tx: Optional[object] = None) -> bool:
        return self.db_ok

    async def get_open_positions(
        self, *, symbol: Optional[str] = None, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> list[PositionEntity]:
        return list(self.open_positions)

    async def get_closed_positions(
        self,
        *,
        limit: int = 50,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionEntity]:
        return list(self.closed_positions)

    async def get_portfolio_metrics(
        self, *, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> dict[str, object]:
        return dict(self.metrics)

    async def get_active_orders(
        self, *, symbol: Optional[str] = None, limit: int = 50, tx: Optional[object] = None
    ) -> list[OrderEntity]:
        return list(self.orders)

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
        if self.raise_ohlcv:
            raise RuntimeError("ohlcv store error")
        return list(self.ohlcv_rows)

    async def list_upcoming_calendar_events(
        self,
        *,
        as_of: datetime,
        currencies: Optional[Sequence[str]] = None,
        impact_levels: Optional[Sequence[str]] = None,
        limit: int = 20,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return list(self.calendar_rows)

    async def fetch_dom_books_for_client(self, symbol: str, *, broker_client: object) -> list[object]:
        return list(self.dom_books)

    async def get_latest_order_flow_json(
        self, symbol: str, *, as_of: Optional[datetime] = None, tx: Optional[object] = None
    ) -> Optional[str]:
        if self.raise_order_flow:
            raise RuntimeError("of err")
        return self.order_flow_json

    async def get_technical_indicators_snapshot_rows(
        self, symbol: str, timeframe: str, *, limit: int = 20, tx_opener: Optional[object] = None
    ) -> tuple[dict[str, object], bool]:
        return self.tech_rows

    async def get_market_structure_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        include_liquidity: bool = False,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        return dict(self.smc_snapshot)

    async def get_chart_workspace_bundle(
        self, *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return dict(self.ws_bundle)

    async def resolve_chart_workspace_config(
        self, symbol: str, *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return dict(self.ws_config)

    async def save_chart_workspace_preference(
        self, key: str, config: Mapping[str, object], *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> None:
        self.saved_ws.append((key, config))

    async def delete_chart_workspace_preference(
        self, key: str, *, tx: Optional[object] = None, tx_opener: Optional[object] = None
    ) -> None:
        self.deleted_ws.append(key)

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
        return dict(self.ws_db_bundle)


class _FakeStructureStore:
    def __init__(self, df: Optional[pd.DataFrame] = None) -> None:
        self.df = df
        self.raise_prune = False
        self.raise_save = False
        self.raise_rollback = False
        self.rollback_calls = 0

    @asynccontextmanager
    async def isolated_savepoint(self, tx: Optional[object] = None) -> AsyncGenerator[None, None]:
        yield None

    async def prune_old_data(
        self, symbol: str, timeframe: str, cutoff: datetime, *, tx: Optional[object] = None
    ) -> None:
        if self.raise_prune:
            raise RuntimeError("prune err")

    async def load_ohlcv(
        self, symbol: str, timeframe: str, *, limit: int = 500, tx: Optional[object] = None
    ) -> Optional[pd.DataFrame]:
        return self.df

    async def fetch_unfilled_fvgs(self, symbol: str, timeframe: str, *, tx: Optional[object] = None) -> list[FVGData]:
        return []

    async def fetch_unmitigated_order_blocks(
        self, symbol: str, timeframe: str, *, tx: Optional[object] = None
    ) -> list[OrderBlockData]:
        return []

    async def save_swings(
        self,
        symbol: str,
        timeframe: str,
        highs: pd.DataFrame,
        lows: pd.DataFrame,
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        if self.raise_save:
            raise RuntimeError("save err")
        return len(highs) + len(lows)

    async def save_sr_zones(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[Mapping[str, object]],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        return len(zones)

    async def save_liquidity(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[LiquidityZoneData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        return len(zones)

    async def save_fvg(
        self, symbol: str, timeframe: str, zones: Sequence[FVGData], *, commit: bool = True, tx: Optional[object] = None
    ) -> int:
        return len(zones)

    async def save_order_blocks(
        self,
        symbol: str,
        timeframe: str,
        blocks: Sequence[OrderBlockData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        return len(blocks)

    async def save_structure_breaks(
        self,
        symbol: str,
        timeframe: str,
        breaks: Sequence[StructureBreakData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        return len(breaks)

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        return None

    async def rollback_tx(self, tx: Optional[object] = None) -> None:
        self.rollback_calls += 1
        if self.raise_rollback:
            raise RuntimeError("rollback err")

    async def get_structure_snapshot(
        self, symbol: str, timeframe: str, *, as_of: Optional[datetime] = None, tx: Optional[object] = None
    ) -> dict[str, object]:
        return {"order_blocks": [], "structure_breaks": []}


class _FakeTechnicalStore:
    def __init__(self, df: Optional[pd.DataFrame] = None) -> None:
        self.df = df
        self.raise_fetch_ts = False
        self.raise_of_save = False
        self.raise_rollback = False
        self.raise_expunge = False
        self.raise_save = False
        self.latest_prices: dict[tuple[str, str], datetime] = {}
        self.latest_inds: dict[tuple[str, str], datetime] = {}
        self.latest_ind_row: Optional[dict[str, object]] = {"name": "RSI_14", "value": 52.0}
        self.snapshot: dict[str, object] = {"RSI_14": {"value": 52.0}}

    @asynccontextmanager
    async def isolated_savepoint(self, tx: Optional[object] = None) -> AsyncGenerator[None, None]:
        yield None

    async def fetch_latest_timestamps(
        self, symbols: Sequence[str], timeframes: Sequence[str], *, tx: Optional[object] = None
    ) -> tuple[dict[tuple[str, str], datetime], dict[tuple[str, str], datetime]]:
        if self.raise_fetch_ts:
            raise RuntimeError("fetch ts err")
        return dict(self.latest_prices), dict(self.latest_inds)

    async def load_ohlcv_raw(
        self, symbol: str, timeframe: str, *, limit: int, cutoff: datetime, tx: Optional[object] = None
    ) -> Optional[pd.DataFrame]:
        return self.df

    async def save_indicators(
        self,
        symbol: str,
        timeframe: str,
        clean_indicators: Mapping[datetime, Sequence[Mapping[str, object]]],
        *,
        tx: Optional[object] = None,
    ) -> int:
        if self.raise_save:
            raise RuntimeError("save ind err")
        return sum(len(v) for v in clean_indicators.values())

    async def save_order_flow_snapshot(
        self, symbol: str, timeframe: str, payload_json: str, timestamp: datetime, *, tx: Optional[object] = None
    ) -> None:
        if self.raise_of_save:
            raise RuntimeError("save of err")

    async def get_latest_indicator(
        self, symbol: str, timeframe: str, indicator_name: str, *, cutoff: datetime, tx: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        return self.latest_ind_row

    async def get_indicator_snapshot(
        self, symbol: str, timeframe: str, *, series_depth: int = 15, cutoff: datetime, tx: Optional[object] = None
    ) -> dict[str, object]:
        return dict(self.snapshot)

    async def rollback_and_expunge(self, tx: Optional[object] = None) -> None:
        if self.raise_rollback:
            raise RuntimeError("rb err")

    async def expunge_tx(self, tx: Optional[object] = None) -> None:
        if self.raise_expunge:
            raise RuntimeError("exp err")


def _ohlcv_df(n: int = 80, *, tz: bool = True, dup: bool = False, unsorted: bool = False) -> pd.DataFrame:
    base = datetime(2026, 1, 5, 0, 0, tzinfo=UTC if tz else None)
    rows: list[dict[str, Any]] = []
    for i in range(n):
        p = 100.0 + i * 0.4 + ((i % 4) - 1.5) * 0.6
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": p - 0.3,
                "high": p + 1.4,
                "low": p - 1.2,
                "close": p + (0.5 if i % 2 == 0 else -0.4),
                "volume": 200.0 + i * 10,
            }
        )
    if dup and len(rows) > 2:
        rows.append(dict(rows[1]))
    if unsorted:
        rows.reverse()
    df = pd.DataFrame(rows).set_index("timestamp")
    return df


@pytest.mark.asyncio
async def test_vector_factor_order_flow_intel_status_portfolio_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = get_container()
    cat = _FakeAlphaCatalog()
    m_store = _FakeMarketStore()
    t_store = _FakeTradingStore()
    container.register_instance("alpha_catalog_port", cat)
    container.register_instance("service_market_store", m_store)
    container.register_instance("service_trading_store", t_store)
    assert isinstance(cat, AlphaCatalogPort)
    assert isinstance(m_store, ServiceMarketStorePort)
    assert isinstance(t_store, ServiceTradingStorePort)

    prev_hydrated = VectorFactorService._HYDRATED
    try:
        # 1. VectorFactorService + MarketIntelService
        VectorFactorService._HYDRATED = False
        df_vec = _ohlcv_df(45)
        res_sync = VectorFactorService.evaluate_sync(df_vec, symbol="EURUSD")
        res_async = await VectorFactorService.evaluate_async(df_vec, symbol="EURUSD", timeout_seconds=5.0)
        assert res_sync is not None and res_async is not None and cat.hydrated == 1

        mi_res = MarketIntelService.evaluate_alpha_factors("EURUSD", df_vec)
        assert mi_res is not None
        now = datetime.now(UTC)
        m_store.ohlcv_rows = [
            {
                "symbol": "EURUSD",
                "timeframe": "H1",
                "open": "1.1",
                "high": 1.2,
                "low": 1.0,
                "close": "1.15",
                "volume": 100,
                "timestamp": now,
            }
        ]
        candles_dto = await MarketIntelService.get_recent_candles(object(), "EURUSD")
        assert len(candles_dto) == 1 and candles_dto[0].open == 1.1
        m_store.calendar_rows = [
            {
                "event_name": "CPI",
                "currency": "USD",
                "impact": "High",
                "actual": None,
                "forecast": "3.1",
                "previous": None,
                "event_time": now,
            }
        ]
        ev_dto = await MarketIntelService.get_upcoming_economic_events(object())
        assert len(ev_dto) == 1 and ev_dto[0].actual is None and ev_dto[0].forecast == "3.1"

        # 2. OrderFlowService
        m_store.ohlcv_rows = [{"close": 1.10, "volume": 100}]
        await OrderFlowService.analyze_order_flow(session=object(), symbol="EURUSD")
        m_store.ohlcv_rows = [{"close": 1.10, "volume": 100}, {"close": 1.12, "volume": 200}]
        snap_of1 = await OrderFlowService.analyze_order_flow(session=object(), symbol="EURUSD")
        assert snap_of1.symbol == "EURUSD"
        m_store.raise_ohlcv = True
        snap_of_err = await OrderFlowService.analyze_order_flow(session=object(), symbol="EURUSD")
        assert snap_of_err.symbol == "EURUSD"
        m_store.raise_ohlcv = False
        m_store.raise_order_flow = True
        await OrderFlowService.fetch_latest_order_flow(session=object(), symbol="EURUSD")
        m_store.raise_order_flow = False
        m_store.order_flow_json = "{not-json"
        await OrderFlowService.fetch_latest_order_flow(session=object(), symbol="EURUSD")
        m_store.order_flow_json = json.dumps({"mode": "DOM", "vpin": 0.42})
        of_parsed = await OrderFlowService.fetch_latest_order_flow(session=object(), symbol="EURUSD")
        assert of_parsed.vpin == pytest.approx(0.42)
        await OrderFlowService.fetch_latest_order_flow(session=None, symbol="EURUSD")

        # 3. PortfolioService (including PositionRepository + get_portfolio_exposure)
        assert len(await PortfolioService.get_order_logs(object())) == 1
        m_store.open_positions = [
            PositionEntity(symbol="EURUSD", direction="buy", volume=0.2, entry_price=1.1, pnl=20.0),
            PositionEntity(symbol="EURUSD", direction="sell", volume=0.1, entry_price=1.1, pnl=-5.0),
            PositionEntity(symbol="XAUUSD", direction="buy", volume=0.5, entry_price=2000.0, pnl=10.0),
            PositionEntity(symbol="", direction="sell", volume=0.1, entry_price=1.0, pnl=None),
        ]
        exp = await PortfolioService.get_portfolio_exposure(object(), is_paper=True)
        assert exp["open_positions_count"] == 4 and exp["by_symbol"]["EURUSD"]["count"] == 2

        # 4. SystemStatusService (db_ok None/async + plugin running/error/missing)
        monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

        @dataclass
        class _Meta:
            id: str = "p1"
            name: str = "Plugin 1"
            version: str = "1.0"
            category: Any = "TRADING"
            is_core: bool = True

        class _Plug:
            def __init__(self, status: str) -> None:
                self.metadata = _Meta(id=f"p_{status}")
                self.status = status
                self.is_enabled = True

        class _Engine:
            registry = {"p1": object(), "p2": object()}
            ordered_plugins = [_Plug("RUNNING"), _Plug("FAILED")]

        sys_h = await SystemStatusService.get_system_health_async(container=container, engine=_Engine())
        assert sys_h["status"] == "DEGRADED" and sys_h["plugins"]["errors"] == 1
        plug_list = SystemStatusService.get_plugin_summary(engine=_Engine())
        assert len(plug_list) == 2

        monkeypatch.setattr(PluginEngine, "get_instance", classmethod(lambda cls: None))
        assert SystemStatusService.get_plugin_summary(engine=None) == []
        sys_no_pe = SystemStatusService.get_system_health(container=ServiceContainer())
        assert sys_no_pe["plugins"]["total"] == 0

        # 5. MarketSnapshotService (singleton, eviction >200 fresh + stale, hit & miss)
        MarketSnapshotService.reset()
        mss = MarketSnapshotService.get_instance()
        for i in range(202):
            s = mss.set_snapshot(f"SYM{i}", "H1", now, 1.0, 2.0, 0.5, 1.5, 10.0, {"ema20": 1.2})
            if i == 0:
                s.updated_at = time.monotonic() - 999.0  # stale for first eviction check
        snap0 = mss.set_snapshot("XAU/USD", "h4", now, 2000.0, 2010.0, 1995.0, 2005.0, 500.0)
        assert snap0.to_dict()["symbol"] == "XAUUSD"
        assert mss.get_snapshot("XAUUSD", "H4") is snap0
        assert mss.get_snapshot("XAUUSD", "H4", max_age_seconds=-1.0) is None
        assert mss.get_snapshot("MISSING", "H1") is None
        # Add 202 fresh snapshots with no stale to hit [:50] fallback eviction
        for j in range(202):
            mss.set_snapshot(f"FRESH{j}", "M15", now, 1.0, 2.0, 0.5, 1.5, 10.0)
        assert mss.clear() > 0
        MarketSnapshotService.reset()
        MarketSnapshotService.reset()
    finally:
        from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

        FactorRegistry.clear()
        FactorRegistry.configure_catalog_port(None)
        VectorFactorService._HYDRATED = prev_hydrated
        container.reset()


@pytest.mark.asyncio
async def test_market_data_and_workspace_service_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    m_store = _FakeMarketStore()
    t_store = _FakeTechnicalStore(_ohlcv_df(30))
    container.register_instance("service_market_store", m_store)
    container.register_instance("technical_indicator_store", t_store)
    try:
        # 1. MarketDataService pure helpers
        assert _get_yf_executor() is not None
        _shutdown_yf_executor()
        _shutdown_yf_executor()
        assert _extract_float(None, 3.0) == 3.0
        assert _extract_float(float("inf"), 2.0) == 2.0
        assert _extract_float(" 4.5 ") == 4.5
        assert _extract_float("bad", 1.0) == 1.0
        assert _extract_float("nan", 1.0) == 1.0
        assert _extract_float(pd.Series([], dtype=float), 5.0) == 5.0
        assert _extract_float(pd.Series([7.5]), 0.0) == 7.5
        assert _extract_float(np.array([]), 6.0) == 6.0
        assert _extract_float(np.array([[8.25]]), 0.0) == 8.25
        assert _extract_float(np.array(["inf"]), 2.0) == 2.0
        assert _extract_float(object(), 9.0) == 9.0

        class _NonFiniteStr:
            def __str__(self) -> str:
                return "inf"

        assert _extract_float(_NonFiniteStr(), 9.0) == 9.0
        assert _extract_float("9.5" if True else 0.0) == 9.5
        assert _to_yfinance_symbol("BBCA.JK") == "BBCA.JK"
        assert _to_yfinance_symbol("XAU/USD") == "GC=F"
        assert _to_yfinance_symbol("XAGUSD") == "SI=F"
        assert _to_yfinance_symbol("EUR/USD") == "EURUSD=X"
        assert _to_yfinance_symbol("EUR/USD.PRO") == "EURUSD=X"
        assert _to_yfinance_symbol("SOLUSD") == "SOL-USD"
        assert _to_yfinance_symbol("JP225") == "^N225"
        assert _to_yfinance_symbol("DE40") == "^GDAXI"
        assert _to_yfinance_symbol("AMAZON") == "AMZN"
        assert _to_yfinance_symbol("NVIDIA") == "NVDA"
        assert _to_yfinance_symbol("GOOGLE") == "GOOGL"
        assert _to_yfinance_symbol("DISNEY") == "DIS"
        assert _to_yfinance_symbol("COCA-COLA") == "KO"
        assert _to_yfinance_symbol("#BRKB") == "BRK-B"
        assert _to_yfinance_symbol("BK") == "BNY"
        assert _to_yfinance_symbol("HP") == "HPQ"
        assert _to_yfinance_symbol("#IAC") == "PPLI"
        assert _to_yfinance_symbol("#AAPL.US") == "AAPL"
        assert _to_yfinance_symbol("UNKNOWN123") == "UNKNOWN123"
        assert _tf_to_yfinance_interval("H4") == "1h"

        # get_latest_quote: get_quote, get_symbol_info_tick, exception
        c_quote = ServiceContainer()
        assert MarketDataService.get_latest_quote("EURUSD", container=c_quote) is None

        class _Tick:
            bid = 1.1000
            ask = 1.1002

        class _Mt5Quote:
            def get_quote(self, sym: str) -> dict[str, Any]:
                return {"symbol": sym, "bid": 1.2}

        class _Mt5Tick:
            def get_symbol_info_tick(self, sym: str) -> Any:
                return _Tick() if sym == "EURUSD" else None

        class _Mt5Err:
            def get_quote(self, sym: str) -> dict[str, Any]:
                raise RuntimeError("tick fail")

        c_quote.register_instance("mt5_client", _Mt5Quote())
        assert MarketDataService.get_latest_quote("eurusd", container=c_quote)["bid"] == 1.2
        c_quote.register_instance("mt5_client", _Mt5Tick())
        q_tick = MarketDataService.get_latest_quote("eurusd", container=c_quote)
        assert q_tick is not None and q_tick["spread"] == 0.0002
        assert MarketDataService.get_latest_quote("MISSING", container=c_quote) is None
        c_quote.register_instance("mt5_client", object())
        assert MarketDataService.get_latest_quote("EURUSD", container=c_quote) is None
        c_quote.register_instance("mt5_client", _Mt5Err())
        assert MarketDataService.get_latest_quote("EURUSD", container=c_quote) is None

        # ensure_bars cascade: MT5 ok, MT5 empty -> MT5 err -> DB cache ok / short -> yfinance (tz-aware, tz-naive, cutoff error, general error)
        class _Mt5Bars:
            def __init__(self, fail: bool = False, empty: bool = False) -> None:
                self.fail = fail
                self.empty = empty

            async def get_rates(self, **kwargs: Any) -> list[dict[str, Any]]:
                if self.fail:
                    raise RuntimeError("rates fail")
                if self.empty:
                    return []
                return [{"time": "t1", "close": 1.0}]

        c_quote.register_instance("mt5_client", _Mt5Bars(fail=False))
        assert len(await MarketDataService.ensure_bars("EURUSD", container=c_quote)) == 1
        now = datetime.now(UTC)
        m_store.ohlcv_rows = [
            {"timestamp": now, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 100},
            {"timestamp": "2026-01-01T01:00:00Z", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 100},
        ]
        c_quote.register_instance("mt5_client", _Mt5Bars(fail=True))
        bars_db = await MarketDataService.ensure_bars("EURUSD", count=2, session=object(), container=c_quote)
        assert len(bars_db) == 2

        fake_yf_mod = ModuleType("yfinance")
        yf_state: dict[str, Any] = {"mode": "empty"}

        class _FakeTicker:
            def __init__(self, sym: str) -> None:
                self.sym = sym

            def history(self, period: str = "1mo", interval: str = "1h") -> pd.DataFrame:
                if yf_state["mode"] == "raise":
                    raise RuntimeError("yf fail")
                if yf_state["mode"] == "empty":
                    return pd.DataFrame()
                if yf_state["mode"] == "bad_idx":
                    return pd.DataFrame(
                        {"Open": [1.0], "High": [1.1], "Low": [0.9], "Close": [1.05], "Volume": [10.0]},
                        index=["bad-row-idx"],
                    )
                tz_val = "UTC" if yf_state["mode"] == "aware" else None
                idx = pd.date_range("2026-01-01", periods=3, freq="h", tz=tz_val)
                return pd.DataFrame(
                    {
                        "Open": [1.0, 2.0, 3.0],
                        "High": [1.5, 2.5, 3.5],
                        "Low": [0.5, 1.5, 2.5],
                        "Close": [1.2, 2.2, 3.2],
                        "Volume": [10, 20, 30],
                    },
                    index=idx,
                )

        monkeypatch.setitem(sys.modules, "yfinance", fake_yf_mod)
        setattr(fake_yf_mod, "Ticker", _FakeTicker)

        c_quote.register_instance("mt5_client", _Mt5Bars(empty=True))
        assert len(await MarketDataService.ensure_bars("EURUSD", count=5, session=object(), container=c_quote)) == 0
        m_store.raise_ohlcv = True
        yf_state["mode"] = "aware"

        bars_yf_aware = await MarketDataService.ensure_bars(
            "EURUSD", timeframe="D1", session=object(), container=ServiceContainer(), as_of=now.replace(tzinfo=None)
        )
        assert len(bars_yf_aware) == 3

        yf_state["mode"] = "naive"
        bars_yf_naive = await MarketDataService.ensure_bars(
            "EURUSD", session=object(), container=ServiceContainer(), as_of=now
        )
        assert len(bars_yf_naive) == 3
        bars_yf_naive_cut = await MarketDataService.ensure_bars(
            "EURUSD", session=object(), container=ServiceContainer(), as_of=now.replace(tzinfo=None)
        )
        assert len(bars_yf_naive_cut) == 3

        yf_state["mode"] = "bad_idx"
        assert await MarketDataService.ensure_bars("EURUSD", container=ServiceContainer(), as_of=now) == []
        assert await MarketDataService.ensure_bars("EURUSD", container=ServiceContainer(), as_of=None) == []

        yf_state["mode"] = "empty"
        assert await MarketDataService.ensure_bars("EURUSD", container=ServiceContainer()) == []
        yf_state["mode"] = "raise"
        assert await MarketDataService.ensure_bars("EURUSD", container=ServiceContainer()) == []
        m_store.raise_ohlcv = False
        _shutdown_yf_executor()

        # 2. MarketWorkspaceService
        assert MarketWorkspaceService.is_valid_timeframe("h4") is True
        assert "H4" in MarketWorkspaceService.supported_timeframes()

        # get_technical_indicators_snapshot (has_rows=False without & with session_factory + exception)
        @asynccontextmanager
        async def _sf_ok() -> AsyncGenerator[object, None]:
            yield object()

        @asynccontextmanager
        async def _sf_err() -> AsyncGenerator[object, None]:
            raise RuntimeError("tx fail")
            yield object()

        m_store.tech_rows = ({"EMA_20": 100.0}, True)
        assert (await MarketWorkspaceService.get_technical_indicators_snapshot("EUR/USD"))["total_indicators"] == 1
        m_store.tech_rows = ({}, False)
        assert (await MarketWorkspaceService.get_technical_indicators_snapshot("EURUSD"))["indicators"] == {
            "RSI_14": {"value": 52.0}
        }
        t_store.snapshot = {}
        assert (await MarketWorkspaceService.get_technical_indicators_snapshot("EURUSD"))["indicators"] == {}
        t_store.snapshot = {"RSI_14": {"value": 52.0}}
        assert (await MarketWorkspaceService.get_technical_indicators_snapshot("EURUSD", session_factory=_sf_ok))[
            "total_indicators"
        ] == 1
        assert (await MarketWorkspaceService.get_technical_indicators_snapshot("EURUSD", session_factory=_sf_err))[
            "indicators"
        ] == {}

        # get_market_structure_levels
        m_store.smc_snapshot = {"structure_breaks": [{"id": 1, "type": "BOS"}, "not-dict"], "order_blocks": None}
        lvl = await MarketWorkspaceService.get_market_structure_levels("EURUSD")
        assert len(lvl["structure_breaks"]) == 1

        # get_market_candles (empty, error, success with datetime/int time & tick_volume/volume/none)
        class _Mt5Ohlcv:
            def __init__(self, df: Optional[pd.DataFrame] = None, fail: bool = False) -> None:
                self.df = df
                self.fail = fail

            async def get_ohlcv(self, sym: str, timeframe: str = "H4", count: int = 150) -> Optional[pd.DataFrame]:
                if self.fail:
                    raise RuntimeError("ohlcv fail")
                return self.df

        assert (await MarketWorkspaceService.get_market_candles("EURUSD", mt5_client=None))["status"] == "unavailable"
        assert (await MarketWorkspaceService.get_market_candles("EURUSD", mt5_client=_Mt5Ohlcv(df=pd.DataFrame())))[
            "status"
        ] == "unavailable"
        assert (await MarketWorkspaceService.get_market_candles("EURUSD", mt5_client=_Mt5Ohlcv(fail=True)))[
            "status"
        ] == "unavailable"
        df_c = pd.DataFrame(
            {
                "time": [now, 1700000000],
                "open": [1.0, 1.1],
                "high": [1.2, 1.3],
                "low": [0.9, 1.0],
                "close": [1.1, 1.2],
                "tick_volume": [10, 20],
            }
        )
        assert (await MarketWorkspaceService.get_market_candles("EURUSD", mt5_client=_Mt5Ohlcv(df=df_c)))["count"] == 2
        df_novol = pd.DataFrame({"time": [1700000000], "open": [1.0], "high": [1.2], "low": [0.9], "close": [1.1]})
        assert (await MarketWorkspaceService.get_market_candles("EURUSD", mt5_client=_Mt5Ohlcv(df=df_novol)))[
            "candles"
        ][0]["volume"] == 0.0

        # get_chart_config_bundle / save / delete / get_chart_workspace
        m_store.ws_bundle = {
            "global": {"timeframe": "H1", "scope": "g", "symbol": "ALL"},
            "symbols": {"XAUUSD": {"scope": "symbol"}},
        }
        bundle = await MarketWorkspaceService.get_chart_config_bundle()
        assert "XAUUSD" in bundle["symbols"]
        m_store.ws_bundle = {"global": {}, "symbols": "not-dict"}
        assert (await MarketWorkspaceService.get_chart_config_bundle())["symbols"] == {}
        await MarketWorkspaceService.save_chart_config(scope="symbol", symbol="xauusd", config={})
        await MarketWorkspaceService.save_chart_config(scope="global", symbol=None, config={})
        await MarketWorkspaceService.delete_chart_config("XAU/USD")

        m_store.ws_config = {"scope": "global", "symbol": "EURUSD"}
        with pytest.raises(ValueError, match="Invalid timeframe"):
            await MarketWorkspaceService.get_chart_workspace(symbol="EURUSD", timeframe="BAD")

        m_store.ws_db_bundle = {
            "candles": [],
            "smc": {
                "order_blocks": [
                    {"id": 1, "direction": "bull", "price_high": 2.0, "price_low": 1.0, "formed_at": "t"},
                    "bad",
                ],
                "fair_value_gaps": [
                    {"id": 2, "direction": "bear", "gap_high": 2.0, "gap_low": 1.0, "formed_at": "t"},
                    "bad",
                ],
            },
            "active_positions": [{"ticket": 1}, "bad"],
            "latest_ai_proposal": {"id": 9},
        }
        ws_unavail = await MarketWorkspaceService.get_chart_workspace(
            symbol="EURUSD", timeframe="H4", mt5_client=_Mt5Ohlcv(fail=True)
        )
        assert ws_unavail["source"] == "unavailable" and len(ws_unavail["ai_proposals"]) == 1
        assert (await MarketWorkspaceService.get_chart_workspace(symbol="EURUSD", timeframe="H4", mt5_client=None))[
            "source"
        ] == "unavailable"

        # DB candles + live broker candles branches
        m_store.ws_db_bundle["candles"] = [
            {
                "time": 1700000000 + i * 3600,
                "open": 100.0 + i,
                "high": 102.0 + i,
                "low": 99.0 + i,
                "close": 101.0 + i,
                "volume": 50.0,
            }
            for i in range(10)
        ]
        m_store.ws_db_bundle["latest_ai_proposal"] = None
        ws_db = await MarketWorkspaceService.get_chart_workspace(
            symbol="EURUSD", timeframe="H4", count=5, mt5_client=_Mt5Ohlcv(df=pd.DataFrame())
        )
        assert ws_db["source"] == "database" and ws_db["count"] == 5 and ws_db["ai_proposals"] == []

        df_live = pd.DataFrame(
            {
                "time": [now + timedelta(hours=i) for i in range(6)],
                "open": [100.0] * 6,
                "high": [102.0] * 6,
                "low": [99.0] * 6,
                "close": [101.0] * 6,
                "volume": [10.0] * 6,
            }
        )
        ws_live = await MarketWorkspaceService.get_chart_workspace(
            symbol="EURUSD", timeframe="H4", mt5_client=_Mt5Ohlcv(df=df_live)
        )
        assert ws_live["source"] == "live_broker"
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_workspace_chart_presets_serializer_and_evaluator_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. presets.py (_LazyPresetDict & concurrent reload race + normalize_chart_workspace_config clamping)
    real_read_text = Path.read_text

    def _bad_presets_read(path_self: Path, *args: Any, **kwargs: Any) -> str:
        if path_self.name == "workspace_presets.json":
            return json.dumps({"other": {}})
        return real_read_text(path_self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _bad_presets_read)
    with pytest.raises(ValueError):
        wc_presets._load_presets()
    monkeypatch.undo()
    assert "smc_institutional" in wc_presets.get_chart_workspace_presets()
    assert "overlays" in wc_presets.get_default_chart_workspace_config()

    loaded_calls = 0

    def _loader() -> dict[str, Any]:
        nonlocal loaded_calls
        loaded_calls += 1
        return {"smc_institutional": {"overlays": {}, "oscillators": {}}}

    lazy = wc_presets._LazyPresetDict(_loader)
    assert "smc_institutional" in lazy
    assert len(lazy) == 1 and lazy["smc_institutional"] is not None and lazy.get("x") is None
    assert list(iter(lazy)) == ["smc_institutional"]
    assert list(lazy.keys()) == ["smc_institutional"]
    assert len(list(lazy.values())) == 1 and len(list(lazy.items())) == 1
    assert lazy.copy() == lazy and repr(lazy) != ""

    # Deterministic double-check lock race (`if not self._loaded:` becomes False inside lock)
    race_dict = wc_presets._LazyPresetDict(_loader)
    with wc_presets._PRESETS_LOCK:
        race_dict._loaded = False
        evt = threading.Event()

        def _worker() -> None:
            evt.set()
            race_dict._ensure_loaded()

        th = threading.Thread(target=_worker)
        th.start()
        evt.wait(timeout=2.0)
        th.join(timeout=0.02)
        race_dict._loaded = True
    th.join(timeout=2.0)

    # Normalizer edge cases & clamping fallbacks
    assert wc_presets.normalize_chart_workspace_config(None)["timeframe"]
    assert wc_presets._clamp_int("bad", default=17) == 17
    assert wc_presets._clamp_float("bad", default=3.5) == 3.5
    custom = wc_presets.normalize_chart_workspace_config(
        {
            "preset_id": "smc_institutional",
            "timeframe": "h1",
            "vision_sync_enabled": False,
            "overlays": {
                "ema": "not-dict",
                "sma": {"periods": []},
                "wma": {"enabled": True},
                "bollinger": {},
                "keltner": {"enabled": True, "window": 10, "window_atr": 5, "multiplier": 1.5},
                "donchian": {"enabled": True, "window": 10},
                "vwap": {"enabled": True, "window": None},
                "supertrend": {"enabled": True, "period": 7, "multiplier": 2.0},
                "ichimoku": {"enabled": True, "tenkan": 5, "kijun": 10, "senkou_b": 20},
                "pivot_points": {"enabled": True, "method": "invalid_method"},
            },
            "oscillators": {
                "volume": "not-dict",
                "rsi": {"enabled": True, "overbought": 80.0, "oversold": 20.0},
                "macd": {"enabled": True, "fast": 20, "slow": 10, "signal": 5},
                "stochastic": {"enabled": True, "k_period": 10, "d_period": 3},
                "adx": {"enabled": True, "period": 10},
                "atr": {"enabled": True, "period": 10},
                "cvd_volatility": {"enabled": True, "mode": "yang_zhang", "window": 12},
            },
        }
    )
    assert custom["oscillators"]["macd"]["slow"] == 21
    assert custom["oscillators"]["cvd_volatility"]["mode"] == "yz_vol"
    wc_presets._normalize_overlays("not-dict", custom)
    wc_presets._normalize_oscillators("not-dict", custom)
    empty_dict_map = {
        "overlays": {
            k: {}
            for k in (
                "ema",
                "sma",
                "wma",
                "bollinger",
                "keltner",
                "donchian",
                "vwap",
                "supertrend",
                "ichimoku",
                "pivot_points",
            )
        },
        "oscillators": {k: {} for k in ("volume", "rsi", "macd", "stochastic", "adx", "atr", "cvd_volatility")},
    }
    wc_presets.normalize_chart_workspace_config(empty_dict_map)
    wc_presets.normalize_chart_workspace_config(
        {
            "overlays": {"ema": {"periods": "not-list"}, "vwap": {"window": 12}, "pivot_points": {"method": "classic"}},
            "oscillators": {"macd": {"fast": 5, "slow": 26}, "cvd_volatility": {"mode": "invalid", "window": 10}},
        }
    )

    # 2. serializer.py
    assert wc_ser.pack_series(pd.Series([], dtype=float), 5, 0, 5, pd.Index([0, 1]), [1, 2]) == []
    s_short = pd.Series([1.0, np.nan], index=[0, 1])
    assert wc_ser.pack_series(s_short, 5, 2, 3, pd.Index([0, 1]), [10, 20]) == [{"time": 10, "value": 1.0}]
    assert len(wc_ser._extract_unix_timestamps(pd.DataFrame({"timestamp": [1700000000000, 1700003600000]}))) == 2
    assert len(wc_ser._extract_unix_timestamps(pd.DataFrame({"time": [1700000000, 1700003600]}))) == 2
    assert len(wc_ser._extract_unix_timestamps(pd.DataFrame({"date": ["2026-01-01T00:00:00Z"]}))) == 1
    assert len(wc_ser._extract_unix_timestamps(pd.DataFrame({"date": ["bad-date"], "other": [1]}))) == 1
    assert (
        wc_ser.summarize_overall({"a": {"signal": "bullish"}, "b": {"signal": "bullish"}, "c": {"signal": "bearish"}})[
            "confluence_adjustment"
        ]
        == 1
    )
    assert wc_ser.summarize_overall({"a": {"signal": "bearish"}, "b": {"signal": "bullish"}})["bias"] == "neutral"

    # 3. evaluator.py
    assert wc_eval._slope_str(None) == "flat"
    assert wc_eval._last_and_prev(pd.Series([np.nan])) == (None, None)
    assert wc_eval._last_and_prev(pd.Series([np.inf])) == (None, None)
    assert wc_eval._last_and_prev(pd.Series([np.inf, 10.0])) == (10.0, 10.0)
    assert wc_eval.evaluate_workspace_indicators(pd.DataFrame())["series"] == {}
    assert wc_eval.evaluate_workspace_indicators(pd.DataFrame({"x": [1]}))["series"] == {}

    # Full enabled run on short 5-bar DF (NaN trailing indicators, no volume col, pivot fallback) + full 60-bar DF with all indicators enabled
    df5 = pd.DataFrame(
        {
            "Open": [100.0 + i for i in range(5)],
            "High": [102.0 + i for i in range(5)],
            "Low": [99.0 + i for i in range(5)],
            "Close": [101.0 + i for i in range(5)],
        }
    )
    all_on_cfg = {
        "overlays": {
            "ema": {"enabled": True, "periods": [20]},
            "sma": {"enabled": False},
            "wma": {"enabled": True, "periods": [20]},
            "bollinger": {"enabled": True, "period": 20},
            "keltner": {"enabled": True, "window": 20},
            "donchian": {"enabled": True, "window": 20},
            "vwap": {"enabled": True, "window": 20},
            "supertrend": {"enabled": True, "period": 20},
            "ichimoku": {"enabled": True, "tenkan": 9, "kijun": 26, "senkou_b": 52},
            "pivot_points": {"enabled": True, "method": "all"},
        },
        "oscillators": {
            "volume": {"enabled": True, "ma_period": 20},
            "rsi": {"enabled": True, "period": 20},
            "macd": {"enabled": True, "fast": 12, "slow": 26, "signal": 9},
            "stochastic": {"enabled": True, "k_period": 20, "d_period": 3},
            "adx": {"enabled": True, "period": 20},
            "atr": {"enabled": True, "period": 20},
            "cvd_volatility": {"enabled": True, "mode": "yz_vol", "window": 20},
        },
    }
    res5 = wc_eval.evaluate_workspace_indicators(df5, all_on_cfg, max_bars=5)
    assert "pivot_points" in res5

    # Disable EMA only (keep SMA), trigger VWAP + Supertrend bear/flat + ADX >= 25 vs < 25
    df60 = _ohlcv_df(65).reset_index()
    df60["tick_volume"] = df60.pop("volume")
    cfg_sma_only = {
        "overlays": {
            "ema": {"enabled": False},
            "sma": {"enabled": True, "periods": [5]},
            "wma": {"enabled": True, "periods": [5]},
            "bollinger": {"enabled": True, "period": 5},
            "keltner": {"enabled": True, "window": 5, "window_atr": 5},
            "donchian": {"enabled": True, "window": 5},
            "vwap": {"enabled": True, "window": 5},
            "supertrend": {"enabled": True, "period": 5},
            "ichimoku": {"enabled": True, "tenkan": 5, "kijun": 10, "senkou_b": 20},
            "pivot_points": {"enabled": True, "method": "classic"},
        },
        "oscillators": {
            "volume": {"enabled": False},
            "rsi": {"enabled": True, "period": 5},
            "macd": {"enabled": True, "fast": 5, "slow": 10, "signal": 3},
            "stochastic": {"enabled": True, "k_period": 5, "d_period": 3},
            "adx": {"enabled": True, "period": 5},
            "atr": {"enabled": True, "period": 5},
            "cvd_volatility": {"enabled": True, "mode": "cvd", "window": 5},
        },
    }
    res60 = wc_eval.evaluate_workspace_indicators(df60, cfg_sma_only, max_bars=30)
    assert res60["declared_figures"]["SMA_5"] > 0

    # Variant with EMA+SMA+RSI disabled, pivot woodie (no r3/s3), plus NaN-tail DF for vwap/cvd val is None
    cfg_off = {
        "overlays": {
            "ema": {"enabled": False},
            "sma": {"enabled": False},
            "pivot_points": {"enabled": True, "method": "woodie"},
        },
        "oscillators": {"rsi": {"enabled": False}},
    }
    wc_eval.evaluate_workspace_indicators(df60, cfg_off, max_bars=15)
    df_nan_tail = df60.copy()
    df_nan_tail.loc[df_nan_tail.index[-1], "close"] = np.nan
    wc_eval.evaluate_workspace_indicators(df_nan_tail, all_on_cfg, max_bars=30)

    # Zero-volume all-zero close for neutral/empty summary paths
    df_flat = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=30, freq="h", tz="UTC"),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 0.0,
        }
    )
    wc_eval.evaluate_workspace_indicators(df_flat, cfg_sma_only, max_bars=30)


@pytest.mark.asyncio
async def test_market_structure_and_technical_indicator_services_full_coverage() -> None:
    container = get_container()
    s_store = _FakeStructureStore(_ohlcv_df(60))
    t_store = _FakeTechnicalStore(_ohlcv_df(60, dup=True, unsorted=True))
    m_store = _FakeMarketStore()
    container.register_instance("market_structure_store", s_store)
    container.register_instance("technical_indicator_store", t_store)
    container.register_instance("service_market_store", m_store)
    assert isinstance(s_store, MarketStructureStorePort)
    assert isinstance(t_store, TechnicalIndicatorStorePort)
    MarketDataBus.reset()

    try:
        # 1. MarketStructureService remaining branches (store resolution, session=None, prune cache, exception + rollback, _save_fvg/_save_order_blocks/snapshot arg shapes)
        svc_default = MarketStructureService(session=object())
        assert svc_default._get_store() is s_store
        assert await MarketStructureService(session=None, store=s_store).analyze("XAUUSD", "H1") == {}

        svc_s = MarketStructureService(session=object(), store=s_store)
        s_store.raise_prune = True
        assert (await svc_s.analyze("XAUUSD", "H1"))["swing_points"] >= 0
        s_store.raise_prune = False
        # Repeat within 1h hits prune cache skip
        await svc_s.analyze("XAUUSD", "H1", force=True)
        # Matching signature without cached counts falls through to compute
        svc_s._last_analysis_counts.pop(("XAUUSD", "H1"), None)
        await svc_s.analyze("XAUUSD", "H1", force=False)
        # Wrapper methods + insufficient bars + analyze exception with successful rollback
        df_wrap = _ohlcv_df(25)
        sh_w, sl_w = svc_s._find_swings(df_wrap)
        svc_s._find_sr_zones(sh_w, sl_w, df_wrap)
        svc_s._find_liquidity_zones(sh_w, sl_w, "XAUUSD", "H1", df_wrap)
        svc_s._find_fvg(df_wrap, "XAUUSD", "H1")
        svc_s._find_order_blocks(df_wrap, "XAUUSD", "H1")
        svc_s._detect_structure_breaks(df_wrap, sh_w, sl_w, "XAUUSD", "H1")
        s_store.df = None
        assert (await svc_s.analyze("XAUUSD", "H1"))["swing_points"] == 0
        s_store.df = _ohlcv_df(60)
        s_store.raise_save = True
        with pytest.raises(RuntimeError):
            await svc_s.analyze("XAUUSD", "H1", force=True)
        s_store.raise_save = False

        assert await svc_s._save_fvg("XAUUSD", "H1", []) == 0
        assert (
            await svc_s._save_fvg([FVGData("XAUUSD", "H1", "bullish", 2.0, 1.0, 1.0, datetime.now(UTC))], None, None)
            == 1
        )
        assert await svc_s._save_fvg([], "", "") == 0
        assert await svc_s._save_fvg("XAUUSD", None, None) == 0
        assert await svc_s._save_order_blocks("XAUUSD", "H1", []) == 0
        assert (
            await svc_s._save_order_blocks(
                [OrderBlockData("XAUUSD", "H1", "bullish", 2.0, 1.0, 1.5, datetime.now(UTC))], None, None
            )
            == 1
        )
        assert await svc_s._save_order_blocks([], "", "") == 0
        assert await svc_s._save_order_blocks("XAUUSD", None, None) == 0
        assert "order_blocks" in await svc_s.get_structure_snapshot("XAUUSD", "H1")

        s_store.raise_save = True
        s_store.raise_rollback = True
        await svc_s.analyze_all(["EURUSD"], ["H4"])
        s_store.raise_save = False
        s_store.raise_rollback = False

        # 2. TechnicalIndicatorService hot cache, short bars, order flow failure, compute_all_symbols batch/fallback/error, workspace & multi-tf, save ts variants
        TechnicalIndicatorService._HOT_CACHE.clear()
        assert TechnicalIndicatorService.get_cached_indicator("NONE", "H1", "RSI") is None
        assert TechnicalIndicatorService.get_cached_history("NONE", "H1", "RSI") == []

        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        bulk_entries = {
            t0: [{"name": "", "value": 1.0}] + [{"name": f"IND_{i}", "value_json": "{bad"} for i in range(505)]
        }
        TechnicalIndicatorService.update_hot_cache("XAUUSD", "H1", bulk_entries)
        # Update same ts + newer ts + overflow > 50 history
        for m in range(55):
            TechnicalIndicatorService.update_hot_cache(
                "XAUUSD", "H1", {t0 + timedelta(minutes=m): [{"name": "HIST_TEST", "value": float(m)}]}
            )
        TechnicalIndicatorService.update_hot_cache(
            "XAUUSD", "H1", {t0 + timedelta(minutes=54): [{"name": "HIST_TEST", "value": 99.0}]}
        )
        assert len(TechnicalIndicatorService.get_cached_history("XAUUSD", "H1", "HIST_TEST", limit=10)) == 10
        assert TechnicalIndicatorService.trim_hot_cache(max_items=20) > 0

        ti = TechnicalIndicatorService(session=object(), settings={"trading": {"indicators": {"ma_periods": [20, 50]}}})
        assert ti._get_store() is t_store
        assert await ti.compute_and_save("XAUUSD", "H1") > 0  # uses initial dup/unsorted df (covers df.sort_index!)
        assert await TechnicalIndicatorService(session=None, store=t_store).compute_and_save("XAUUSD", "H1") == 0

        t_store.df = pd.DataFrame()
        await ti._load_ohlcv("XAUUSD", "H1")
        t_store.df = None
        assert await ti.compute_and_save("XAUUSD", "H1") == 0

        # Insufficient bars (< 20, >= 20 with computable periods, and no computable periods [60])
        t_store.df = _ohlcv_df(10)
        assert await ti.compute_and_save("XAUUSD", "H1") == 0
        # Second call logs debug instead of warning
        assert await ti.compute_and_save("XAUUSD", "H1") == 0

        ti_60 = TechnicalIndicatorService(
            session=object(), settings={"indicators": {"ma_periods": [60]}}, store=t_store
        )
        t_store.df = _ohlcv_df(25)
        assert await ti_60.compute_and_save("XAUUSD", "H1") == 0

        # Order flow exception + compute_and_save on equity H1 (skips order flow!) + full 60-bar run
        t_store.raise_of_save = True
        assert await ti.compute_and_save("XAUUSD", "H1") > 0
        t_store.raise_of_save = False
        assert await ti.compute_and_save("AAPL.US", "H1") > 0

        # compute_all_symbols: bus epoch skip, D1 same-day skip, fetch_latest_timestamps error fallback, rollback+expunge errors
        bus = MarketDataBus.get_instance()
        bus.seed_from_records(
            "EURUSD",
            "H1",
            [
                {
                    "timestamp": int((t0 + timedelta(hours=i)).timestamp()),
                    "open": 1.1,
                    "high": 1.2,
                    "low": 1.0,
                    "close": 1.15,
                    "volume": 100,
                }
                for i in range(60)
            ],
        )
        t_store.df = _ohlcv_df(60)
        await ti.compute_all_symbols(["EURUSD"], ["H1"], force=False)
        await ti.compute_all_symbols(["EURUSD"], ["H1"], force=False)  # hits bus_ts == _last_computed_epochs!
        ti._last_computed_epochs["EURUSD/H1"] = -999
        await ti.compute_all_symbols(["EURUSD"], ["H1"], force=False)  # hits bus_ts != _last_computed_epochs!

        d1_ts = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)
        t_store.latest_prices = {("GBPUSD", "D1"): d1_ts, ("AUDUSD", "H4"): d1_ts.replace(tzinfo=None)}
        t_store.latest_inds = {
            ("GBPUSD", "D1"): d1_ts + timedelta(hours=3),
            ("AUDUSD", "H4"): d1_ts.replace(tzinfo=None),
        }
        await ti.compute_all_symbols(["GBPUSD", "AUDUSD"], ["D1", "H4"], force=False)

        t_store.raise_fetch_ts = True
        t_store.raise_save = True
        t_store.raise_rollback = True
        t_store.raise_expunge = True
        await ti.compute_all_symbols(["XAUUSD"], ["H1"], force=False)
        t_store.raise_fetch_ts = False
        t_store.raise_save = False
        t_store.raise_rollback = False
        t_store.raise_expunge = False

        # compute_chart_workspace_payload (explicit rows: unsorted, sorted, no-time col; session=None; no ensure_bars; ensure_bars raises)
        unsorted_rows = [
            {"time": "2026-01-01T02:00:00Z", "open": 10, "high": 12, "low": 9, "close": 11},
            {"time": "2026-01-01T01:00:00Z", "open": 10, "high": 12, "low": 9, "close": 11},
            {"time": "2026-01-01T01:00:00Z", "open": 10, "high": 12, "low": 9, "close": 11},
        ]
        sorted_rows = [
            {"time": "2026-01-01T01:00:00Z", "open": 10, "high": 12, "low": 9, "close": 11},
            {"time": "2026-01-01T02:00:00Z", "open": 10, "high": 12, "low": 9, "close": 11},
        ]
        assert "series" in await ti.compute_chart_workspace_payload("XAUUSD", "H1", ohlcv_rows=unsorted_rows)
        assert "series" in await ti.compute_chart_workspace_payload("XAUUSD", "H1", ohlcv_rows=sorted_rows)
        assert (
            "vwap"
            in (
                await ti.compute_chart_workspace_payload(
                    "XAUUSD", "H1", ohlcv_rows=[{"open": 10, "high": 12, "low": 9, "close": 11}]
                )
            )["series"]
        )
        t_store.df = None
        m_store.ohlcv_rows = []
        assert (await ti.compute_chart_workspace_payload("XAUUSD", "H1"))["series"] == {}
        assert (
            await TechnicalIndicatorService(session=None, store=t_store).compute_chart_workspace_payload("XAUUSD", "H1")
        )["series"] == {}
        ti_no_eb = TechnicalIndicatorService(session=object(), store=t_store)
        setattr(ti_no_eb, "market_data_service", object())
        assert (await ti_no_eb.compute_chart_workspace_payload("XAUUSD", "H1"))["series"] == {}

        class _ErrEnsureBars:
            async def ensure_bars(self, **kwargs: Any) -> list[Any]:
                raise RuntimeError("ensure_bars boom")

        ti_err_eb = TechnicalIndicatorService(session=object(), store=t_store)
        setattr(ti_err_eb, "market_data_service", _ErrEnsureBars())
        assert (await ti_err_eb.compute_chart_workspace_payload("XAUUSD", "H1"))["series"] == {}

        # compute_multi_tf_workspace_summary (bullish confluence_adjustment=2, bearish overall, tie)
        ws_cfg_fast = {
            "overlays": {"ema": {"enabled": True, "periods": [5, 10, 20]}},
            "oscillators": {
                "rsi": {"enabled": True, "period": 5},
                "macd": {"enabled": True, "fast": 5, "slow": 10, "signal": 3},
            },
        }
        t_store.df = _ohlcv_df(65)
        mtf = await ti.compute_multi_tf_workspace_summary(
            "XAUUSD", workspace_config=ws_cfg_fast, timeframes=("H1", "M15")
        )
        assert mtf["overall_bias"] == "BULLISH" and mtf["confluence_adjustment"] == 2
        ws_cfg_two = {
            "overlays": {
                **{
                    k: {"enabled": False}
                    for k in (
                        "sma",
                        "wma",
                        "bollinger",
                        "keltner",
                        "donchian",
                        "vwap",
                        "supertrend",
                        "ichimoku",
                        "pivot_points",
                    )
                },
                "ema": {"enabled": True, "periods": [5]},
            },
            "oscillators": {
                **{k: {"enabled": False} for k in ("volume", "macd", "stochastic", "adx", "atr", "cvd_volatility")},
                "rsi": {"enabled": True, "period": 5},
            },
        }
        mtf_one = await ti.compute_multi_tf_workspace_summary("XAUUSD", workspace_config=ws_cfg_two, timeframes=("H1",))
        assert mtf_one["confluence_adjustment"] == 1
        df_bear = pd.DataFrame(
            {
                "open": [200.0 - i * 0.6 for i in range(65)],
                "high": [201.0 - i * 0.6 for i in range(65)],
                "low": [199.0 - i * 0.6 for i in range(65)],
                "close": [199.5 - i * 0.6 for i in range(65)],
                "volume": [100.0] * 65,
            },
            index=pd.date_range("2026-01-01", periods=65, freq="h", tz="UTC"),
        )
        t_store.df = df_bear
        mtf_bear = await ti.compute_multi_tf_workspace_summary(
            "XAUUSD", workspace_config=ws_cfg_fast, timeframes=("H1", "M15")
        )
        assert mtf_bear["overall_bias"] == "BEARISH"
        t_store.df = None
        mtf_empty = await ti.compute_multi_tf_workspace_summary(
            "XAUUSD",
            {
                "overlays": {
                    k: {"enabled": False}
                    for k in (
                        "ema",
                        "sma",
                        "wma",
                        "bollinger",
                        "keltner",
                        "donchian",
                        "vwap",
                        "supertrend",
                        "ichimoku",
                        "pivot_points",
                    )
                },
                "oscillators": {
                    k: {"enabled": False}
                    for k in ("volume", "rsi", "macd", "stochastic", "adx", "atr", "cvd_volatility")
                },
            },
            timeframes=("H1",),
        )
        assert "No active indicators" in mtf_empty["formatted_report"]

        # _save timestamp edge cases (None, NaT, str, naive datetime, invalid object) & get_latest DB fallback
        raw_inds: dict[Any, list[dict[str, Any]]] = {
            None: [{"name": "A", "value": 1}],
            pd.NaT: [{"name": "A", "value": 1}],
            "bad": [{"name": "A", "value": 1}],
            "2026-01-01T00:00:00Z": [{"name": "STR_TS", "value": 2.0}],
            datetime(2026, 1, 2): [{"name": "NAIVE_TS", "value": 3.0}],
        }
        try:
            await ti._save("XAUUSD", "H1", raw_inds)
        except Exception:
            await ti._save(
                "XAUUSD",
                "H1",
                {
                    datetime(2026, 1, 2): [{"name": "NAIVE_TS", "value": 3.0}],
                },
            )
        # Valid string / NaT-from-string branches directly on non-broken keys:
        ts_only: Any = {"NaT": [{"name": "A", "value": 1}], "2026-01-01": [{"name": "GOOD", "value": 1.0}]}
        assert await ti._save("XAUUSD", "H1", ts_only) == 1
        assert (
            await TechnicalIndicatorService(session=None, store=t_store)._save(
                "XAUUSD", "H1", {t0: [{"name": "X", "value": 1}]}
            )
            == 0
        )

        # Resample error path + all-NaN resample fallback path
        t_store.df = pd.DataFrame(
            {
                "open": [100.0, 101.0],
                "high": [102.0, 103.0],
                "low": [99.0, 100.0],
                "close": [np.nan, np.nan],
                "volume": [0.0, 0.0],
            },
            index=pd.to_datetime(["2026-01-01", "2026-01-02"], utc=True),
        )
        await ti._load_ohlcv("XAUUSD", "H4")
        t_store.df = pd.DataFrame(
            {
                "open": [100.0, 101.0],
                "high": [102.0, 103.0],
                "low": [99.0, 100.0],
                "close": [101.0, 102.0],
                "volume": [0.0, 0.0],
            },
            index=pd.Index(["2026-01-01", "2026-01-02"]),
        )
        await ti._load_ohlcv("XAUUSD", "H4")

        TechnicalIndicatorService._HOT_CACHE.clear()
        assert (await ti.get_latest("XAUUSD", "H1", "RSI_14"))["value"] == 52.0
    finally:
        TechnicalIndicatorService._HOT_CACHE.clear()
        MarketDataBus.reset()
        container.reset()
