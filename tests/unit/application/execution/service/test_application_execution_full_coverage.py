"""Comprehensive unit tests achieving 100% coverage across src/monika/application/execution/."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import time
import types
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from monika.application.execution.service import (
    emergency_manager as em_mod,
    order_executor as oe_mod,
    position_synchronizer as ps_mod,
    risk_evaluator as re_mod,
)
from monika.core.primitives import clock
from monika.domain.entities.order_status import OrderStatus
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.database import db as database_db
from monika.infrastructure.database.models import (
    AssetAnalysis,
    DXYData,
    EconomicCalendar,
    FundamentalBrief,
    NewsItem,
    Order,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TradeOutcome,
    TreasuryYield,
    VIXData,
)


@pytest.fixture
def bound_db(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Bind database_db.get_session and execution module get_session hooks to real SQLite db_session."""

    @asynccontextmanager
    async def _session_ctx(*_args: object, **_kwargs: object) -> AsyncIterator[Any]:
        yield db_session

    monkeypatch.setattr(database_db, "get_session", _session_ctx)
    monkeypatch.setattr(oe_mod, "get_session", _session_ctx)
    monkeypatch.setattr(em_mod, "get_session", _session_ctx)
    monkeypatch.setattr(ps_mod, "get_session", _session_ctx)
    monkeypatch.setattr(re_mod, "get_session", _session_ctx)
    return db_session


class _FaultySessionProxy:
    """Minimal proxy wrapping a real SQLite AsyncSession for explicit DB fault injection."""

    def __init__(
        self,
        real_session: Any,
        *,
        fail_execute: bool = False,
        fail_execute_on_call: int | None = None,
        execute_error: Exception | None = None,
        fail_flush: bool = False,
        fail_commit: bool = False,
        fail_commit_on_call: int | None = None,
        fail_add_all: bool = False,
        fail_get: bool = False,
        wrap_scalar_coro_val: int | None = None,
    ) -> None:
        self._real = real_session
        self._fail_execute = fail_execute
        self._fail_execute_on_call = fail_execute_on_call
        self._execute_error = execute_error or RuntimeError("faulty session execute error")
        self._fail_flush = fail_flush
        self._fail_commit = fail_commit
        self._fail_commit_on_call = fail_commit_on_call
        self._fail_add_all = fail_add_all
        self._fail_get = fail_get
        self._wrap_scalar_coro_val = wrap_scalar_coro_val
        self._execute_calls = 0
        self._commit_calls = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    async def execute(self, *args: object, **kwargs: object) -> Any:
        self._execute_calls += 1
        if self._fail_execute or (
            self._fail_execute_on_call is not None and self._execute_calls == self._fail_execute_on_call
        ):
            raise self._execute_error
        if self._wrap_scalar_coro_val is not None:
            val = self._wrap_scalar_coro_val

            async def _coro() -> int:
                return val

            return types.SimpleNamespace(scalar=lambda: _coro(), scalar_one_or_none=lambda: _coro())
        return await self._real.execute(*args, **kwargs)

    async def get(self, entity: object, ident: object) -> Any:
        if self._fail_get:
            raise RuntimeError("faulty session get error")
        return await self._real.get(entity, ident)

    def add_all(self, objs: Any) -> Any:
        if self._fail_add_all:
            raise RuntimeError("faulty session add_all error")
        return self._real.add_all(objs)

    async def flush(self) -> None:
        if self._fail_flush:
            raise RuntimeError("faulty session flush error")
        await self._real.flush()

    async def commit(self) -> None:
        self._commit_calls += 1
        if self._fail_commit or (
            self._fail_commit_on_call is not None and self._commit_calls == self._fail_commit_on_call
        ):
            raise RuntimeError("faulty session commit error")
        await self._real.commit()

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[_FaultySessionProxy]:
        async with self._real.begin_nested():
            yield self


@pytest.fixture
def weekday_clock():
    """Keep RiskGate weekday/session guards deterministic even when CI runs on weekends."""
    with clock.simulated_clock(datetime(2026, 6, 3, 14, 0, tzinfo=UTC)):
        yield


async def _seed_market_context(session: Any, symbol: str = "EURUSD", price: float = 1.1000) -> None:
    now = clock.now()
    for tf in ("M15", "H1", "H4"):
        session.add(
            PriceOHLCV(
                symbol=symbol,
                timeframe=tf,
                timestamp=now,
                open=price * 0.999,
                high=price * 1.001,
                low=price * 0.998,
                close=price,
                volume=1000.0,
            )
        )
    for d_idx in range(6):
        session.add(
            PriceOHLCV(
                symbol=symbol,
                timeframe="D1",
                timestamp=now - timedelta(days=d_idx),
                open=price * 0.999,
                high=price * 1.001,
                low=price * 0.998,
                close=price,
                volume=1000.0,
            )
        )
    for tf in ("H1", "H4", "D1"):
        session.add(
            TechnicalIndicator(
                symbol=symbol,
                timeframe=tf,
                timestamp=now,
                indicator_name="RSI_14",
                value_json='{"value": 55.0}',
            )
        )
    session.add(
        TechnicalIndicator(
            symbol=symbol,
            timeframe="H1",
            timestamp=now,
            indicator_name="ATR_14",
            value_json="0.0050",
        )
    )
    session.add(
        NewsItem(
            source="test_feed",
            title=f"Market steady {symbol}",
            url=f"https://example.invalid/{symbol}",
            currency_tags="USD,EUR,GBP,JPY",
            fetched_at=now,
            impact="LOW",
        )
    )
    eod_prev = now - timedelta(days=1)
    if not await session.scalar(select(DXYData)):
        session.add(DXYData(date=eod_prev, close=104.0))
    if not await session.scalar(select(TreasuryYield)):
        session.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.8, date=eod_prev))
    if not await session.scalar(select(VIXData)):
        session.add(VIXData(date=eod_prev, close=18.0))
    if not await session.scalar(select(EconomicCalendar)):
        session.add(
            EconomicCalendar(
                event_name=f"CPI {symbol}",
                currency="USD",
                impact="low",
                event_time=now + timedelta(days=5),
                fetched_at=now,
            )
        )
    await session.commit()


async def _clear_active_db_state(session: Any) -> None:
    for row in (await session.scalars(select(Position))).all():
        row.status = "closed"
    for row in (await session.scalars(select(PaperTradeRecord))).all():
        row.status = "closed"
    for row in (await session.scalars(select(Order))).all():
        row.status = OrderStatus.CANCELLED
    await session.commit()


def _make_exec_store(
    *,
    open_positions_count: object = None,
    advisory_lock: bool = True,
    skip_order_events: bool = True,
    override_save_pos: bool = False,
    save_pos_result: object = None,
    save_pos_fn: object = None,
    log_result_noop: bool = True,
    on_emit_order_event: object = None,
):
    from monika.infrastructure.database.repositories.execution_order_store_repository import (
        SqlAlchemyExecutionOrderStoreRepository,
    )

    class _ConfigurableExecutionStore(SqlAlchemyExecutionOrderStoreRepository):
        def acquire_advisory_lock(self, key: str, *, tx=None):
            @asynccontextmanager
            async def _ctx():
                yield advisory_lock

            return _ctx()

        async def count_open_positions(self, *, symbol=None, is_paper=None, tx=None):
            if isinstance(open_positions_count, Exception):
                raise open_positions_count
            if open_positions_count is not None:
                return int(open_positions_count)
            return await super().count_open_positions(symbol=symbol, is_paper=is_paper, tx=tx)

        async def count_active_exposure(
            self, *, is_paper=None, use_paper_records=False, exclude_order_id=None, tx=None
        ):
            if isinstance(open_positions_count, Exception):
                raise open_positions_count
            if open_positions_count is not None:
                return int(open_positions_count), 0
            return await super().count_active_exposure(
                is_paper=is_paper,
                use_paper_records=use_paper_records,
                exclude_order_id=exclude_order_id,
                tx=tx,
            )

        def add_record(self, record, *, tx=None):
            if skip_order_events:
                return None
            return super().add_record(record, tx=tx)

        async def flush_tx(self, *, tx=None):
            if skip_order_events:
                return None
            return await super().flush_tx(tx=tx)

        async def emit_order_event(self, *, event_type, payload, correlation_id, actor, tx=None):
            if on_emit_order_event is not None:
                await on_emit_order_event(payload)
            if skip_order_events:
                return None
            return await super().emit_order_event(
                event_type=event_type, payload=payload, correlation_id=correlation_id, actor=actor, tx=tx
            )

        async def save_executed_position(self, **kwargs):
            if save_pos_fn is not None:
                return await save_pos_fn(**kwargs)
            if isinstance(save_pos_result, Exception):
                raise save_pos_result
            if override_save_pos or save_pos_result is not None:
                return save_pos_result
            return await super().save_executed_position(**kwargs)

        async def log_execution_result(self, *, summary_text, analysis_id, tx=None):
            if log_result_noop:
                return None
            return await super().log_execution_result(summary_text=summary_text, analysis_id=analysis_id, tx=tx)

    return _ConfigurableExecutionStore()


def _install_exec_store(**kwargs):
    from monika.core.container import get_container

    store = _make_exec_store(**kwargs)
    get_container().register_instance("execution_order_store", store)
    return store


@pytest.mark.asyncio
async def test_broker_registry_effect_gate_exec_service_health_check_full_coverage() -> None:
    from monika.application.execution.broker_registry import (
        BrokerAdapterRegistry,
        _register_builtins,
        get_active_broker,
        get_broker,
    )
    from monika.application.execution.effect_gate import EffectGate, EffectGateResult
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.execution.health_check import FlakeTolerantHealthChecker

    # 1. BrokerAdapterRegistry & builtins
    saved_adapters = dict(BrokerAdapterRegistry._adapters)
    saved_factories = dict(BrokerAdapterRegistry._adapter_factories)
    saved_active = BrokerAdapterRegistry._active_name
    try:
        BrokerAdapterRegistry.reset()
        assert BrokerAdapterRegistry._active_name == "simulated"
        _register_builtins()

        assert BrokerAdapterRegistry.get("nonexistent_broker") is None
        BrokerAdapterRegistry._active_name = "nonexistent_broker"
        from monika.application.execution.broker_registry import BrokerUnavailableError

        with pytest.raises(BrokerUnavailableError):
            get_active_broker()

        with (
            patch("monika.infrastructure.brokers.mt5_live_adapter.MT5LiveAdapter", return_value="mt5_live_inst"),
            patch(
                "monika.infrastructure.brokers.mt5_remote_gateway_adapter.MT5RemoteGatewayAdapter",
                return_value="remote_inst",
            ),
            patch("monika.infrastructure.brokers.ibkr_adapter.IBKRBrokerAdapter", return_value="ibkr_inst"),
        ):
            BrokerAdapterRegistry._adapters.clear()
            assert get_broker("mt5_live") == "mt5_live_inst"
            assert get_broker("remote_gateway") == "remote_inst"
            assert get_broker("ibkr") == "ibkr_inst"

        BrokerAdapterRegistry._adapters.clear()
        BrokerAdapterRegistry.register("mt5_live", lambda **_kw: None)
        with pytest.raises(BrokerUnavailableError):
            get_broker("multi_account")
    finally:
        BrokerAdapterRegistry._adapters = saved_adapters
        BrokerAdapterRegistry._adapter_factories = saved_factories
        BrokerAdapterRegistry._active_name = saved_active

    # 2. EffectGateResult & EffectGate
    eg_res = EffectGateResult(success=True, result="ok", error=None, aborted=False)
    assert "EffectGateResult" in repr(eg_res)
    eg = EffectGate()
    assert eg.abort_reason == ""

    # 3. ExecutionService paper_trading config variants
    for s_cfg in (
        {"trading": {"paper_trading": {"enabled": True}}},
        {"trading": {"paper_trading": False}},
        {"trading": {"paper_trading": "invalid"}},
        {"paper_trading": True},
        {"paper_trading": "invalid"},
    ):
        svc = ExecutionService(settings=s_cfg, mt5_client=MagicMock())
        assert isinstance(svc.dry_run, bool)

    # 4. FlakeTolerantHealthChecker ping() and connected attribute branches
    class _PingMt5:
        async def ping(self) -> bool:
            return True

    class _ConnAttrMt5:
        connected = True

    hc_ping = FlakeTolerantHealthChecker(mt5_client=_PingMt5())
    assert await hc_ping.is_healthy(force_check=True) is True
    hc_attr = FlakeTolerantHealthChecker(mt5_client=_ConnAttrMt5())
    assert await hc_attr.is_healthy(force_check=True) is True


@pytest.mark.asyncio
async def test_multi_account_adapter_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db
    from monika.application.execution.service.multi_account_adapter import MultiAccountBrokerAdapter
    from monika.infrastructure.brokers.broker_adapter import BrokerAdapter

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    adapter_no_master = MultiAccountBrokerAdapter(master_adapter=None)
    with pytest.raises(RuntimeError, match="No master broker adapter"):
        adapter_no_master._ensure_master()

    class _MockAdapter(BrokerAdapter):
        def __init__(
            self,
            *,
            submit_ok: bool = True,
            raise_err: bool = False,
            equity: float = 10000.0,
        ) -> None:
            self.submit_ok = submit_ok
            self.raise_err = raise_err
            self.equity = equity

        async def get_tick(self, symbol: str) -> dict[str, object]:
            return {"symbol": symbol, "bid": 1.1000, "ask": 1.1002}

        async def submit_order(self, order: object, **_kwargs: object) -> dict[str, object]:
            if self.raise_err:
                raise RuntimeError("slave submit boom")
            if not self.submit_ok:
                return {"success": False, "error": "rejected"}
            return {"success": True, "ticket": 101, "price": 1.1000}

        async def cancel_order(self, client_order_id: str) -> bool:
            return True

        async def get_orders(self, symbol: str | None = None) -> list[dict[str, object]]:
            if self.raise_err:
                raise RuntimeError("orders err")
            return [{"ticket": 1, "symbol": symbol or "EURUSD"}]

        async def get_positions(self) -> list[dict[str, object]]:
            if self.raise_err:
                raise RuntimeError("pos err")
            return [{"ticket": 55, "symbol": "EURUSD"}]

        async def get_account_info(self) -> dict[str, object]:
            if self.raise_err:
                raise RuntimeError("info err")
            return {"balance": self.equity, "equity": self.equity, "margin": 100.0, "free_margin": self.equity - 100.0}

        async def close_position(self, ticket: int, lots: float | None = None) -> dict[str, object]:
            if self.raise_err:
                raise RuntimeError("close err")
            return {"success": True, "ticket": ticket, "lots": lots}

        async def close_all_positions(self, comment: str = "KillSwitch") -> dict[str, object]:
            if self.raise_err:
                raise RuntimeError("close all err")
            return {"closed": 1, "failed": 0, "errors": []}

    master_fail = _MockAdapter(submit_ok=False)
    ma_fail = MultiAccountBrokerAdapter(master_adapter=master_fail)
    assert (await ma_fail.submit_order({"symbol": "EURUSD", "side": "buy", "volume": 0.1}))["success"] is False

    master_ok = _MockAdapter(submit_ok=True, equity=10000.0)
    ma = MultiAccountBrokerAdapter(master_adapter=master_ok)
    assert (await ma.get_tick("EURUSD"))["symbol"] == "EURUSD"

    # No slaves
    res_no_slaves = await ma.submit_order({"symbol": "EURUSD", "side": "buy", "volume": 0.1})
    assert res_no_slaves["success"] is True and "slaves_replicated" not in res_no_slaves

    # Add slaves (one good, one failing) & remove slave
    slave_ok = _MockAdapter(submit_ok=True, equity=20000.0)
    slave_err = _MockAdapter(raise_err=True)
    ma.add_slave("s_temp", slave_ok)
    ma.remove_slave("s_temp")
    ma.remove_slave("s_nonexistent")
    ma.add_slave("s_ok", slave_ok)
    ma.add_slave("s_err", slave_err)

    res_rep = await ma.submit_order({"symbol": "EURUSD", "side": "buy", "volume": 0.1})
    assert res_rep["slaves_replicated"]["s_ok"]["success"] is True
    assert res_rep["slaves_replicated"]["s_err"]["success"] is False

    assert await ma.cancel_order("cid_1") is True
    orders = await ma.get_orders("EURUSD")
    assert len(orders) == 2
    positions = await ma.get_positions()
    assert len(positions) == 2
    acc_info = await ma.get_account_info()
    assert acc_info["is_multi_account"] is True and "error" in acc_info["accounts"]["slave_s_err"]

    close_res = await ma.close_position(101, lots=0.1)
    assert close_res["success"] is True

    close_all_res = await ma.close_all_positions()
    assert close_all_res["closed"] == 2 and close_all_res["failed"] == 1


@pytest.mark.asyncio
async def test_order_executor_lifecycle_reconciliation_risk_eval_trade_confirm_full_coverage(
    db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from monika.application.execution.execution_service import ExecutionService
    import monika.application.execution.service.emergency_manager as em_mod
    import monika.application.execution.service.order_executor as oe_mod
    from monika.application.execution.service.order_executor import AnalysisPrunerState
    from monika.application.execution.service.order_lifecycle_service import OrderLifecycleService
    import monika.application.execution.service.position_synchronizer as ps_mod
    from monika.application.execution.service.reconciliation import ReconciliationHelper
    import monika.application.execution.service.risk_evaluator as re_mod
    from monika.domain.ports import UnitOfWorkPort
    from monika.domain.risk.approval_hub import ApprovalHub

    # 1. Execution service modules expose port-backed callable get_session without direct infra import
    for mod in (oe_mod, em_mod, ps_mod, re_mod):
        assert callable(mod.get_session)
        assert mod.get_session.__module__ == mod.__name__

    @asynccontextmanager
    async def _local_sess_ctx(*_args: object, **_kwargs: object) -> AsyncIterator[Any]:
        yield db_session

    for tgt_mod in (database_db, oe_mod, em_mod, ps_mod, re_mod):
        monkeypatch.setattr(tgt_mod, "get_session", _local_sess_ctx)
    bound_db = db_session

    # AnalysisPrunerState
    assert isinstance(AnalysisPrunerState.get_last_cleanup_time(), float)
    AnalysisPrunerState.reset()
    assert AnalysisPrunerState.get_last_cleanup_time() >= 0.0

    # 2. OrderLifecycleService with real Order in SQLite
    real_ord = Order(
        client_order_id="cid_1",
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.1000,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="lc_s1",
    )
    bound_db.add(real_ord)
    await bound_db.commit()

    with pytest.raises(RuntimeError, match="faulty session flush error"):
        await OrderLifecycleService.transition_order_state(
            _FaultySessionProxy(bound_db, fail_flush=True), real_ord, OrderStatus.SUBMITTED
        )

    with (
        patch(
            "monika.infrastructure.database.event_store.TradingEventStore.emit",
            AsyncMock(side_effect=RuntimeError("es err")),
        ),
        patch(
            "monika.application.execution.service.order_lifecycle_service.get_event_bus",
            side_effect=RuntimeError("eb err"),
        ),
    ):
        evt = await OrderLifecycleService.transition_order_state(
            bound_db, real_ord, OrderStatus.FILLED, reason="ok", ticket=100, executed_price=1.1000
        )
        assert evt is not None

    # 3. ReconciliationHelper
    class _FakeUoW(UnitOfWorkPort):
        def __init__(self) -> None:
            self._positions = MagicMock(
                get_recent_executed_analysis_ids=AsyncMock(return_value=[10]),
                get_recent_order_executed_analysis_ids=AsyncMock(return_value=[12]),
            )
            self._trade_proposals = MagicMock(
                get_recent_executed_analysis_ids=AsyncMock(return_value=[11]),
            )

        @property
        def positions(self) -> MagicMock:
            return self._positions

        @property
        def trade_proposals(self) -> MagicMock:
            return self._trade_proposals

        async def __aenter__(self) -> _FakeUoW:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

        async def flush(self) -> None:
            return None

    cache_dict: dict[int, float] = {}
    restored = await ReconciliationHelper.restore_executed_ids_from_db(_FakeUoW(), cache_dict)
    assert restored == 3 and {10, 11, 12}.issubset(cache_dict.keys())

    uow_err = _FakeUoW()
    uow_err.positions.get_recent_executed_analysis_ids = AsyncMock(side_effect=RuntimeError("repo err"))
    assert await ReconciliationHelper.restore_executed_ids_from_db(uow_err, {}) == 0

    # 4. RiskEvaluatorMixin (via ExecutionService)
    exec_obj = ExecutionService(
        settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}},
        mt5_client=SimulatedBrokerAdapter(),
    )
    exec_obj.broker_adapter = None

    assert await exec_obj._count_open_positions(bound_db, symbol="EURUSD") == 0
    assert (
        await exec_obj._count_open_positions(_FaultySessionProxy(bound_db, wrap_scalar_coro_val=5), symbol="EURUSD")
        == 5
    )

    with pytest.raises(RuntimeError, match="cnt err"):
        await exec_obj._count_open_positions(
            _FaultySessionProxy(bound_db, fail_execute=True, execute_error=RuntimeError("cnt err"))
        )

    exec_obj.settings["trading"] = {"risk": {"dynamic_risk_scaling": True}}
    with patch(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(return_value={"by_symbol": {"EURUSD": {"trades": 1}}}),
    ):
        assert await exec_obj._get_dynamic_risk_percent(bound_db, "EURUSD", 1.0) == 1.0

    with patch(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(side_effect=RuntimeError("perf err")),
    ):
        assert await exec_obj._get_dynamic_risk_percent(bound_db, "EURUSD", 1.0) == 0.5

    # _get_current_price branches with real PriceOHLCV fallback
    exec_obj.mt5 = MagicMock(
        get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "fetched_at": time.time() - 300.0})
    )
    _, is_stale_f, _ = await exec_obj._get_current_price("EURUSD", "buy")
    assert is_stale_f is True

    exec_obj.mt5 = MagicMock(
        get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": datetime(2020, 1, 1, 12, 0, 0)})
    )
    _, is_stale_t, _ = await exec_obj._get_current_price("EURUSD", "buy")
    assert is_stale_t is True

    exec_obj.mt5 = MagicMock(get_current_price=AsyncMock(side_effect=RuntimeError("mt5 down")))
    exec_obj.dry_run = False
    assert (await exec_obj._get_current_price("EURUSD", "buy"))[0] == 0.0

    exec_obj.dry_run = True
    assert (await exec_obj._get_current_price("EURUSD", "buy"))[0] == 0.0
    bound_db.add(
        PriceOHLCV(
            symbol="EURUSD",
            timeframe="M15",
            timestamp=datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC),
            open=1.1200,
            high=1.1250,
            low=1.1190,
            close=1.1234,
            volume=100.0,
        )
    )
    await bound_db.commit()
    assert (await exec_obj._get_current_price("EURUSD", "buy"))[0] == 1.1234

    # _get_equity branches
    async def _coro_bad_eq() -> str:
        return "not_a_float"

    async def _coro_info() -> dict[str, object]:
        return {"equity": _coro_bad_eq()}

    exec_obj.mt5 = MagicMock(get_account_info=AsyncMock(return_value=_coro_info()))
    assert await exec_obj._get_equity() is None

    exec_obj.mt5 = MagicMock(get_account_info=AsyncMock(side_effect=RuntimeError("eq err")))
    assert await exec_obj._get_equity() is None

    # 5. ApprovalHub canonical confirmation gate
    hub = ApprovalHub.get_instance()
    assert hub is not None


@pytest.mark.asyncio
async def test_self_healing_executor_full_coverage() -> None:
    from monika.application.execution.service.self_healing_executor import MT5SelfHealingExecutor

    class _FakeHealerAdapter:
        def __init__(self, positions=None):
            self._positions = positions or []
            self.submitted_calls = 0

        async def get_positions(self):
            return list(self._positions)

        async def submit_order(self, *args, **kwargs):
            self.submitted_calls += 1
            return {"success": False, "retcode": 10016, "error": "invalid stops"}

    adapter = _FakeHealerAdapter(positions=[{"symbol": "EURUSD", "comment": "c1", "ticket": 777, "price_open": 1.1000}])
    healer = MT5SelfHealingExecutor(broker_adapter=adapter)

    # Already successful
    assert (await healer.heal_and_reexecute(MagicMock(), {"success": True}, sl=1.0950, tp=1.1050, comment="c1"))[
        "success"
    ] is True

    # Ambiguous failure reconciles in-flight position without automatic retry
    order_obj = MagicMock(symbol="EURUSD", comment="c1", client_order_id="cid_1", volume=0.1, requested_price=1.1000)

    res_reconciled = await healer.heal_and_reexecute(
        order_obj,
        {"success": False, "retcode": 10016, "error": "invalid stops"},
        sl=1.0950,
        tp=1.1050,
        comment="c1",
    )
    assert res_reconciled["success"] is True and res_reconciled["ticket"] == 777
    assert adapter.submitted_calls == 0

    # Non-in-flight rejection fails closed with reconciliation_required=True and zero auto-retries
    adapter._positions = []
    res_nonrec = await healer.heal_and_reexecute(
        order_obj, {"success": False, "retcode": 10019, "error": "no money"}, sl=1.0950, tp=1.1050, comment="c1"
    )
    assert res_nonrec["success"] is False
    assert res_nonrec["retcode"] == 10019
    assert adapter.submitted_calls == 0

    # Timeout in heal_and_reexecute
    async def _timeout_wait_for(coro: object, *args: object, **kwargs: object) -> object:
        if hasattr(coro, "close"):
            getattr(coro, "close")()
        raise TimeoutError("timed out")

    with patch("asyncio.wait_for", side_effect=_timeout_wait_for):
        res_to = await healer.heal_and_reexecute(
            order_obj, {"success": False, "retcode": 10004}, sl=1.0950, tp=1.1050, comment="c1"
        )
        assert res_to["success"] is False

    # _snap_volume_down branches: rounds down & fails closed below min_lot
    assert healer._snap_volume_down(0.123, 0.01, 100.0, 0.01) == 0.12
    assert healer._snap_volume_down(0.004, 0.01, 100.0, 0.01) is None


@pytest.mark.asyncio
async def test_emergency_manager_full_coverage(bound_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.agent.estop import disarm_estop
    from monika.application.execution.execution_service import ExecutionService

    svc = ExecutionService(
        settings={
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "trading": {"mt5": {"magic": 20250101}},
        },
        mt5_client=SimulatedBrokerAdapter(),
        dry_run=True,
    )
    svc.broker_adapter = None
    svc.mt5 = MagicMock(
        close_position=AsyncMock(return_value={"success": True, "profit": 25.0}),
        get_current_price=AsyncMock(return_value={"bid": 1.1050, "ask": 1.1052}),
        cancel_all_pending_orders=AsyncMock(side_effect=RuntimeError("cancel err")),
        close_all_positions=AsyncMock(return_value={"closed": 1, "failed": 0, "total": 1, "errors": []}),
        get_open_positions=AsyncMock(
            return_value=[{"ticket": 501, "magic": 20250101, "symbol": "EURUSD", "profit": 10.0}]
        ),
    )

    async def _bad_eq_coro() -> object:
        async def _coro() -> str:
            return "not_a_float"

        return _coro()

    monkeypatch.setattr(svc, "_get_equity", _bad_eq_coro)

    # Populate 500 ticket locks to trigger cleanup
    svc._ticket_locks = {i: asyncio.Lock() for i in range(500)}
    lk = svc.get_ticket_lock(999)
    assert len(svc._ticket_locks) < 500

    # Duplicate close in progress rejects (RC-18: modifying SL waits instead of false-rejecting)
    svc._closing_tickets = {999}
    res_locked = await svc.close_position_by_ticket(999)
    assert res_locked["success"] is False
    svc._closing_tickets.clear()

    # Already closed in DB & Paper position close via close_position_by_ticket
    bound_db.add(
        Position(
            mt5_ticket=100,
            symbol="EURUSD",
            direction="buy",
            volume=1.0,
            entry_price=1.1000,
            status="closed",
            is_paper=False,
            source_strategy_id="em_100",
        )
    )
    an_p = AssetAnalysis(id=77, symbol="EURUSD", decision="sell", confidence=0.8, generated_at=datetime.now(UTC))
    an_l = AssetAnalysis(id=88, symbol="EURUSD", decision="buy", confidence=0.8, generated_at=datetime.now(UTC))
    bound_db.add_all([an_p, an_l])
    await bound_db.commit()

    res_already = await svc.close_position_by_ticket(100)
    assert res_already["already_closed"] is True

    pos_paper = Position(
        mt5_ticket=101,
        symbol="EURUSD",
        direction="sell",
        status="open",
        is_paper=True,
        volume=1.0,
        entry_price=1.1000,
        analysis_id=77,
        source_strategy_id="em_101",
    )
    paper_rec = PaperTradeRecord(
        analysis_id=77,
        symbol="EURUSD",
        direction="sell",
        status="open",
        entry_price=1.1000,
        stop_loss=1.1050,
        take_profit=1.0900,
        risk_pct=1.0,
        opened_at=datetime.now(UTC) - timedelta(hours=2),
    )
    bound_db.add_all(
        [
            pos_paper,
            paper_rec,
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="M15",
                timestamp=datetime.now(UTC),
                open=1.0950,
                high=1.0960,
                low=1.0940,
                close=1.0950,
                volume=100.0,
            ),
        ]
    )
    await bound_db.commit()

    # 1. Partial close via mt5.get_current_price
    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.0960, "ask": 1.0962})
    await svc.close_paper_position(bound_db, pos_paper, "user", "partial", volume=0.4)
    await bound_db.refresh(pos_paper)
    assert pos_paper.volume == 0.6

    # 2. Full close with mt5 object tick falling back to real DB PriceOHLCV bar + OutcomeLinker error
    svc.mt5.get_current_price = AsyncMock(return_value=MagicMock(bid=0.0, ask=0.0))
    with patch(
        "monika.application.analysis.memory.outcome_linker.OutcomeLinker.process_closed_position",
        AsyncMock(side_effect=RuntimeError("linker err")),
    ):
        res_p_close = await svc.close_paper_position(bound_db, pos_paper, "user", "manual")
        assert res_p_close["success"] is True

    # 3. Close via close_position_by_ticket when db_pos.is_paper is True
    pos_paper.status = "open"
    pos_paper.volume = 1.0
    paper_rec.status = "open"
    await bound_db.commit()
    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.0960, "ask": 1.0962})
    res_tkt = await svc.close_position_by_ticket(101, volume=0.2)
    await bound_db.refresh(pos_paper)
    assert res_tkt["success"] is True
    assert pos_paper.volume == 0.8
    pos_paper.status = "closed"
    paper_rec.status = "closed"
    await bound_db.commit()

    # 4. Live close: broker_adapter pnl->profit mapping, partial & full close, TimeoutError, OutcomeLinker naive timestamps & error, real RiskGate update
    pos_live = Position(
        mt5_ticket=102,
        symbol="EURUSD",
        direction="buy",
        status="open",
        is_paper=False,
        volume=1.0,
        entry_price=1.1000,
        pnl=0.0,
        analysis_id=88,
        opened_at=datetime(2026, 5, 1, 10, 0, 0),
        closed_at=datetime(2026, 5, 1, 12, 0, 0),
        source_strategy_id="em_102",
    )
    bound_db.add(pos_live)
    await bound_db.commit()
    svc.broker_adapter = MagicMock(close_position=AsyncMock(return_value={"success": True, "pnl": 50.0}))
    await svc.close_position_by_ticket(102, volume=0.3)
    await bound_db.refresh(pos_live)
    assert pos_live.volume == 0.7

    svc.dry_run = False
    with patch(
        "monika.application.analysis.memory.outcome_linker.OutcomeLinker.process_closed_position",
        AsyncMock(side_effect=RuntimeError("real linker err")),
    ):
        await svc.close_position_by_ticket(102)
        await bound_db.refresh(pos_live)
        assert pos_live.status == "closed"

    # TimeoutError branch
    svc.broker_adapter = MagicMock(close_position=AsyncMock(side_effect=TimeoutError("timeout")))
    res_to = await svc.close_position_by_ticket(103)
    assert res_to["success"] is False

    # 5. trigger_circuit_breaker notifier exception (real RiskGate pause_trading in SQLite)
    with patch.object(
        em_mod, "AgentNotifier", return_value=MagicMock(send_warning=AsyncMock(side_effect=RuntimeError("n")))
    ):
        cb_res = await svc.trigger_circuit_breaker("FlashCrash", 60)
        assert cb_res["success"] is True

    # 6. kill_switch branches: mt5 close_all_positions, real PaperTradeRecord cleanup, notifier errors
    await _clear_active_db_state(bound_db)
    svc.broker_adapter = None
    svc.mt5.sync_positions_from_mt5 = AsyncMock()
    open_paper_1 = PaperTradeRecord(
        symbol="EURUSD",
        entry_price=1.1000,
        stop_loss=1.1050,
        take_profit=1.0900,
        direction="sell",
        risk_pct=1.0,
        status="open",
        opened_at=datetime.now(UTC) - timedelta(hours=1),
    )
    open_paper_2 = PaperTradeRecord(
        symbol="EURUSD",
        entry_price=0.0,
        stop_loss=0.0,
        take_profit=0.0,
        direction="buy",
        status="open",
        opened_at=None,
    )
    bound_db.add_all([open_paper_1, open_paper_2])
    await bound_db.commit()

    with (
        patch("asyncio.sleep", AsyncMock()),
        patch(
            "monika.infrastructure.notifications.telegram_notifier.AgentNotifier.send_critical",
            AsyncMock(side_effect=RuntimeError("crit err")),
        ),
    ):
        ks_ok = await svc.kill_switch(reason="test_ks")
        assert ks_ok["paper_closed"] >= 2

    # kill_switch DB execute failure (fail-closed)
    svc_no_mt5 = ExecutionService(
        settings={"paper_trading": {"enabled": True}}, mt5_client=MagicMock(spec=[]), dry_run=True
    )
    orig_em_get_session = em_mod.get_session

    @asynccontextmanager
    async def _fail_em_sess(*_a: object, **_k: object) -> AsyncIterator[Any]:
        yield _FaultySessionProxy(bound_db, fail_execute=True)

    monkeypatch.setattr(em_mod, "get_session", _fail_em_sess)
    try:
        with (
            patch("asyncio.sleep", AsyncMock()),
            pytest.raises(RuntimeError, match="faulty session execute error"),
        ):
            await svc_no_mt5.kill_switch(reason="test_ks2")
    finally:
        monkeypatch.setattr(em_mod, "get_session", orig_em_get_session)
    disarm_estop()
    if svc.effect_gate is not None:
        svc.effect_gate.reset()
    if svc_no_mt5.effect_gate is not None:
        svc_no_mt5.effect_gate.reset()

    # 7. resume_trading without session against real RiskGate + SQLite
    await svc.resume_trading(session=None, requested_by="admin")

    # 8. close_positions_batch (live & paper, profit_only, loss_only, symbol filter) against real Positions
    await _clear_active_db_state(bound_db)
    svc.dry_run = True
    svc.broker_adapter = MagicMock(
        get_open_positions=AsyncMock(
            return_value=[
                {"ticket": None},
                {"ticket": 201, "symbol": "GBPUSD", "profit": 10.0},
                {"ticket": 202, "symbol": "EURUSD", "profit": -5.0},
                {"ticket": 203, "symbol": "EURUSD", "profit": 15.0},
                {"ticket": 204, "symbol": "EURUSD", "profit": 20.0},
            ]
        )
    )
    bound_db.add_all(
        [
            Position(
                mt5_ticket=202,
                symbol="EURUSD",
                is_paper=True,
                pnl=-5.0,
                direction="buy",
                volume=0.1,
                entry_price=1.10,
                status="open",
                source_strategy_id="em_b1",
            ),
            Position(
                mt5_ticket=203,
                symbol="EURUSD",
                is_paper=True,
                pnl=10.0,
                direction="buy",
                volume=0.1,
                entry_price=1.10,
                status="open",
                source_strategy_id="em_b2",
            ),
            Position(
                mt5_ticket=204,
                symbol="EURUSD",
                is_paper=True,
                pnl=15.0,
                direction="buy",
                volume=0.1,
                entry_price=1.10,
                status="open",
                source_strategy_id="em_b3",
            ),
        ]
    )
    await bound_db.commit()

    with patch.object(
        svc,
        "close_position_by_ticket",
        AsyncMock(side_effect=[{"success": True}, {"success": False, "error": "err204"}]),
    ):
        cf_res = await svc.close_positions_batch(filter_type="profit_only", symbol="EURUSD")
        assert cf_res["success"] is False

    svc.broker_adapter = None
    svc.mt5.get_open_positions = AsyncMock(return_value=[{"ticket": 205, "symbol": "EURUSD", "profit": 10.0}])
    await svc.close_positions_batch(filter_type="loss_only", symbol="EURUSD")
    await _clear_active_db_state(bound_db)


@pytest.mark.asyncio
async def test_position_synchronizer_full_coverage(bound_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.execution.service.position_synchronizer import DEAL_REASON_SL, DEAL_REASON_TP

    from monika.application.execution.execution_service import ExecutionService

    ps = ExecutionService(
        settings={
            "execution": {"mt5_common_dir": "C:/tmp/mt5"},
            "trading": {
                "auto_execute": True,
                "risk": {"max_daily_sl_hits": 2, "pause_on_sl_limit": True, "sl_cooldown_hours": 2},
            },
        },
        mt5_client=SimulatedBrokerAdapter(),
        dry_run=False,
    )
    ps.broker_adapter = None
    ps.mt5 = MagicMock(
        sync_positions_from_mt5=AsyncMock(return_value={"closed_positions": []}),
        get_open_positions=AsyncMock(return_value=[{"ticket": 301, "volume": 0.0}]),
        get_account_info=AsyncMock(side_effect=RuntimeError("acct err")),
        modify_position=AsyncMock(return_value={"success": True}),
        get_current_price=AsyncMock(return_value={"bid": 1.1050, "ask": 1.0950}),
        get_orders=AsyncMock(return_value=[]),
    )

    # 1. sync_positions_from_mt5 with and without session
    await ps.sync_positions_from_mt5(session=bound_db)
    with patch.object(ps, "sync_positions", AsyncMock(return_value={"ok": True})):
        await ps.sync_positions_from_mt5(session=None)

    # 2. sync_positions full flow with real AssetAnalysis, Position, RiskGate.update_risk_state in SQLite
    now = datetime.now(UTC)
    bound_db.add(
        AssetAnalysis(id=55, symbol="EURUSD", decision="buy", confidence=0.8, generated_at=now - timedelta(hours=3))
    )
    db_open_pos = Position(
        mt5_ticket=301,
        symbol="EURUSD",
        direction="buy",
        volume=0.5,
        entry_price=1.10,
        status="open",
        is_paper=False,
        source_strategy_id="ps_301",
    )
    bound_db.add(db_open_pos)
    await bound_db.commit()

    pos_sl = MagicMock(
        id=1,
        mt5_ticket=301,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        pnl=-50.0,
        opened_at=now - timedelta(hours=2),
        closed_at=now,
        _mt5_close_reason=DEAL_REASON_SL,
        _mt5_exit_price=None,
        comment="",
    )
    pos_tp = MagicMock(
        id=2,
        mt5_ticket=302,
        symbol="EURUSD",
        direction="sell",
        volume=0.1,
        entry_price=1.1000,
        sl=1.1050,
        tp=1.0900,
        pnl=100.0,
        opened_at=now - timedelta(hours=1),
        closed_at=now,
        _mt5_close_reason=DEAL_REASON_TP,
        _mt5_exit_price=1.0900,
        comment="",
    )
    pos_trail = MagicMock(
        id=3,
        mt5_ticket=303,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.1010,
        tp=1.1100,
        pnl=10.0,
        opened_at=None,
        closed_at=None,
        _mt5_close_reason=999,
        _mt5_exit_price=1.1010,
        comment="trailing_sl",
    )
    pos_be = MagicMock(
        id=4,
        mt5_ticket=304,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.1000,
        tp=1.1100,
        pnl=0.0,
        opened_at=None,
        closed_at=None,
        _mt5_close_reason=999,
        _mt5_exit_price=1.1000,
        comment="breakeven",
    )
    pos_part = MagicMock(
        id=5,
        mt5_ticket=305,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        pnl=20.0,
        opened_at=None,
        closed_at=None,
        _mt5_close_reason=999,
        _mt5_exit_price=1.1020,
        comment="partial",
    )
    pos_other = MagicMock(
        id=6,
        mt5_ticket=306,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        pnl=5.0,
        opened_at=None,
        closed_at=None,
        _mt5_close_reason=999,
        _mt5_exit_price=1.1005,
        comment="manual",
    )

    ps.mt5.sync_positions_from_mt5 = AsyncMock(
        return_value={"closed_positions": [pos_sl, pos_tp, pos_trail, pos_be, pos_part, pos_other]}
    )

    with (
        patch(
            "monika.application.analysis.memory.outcome_linker.OutcomeLinker.process_closed_position",
            AsyncMock(side_effect=RuntimeError("bg linker err")),
        ),
        patch(
            "monika.application.benchmark.trade_trajectory_logger.TradeTrajectoryLogger.update_trajectory_outcome",
            side_effect=RuntimeError("traj err"),
        ),
        patch(
            "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.HeartbeatManager.check_ea_alive",
            return_value=(False, 120),
        ),
        patch(
            "monika.infrastructure.notifications.telegram_notifier.AgentNotifier.send_critical",
            AsyncMock(side_effect=RuntimeError("alert err")),
        ),
    ):
        await ps.sync_positions()
        if getattr(ps, "_bg_tasks", None):
            await asyncio.gather(*list(ps._bg_tasks), return_exceptions=True)

    # Also cover gate.update_risk_state fault & PositionRepository/DB/HeartbeatManager errors
    orig_ps_get_session = ps_mod.get_session

    @asynccontextmanager
    async def _fail_ps_sess(*_a: object, **_k: object) -> AsyncIterator[Any]:
        yield _FaultySessionProxy(bound_db, fail_execute=True)

    ps.mt5.sync_positions_from_mt5 = AsyncMock(return_value={"closed_positions": [pos_other]})
    monkeypatch.setattr(ps_mod, "get_session", _fail_ps_sess)
    try:
        with (
            patch.object(ps.gate, "update_risk_state", AsyncMock(side_effect=RuntimeError("gate update err"))),
            patch(
                "monika.infrastructure.database.repositories.position_repository.PositionRepository",
                side_effect=RuntimeError("repo err"),
            ),
            patch(
                "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.HeartbeatManager",
                side_effect=RuntimeError("hb err"),
            ),
        ):
            await ps.sync_positions()
            if getattr(ps, "_bg_tasks", None):
                await asyncio.gather(*list(ps._bg_tasks), return_exceptions=True)
    finally:
        monkeypatch.setattr(ps_mod, "get_session", orig_ps_get_session)

    # 3. _handle_stop_loss_hit: real PaperTradeRecord SL hits >= max_daily_sl trigger real RiskGate.pause_trading
    for _i in range(3):
        bound_db.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.10,
                stop_loss=1.095,
                take_profit=1.11,
                status="closed",
                closed_at=now,
                exit_reason="sl_hit",
            )
        )
    await bound_db.commit()
    with patch(
        "monika.infrastructure.notifications.telegram_notifier.AgentNotifier.send_warning",
        AsyncMock(side_effect=RuntimeError("sl notif err")),
    ):
        await ps._handle_stop_loss_hit(bound_db, pos_sl)

    # 4. modify_position_sl_tp against real Positions & PaperTradeRecords
    ps._closing_tickets = set()
    ps._closing_tickets.add(401)
    assert (await ps.modify_position_sl_tp(401, sl=1.09))["success"] is False
    ps._closing_tickets.clear()

    class _LockAddsTicket:
        async def __aenter__(self) -> None:
            ps._closing_tickets.add(402)

        async def __aexit__(self, *_a: object) -> None:
            ps._closing_tickets.discard(402)

    with patch.object(ps, "get_ticket_lock", return_value=_LockAddsTicket()):
        assert (await ps.modify_position_sl_tp(402, sl=1.09))["success"] is False

    bound_db.add_all(
        [
            Position(
                mt5_ticket=403,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.10,
                sl=1.08,
                tp=1.12,
                status="closed",
                is_paper=False,
                source_strategy_id="ps_403",
            ),
            Position(
                mt5_ticket=404,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.10,
                sl=1.08,
                tp=1.12,
                analysis_id=55,
                status="open",
                is_paper=True,
                source_strategy_id="ps_404",
            ),
            Position(
                mt5_ticket=405,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.10,
                sl=1.08,
                tp=1.12,
                status="open",
                is_paper=False,
                source_strategy_id="ps_405",
            ),
        ]
    )
    await bound_db.commit()
    assert (await ps.modify_position_sl_tp(403, sl=1.09))["success"] is False

    with patch("monika.application.analytics.paper_tracker.PaperTracker.update_paper_trade_sl", AsyncMock()):
        res_mod_p = await ps.modify_position_sl_tp(404, sl=1.09, tp=1.13)
        assert res_mod_p["paper"] is True

    ps.mt5.modify_position = AsyncMock(return_value={"success": True})
    assert (await ps.modify_position_sl_tp(405, sl=1.09, tp=1.13))["success"] is True
    ps.mt5.modify_position = AsyncMock(return_value={"success": False, "error": "mod err"})
    assert (await ps.modify_position_sl_tp(405, sl=1.09, tp=1.13))["success"] is False

    # 5. apply_immediate_breakeven against real open Positions in SQLite
    ps.rate_throttler = None
    await _clear_active_db_state(bound_db)
    res_be_empty = await ps.apply_immediate_breakeven(symbol="EURUSD", ticket=500)
    assert res_be_empty["updated_count"] == 0

    bound_db.add_all(
        [
            Position(
                mt5_ticket=501,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.2000,
                sl=1.1900,
                tp=1.2200,
                status="open",
                is_paper=False,
                source_strategy_id="ps_501",
            ),
            Position(
                mt5_ticket=502,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1000,
                sl=1.1000,
                tp=1.1200,
                status="open",
                is_paper=False,
                source_strategy_id="ps_502",
            ),
            Position(
                mt5_ticket=503,
                symbol="EURUSD",
                direction="sell",
                volume=0.1,
                entry_price=1.1000,
                sl=1.1000,
                tp=1.0800,
                status="open",
                is_paper=False,
                source_strategy_id="ps_503",
            ),
            Position(
                mt5_ticket=504,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1000,
                sl=1.0900,
                tp=1.1200,
                status="open",
                is_paper=True,
                source_strategy_id="ps_504",
            ),
            Position(
                mt5_ticket=505,
                symbol="EURUSD",
                direction="sell",
                volume=0.1,
                entry_price=1.1000,
                sl=1.1100,
                tp=1.0800,
                status="open",
                is_paper=False,
                source_strategy_id="ps_505",
            ),
            Position(
                mt5_ticket=506,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1000,
                sl=1.0900,
                tp=1.1200,
                status="open",
                is_paper=False,
                source_strategy_id="ps_506",
            ),
        ]
    )
    await bound_db.commit()

    ps.mt5.get_current_price = AsyncMock(
        side_effect=[
            RuntimeError("quote err"),
            {"bid": 1.1050, "ask": 1.0950},
            {"bid": 1.1050, "ask": 1.0950},
            {"bid": 1.1050, "ask": 1.0950},
            {"bid": 1.1050, "ask": 1.0950},
            {"bid": 1.1050, "ask": 1.0950},
        ]
    )
    ps.mt5.modify_position = AsyncMock(side_effect=[{"success": True}, {"success": False, "error": "be err"}])
    res_be_all = await ps.apply_immediate_breakeven(only_profit=True)
    assert res_be_all["updated_count"] == 2
    await _clear_active_db_state(bound_db)

    # 6. reconcile_inflight_orders with real Orders in SQLite + _FaultySessionProxy for execute2/flush fault
    ord_match = Order(
        client_order_id="cid_match",
        mt5_ticket=601,
        symbol="EURUSD",
        direction="buy",
        order_type="market",
        requested_volume=0.1,
        requested_price=1.1000,
        analysis_id=55,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="ps_rec1",
    )
    ord_unmatch = Order(
        client_order_id="cid_unmatch",
        mt5_ticket=699,
        symbol="GBPUSD",
        direction="buy",
        order_type="market",
        requested_volume=0.1,
        requested_price=1.2500,
        replay_policy="never",
        status=OrderStatus.SUBMITTED,
        source_strategy_id="ps_rec2",
    )
    bound_db.add_all([ord_match, ord_unmatch])
    await bound_db.commit()
    ord_match.params_json = '{"sl": 1.0950, "tp": 1.1100}'

    ps.mt5.get_open_positions = AsyncMock(side_effect=RuntimeError("mt5 down"))
    rec_abort = await ps.reconcile_inflight_orders()
    assert rec_abort["reconciled"] == 0

    ps.mt5.get_open_positions = AsyncMock(
        return_value=[
            {
                "ticket": 601,
                "symbol": "EURUSD",
                "direction": "buy",
                "comment": "cid_match",
                "price_open": 1.1001,
                "volume": 0.1,
            }
        ]
    )
    ps.mt5.get_orders = AsyncMock(return_value=[])
    rec_proxy = _FaultySessionProxy(
        bound_db, fail_execute_on_call=2, execute_error=RuntimeError("pos lookup err"), fail_flush=True
    )

    @asynccontextmanager
    async def _rec_sess_cm(*_a: object, **_k: object) -> AsyncIterator[Any]:
        yield rec_proxy

    monkeypatch.setattr(ps_mod, "get_session", _rec_sess_cm)
    try:
        with (
            patch.object(ps_mod.OrderLifecycleService, "transition_order_state", AsyncMock()),
            patch(
                "monika.infrastructure.notifications.telegram_notifier.AgentNotifier.send_critical",
                AsyncMock(side_effect=RuntimeError("crit err")),
            ),
        ):
            rec_ok = await ps.reconcile_inflight_orders(cold_boot=True)
            assert rec_ok["reconciled"] == 1
            assert rec_ok["interrupted"] == 1
    finally:
        monkeypatch.setattr(ps_mod, "get_session", orig_ps_get_session)
    await _clear_active_db_state(bound_db)


@pytest.mark.asyncio
async def test_analysis_executor_preflight_submission_full_coverage(bound_db: Any) -> None:
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.execution.service.executors.analysis_preflight import PreflightContext
    import monika.application.execution.service.order_executor as oe_mod
    from monika.application.execution.service.order_executor import ExecutionResult, _EXECUTED_ANALYSIS_IDS
    from monika.core.container import get_container
    from monika.domain.risk.position_sizing import SizingResult
    from monika.domain.risk.risk_gate import RiskVerdict
    from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
    from monika.infrastructure.database.repositories.execution_order_store_repository import (
        SqlAlchemyExecutionOrderStoreRepository,
    )

    await _seed_market_context(bound_db, symbol="EURUSD", price=1.1000)
    await _seed_market_context(bound_db, symbol="USDJPY", price=150.00)

    svc = ExecutionService(
        settings={
            "paper_trading": {
                "enabled": True,
                "initial_balance": 10000.0,
                "min_paper_trades_before_live": 5,
                "min_paper_win_rate_before_live": 0.6,
            },
            "trading": {
                "paper_trading": {"enabled": True},
                "auto_execute": True,
                "auto_execute_min_confidence": 0.7,
                "risk": {"max_concurrent_positions": 5},
            },
            "execution": {
                "max_execute_age_minutes": 15,
                "max_price_staleness_seconds": 60,
                "pre_trade_assertions_enabled": True,
            },
            "data_quality": {"max_brief_age_execution_hours": 12.0},
            "adversarial_check": {"enabled": True},
        },
        mt5_client=MagicMock(
            ensure_connected=AsyncMock(return_value=True),
            get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": datetime.now(UTC)}),
            close_position=AsyncMock(return_value={"success": True}),
        ),
        dry_run=True,
    )

    # 1. analysis_executor.py: _restore_executed_ids_from_db, execute_by_analysis_id (real DB not found & found), _log_result
    restored_calls: list[bool] = []

    async def _fake_restore(sess: Any, cache_map: dict[Any, Any], is_paper: bool = True) -> int:
        restored_calls.append(is_paper)
        cache_map[(777, is_paper)] = time.time()
        return 1

    with patch(
        "monika.application.execution.service.reconciliation.ReconciliationHelper.restore_executed_ids_from_db",
        side_effect=_fake_restore,
    ):
        await svc._restore_executed_ids_from_db()
        assert len(restored_calls) == 1
        assert (777, True) in _EXECUTED_ANALYSIS_IDS
        _EXECUTED_ANALYSIS_IDS.clear()

    with pytest.raises(ValueError, match="not found"):
        await svc.execute_by_analysis_id(999)

    an_by_id = AssetAnalysis(id=1, symbol="EURUSD", decision="buy", confidence=0.85, generated_at=datetime.now(UTC))
    bound_db.add(an_by_id)
    await bound_db.commit()

    res_dummy = ExecutionResult(
        symbol="EURUSD",
        analysis_id=1,
        decision="buy",
        sizing=None,
        risk_approved=False,
        risk_checks_passed=[],
        risk_checks_failed=["f"],
        risk_rejection_reasons=["r"],
        executed=False,
        mt5_ticket=None,
        executed_price=None,
        executed_lots=None,
        mt5_error="err",
        position_id=None,
        timestamp=datetime.now(UTC),
        elapsed_ms=10,
    )
    with patch.object(svc, "execute_analysis", AsyncMock(return_value=res_dummy)):
        assert (await svc.execute_by_analysis_id(1)).symbol == "EURUSD"

    with patch("monika.infrastructure.brokers.audit_logger.TradeAuditLogger.log_result", AsyncMock()):
        await svc._log_result(bound_db, res_dummy, 1)
        res_failed = ExecutionResult(**{**res_dummy.__dict__, "risk_approved": True, "executed": False})
        await svc._log_result(bound_db, res_failed, 1)
        with patch("monika.core.telemetry.metrics_exporter.metrics.inc_counter", side_effect=RuntimeError("m err")):
            await svc._log_result(bound_db, res_failed, 1)

    # 2. analysis_preflight.py branches against real SQLite + real RiskGate
    sizing_ok = SizingResult(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.10,
        recommended_lots=0.10,
        rr_ratio=2.0,
        is_valid=True,
    )
    verdict_ok = RiskVerdict(approved=True, symbol="EURUSD", proposed_lots=0.1, checks_passed=["ok"], checks_failed=[])

    def _make_analysis(**overrides: object) -> types.SimpleNamespace:
        defaults: dict[str, object] = {
            "id": 1001,
            "symbol": "EURUSD",
            "decision": "buy",
            "confidence": 0.85,
            "confluence_score": 16,
            "stop_loss": 1.0950,
            "take_profit": 1.1100,
            "take_profit_1": 1.1100,
            "entry_zone": {"price": 1.1000, "order_type": "market"},
            "generated_at": datetime.now(UTC),
            "rationale": "post-release bullish setup. Strong momentum.",
            "key_evidence": '["ev1"]',
            "confluence_factors_json": None,
            "decision_source": "llm",
            "source_strategy_id": None,
            "risk_multiplier": 0.1,
            "priced_in_score": 2.0,
            "specialist_biases_json": '{"tech": "bull"}',
            "debate_verdict": "buy",
            "debate_bull_thesis": "bull",
            "brief_id": None,
            "price_at_analysis": 1.1000,
            "brief_price_at_analysis": 1.1000,
            "atr_at_analysis": 0.0050,
            "invalidation": "Break below 1.0950",
            "invalidation_price": 1.0950,
        }
        defaults.update(overrides)
        return types.SimpleNamespace(**defaults)

    # 2a. ESTOP active
    with patch("monika.application.agent.estop.is_estop_active", return_value=True):
        r_estop, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis())
        assert r_estop is not None and "estop_active" in r_estop.risk_checks_failed

    # 2b. Live graduation gate: 0 paper trades -> < 5, then 5 closed (1 win) -> win_rate < 0.6, then DB error
    svc.dry_run = False
    svc.settings["paper_trading"] = {
        "enabled": False,
        "min_paper_trades_before_live": 5,
        "min_paper_win_rate_before_live": 0.6,
    }
    svc.settings["trading"] = {
        "paper_trading": {"enabled": False, "min_trades_for_live": 5, "min_win_rate_for_live": 0.6},
        "min_paper_trades_before_live": 5,
        "min_paper_win_rate_pct": 60.0,
        "auto_execute": True,
        "auto_execute_min_confidence": 0.7,
        "risk": {"max_concurrent_positions": 5},
    }
    r_grad1, _ = await svc._validate_analysis_preflight(
        bound_db, _make_analysis(generated_at=datetime.now(UTC) - timedelta(hours=2))
    )
    assert r_grad1 is not None and "insufficient_paper_trades" in r_grad1.risk_checks_failed

    for pt_i in range(5):
        bound_db.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.10,
                stop_loss=1.095,
                take_profit=1.11,
                status="closed",
                pnl_pct=1.0 if pt_i == 0 else -1.0,
            )
        )
    await bound_db.commit()
    r_grad2, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis())
    assert r_grad2 is not None and "insufficient_paper_win_rate" in r_grad2.risk_checks_failed

    naive_old = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=60)
    r_grad_err, _ = await svc._validate_analysis_preflight(
        _FaultySessionProxy(bound_db, fail_execute=True), _make_analysis(generated_at=naive_old)
    )
    assert r_grad_err is not None and "paper_trade_check_error" in r_grad_err.risk_checks_failed

    svc.dry_run = True
    svc.settings["paper_trading"]["enabled"] = True
    svc.settings["trading"]["paper_trading"]["enabled"] = True
    r_stale, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(generated_at=naive_old))
    assert r_stale is not None and "analysis_stale_post_lock" in r_stale.risk_checks_failed

    # 2c. Brief check: real naive brief.generated_at, post_brief_events block, magnitude staleness block
    brief_naive = FundamentalBrief(generated_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1))
    ev_high = EconomicCalendar(currency="USD", event_name="NFP", impact="HIGH", event_time=datetime.now(UTC))
    bound_db.add_all([brief_naive, ev_high])
    await bound_db.commit()

    r_brief_ev, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(brief_id=brief_naive.id))
    assert r_brief_ev is not None and r_brief_ev.executed is False

    ev_high.impact = "LOW"
    await bound_db.commit()
    with patch(
        "monika.application.protocol.brief_contamination_guard.BriefContaminationGuard.check_magnitude_based_staleness",
        AsyncMock(return_value=(True, "price moved 2%")),
    ):
        r_mag, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(brief_id=brief_naive.id))
        assert r_mag is not None and r_mag.executed is False

    # 2d. Duplicate in _EXECUTED_ANALYSIS_IDS & duplicate in real SQLite Position
    _EXECUTED_ANALYSIS_IDS[2002] = time.time()
    r_dup_mem, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(id=2002))
    assert r_dup_mem is not None and r_dup_mem.executed is False
    _EXECUTED_ANALYSIS_IDS.clear()

    pos_dup_db = Position(
        analysis_id=2003,
        mt5_ticket=9300,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        status="open",
        is_paper=True,
        source_strategy_id="ae_dup_2003",
    )
    bound_db.add(pos_dup_db)
    await bound_db.commit()
    r_dup_db, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(id=2003))
    assert r_dup_db is not None and r_dup_db.executed is False
    pos_dup_db.status = "closed"
    await bound_db.commit()
    _EXECUTED_ANALYSIS_IDS.clear()

    # 2e. Live MT5 disconnected abort
    svc.dry_run = False
    svc.settings["paper_trading"] = {"enabled": False, "min_paper_trades_before_live": 0}
    svc.settings["trading"]["paper_trading"] = {"enabled": False, "min_paper_trades_before_live": 0}
    svc.settings["trading"]["force_live_override"] = True
    svc.broker_adapter = MT5LiveAdapter(svc.mt5, settings=svc.settings, dry_run=False, service=svc)
    svc.mt5.ensure_connected = AsyncMock(return_value=False)
    r_disc, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(id=2004))
    assert r_disc is not None and r_disc.executed is False
    svc.mt5.ensure_connected = AsyncMock(return_value=True)
    svc.settings["trading"].pop("force_live_override", None)
    svc.dry_run = True
    svc.settings["paper_trading"] = {"enabled": True, "initial_balance": 10000.0}
    svc.settings["trading"]["paper_trading"] = {"enabled": True}

    # 2f. Post-release news exemption, invalid entry_zone JSON, USDJPY stale price abort
    svc.broker_adapter = None
    bound_db.add(
        EconomicCalendar(
            currency="USD", event_name="CPI", impact="HIGH", event_time=datetime.now(UTC) - timedelta(minutes=15)
        )
    )
    await bound_db.commit()
    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 150.0, "ask": 150.02, "fetched_at": time.time() - 999.0})
    r_p_stale, _ = await svc._validate_analysis_preflight(
        bound_db, _make_analysis(id=2005, symbol="USDJPY", entry_zone="{bad_json", catalyst="post-release")
    )
    assert r_p_stale is not None and r_p_stale.executed is False

    # USDJPY non-stale + live spread check: mt5 fallback invalid tick (bid<=0) & exception fail-closed
    svc.dry_run = False
    svc.settings["trading"]["force_live_override"] = True
    svc.mt5.get_current_price = AsyncMock(
        side_effect=[{"bid": 150.0, "ask": 150.02, "time": datetime.now(UTC)}, {"bid": 0.0, "ask": 0.0}]
    )
    r_sp_zero, _ = await svc._validate_analysis_preflight(
        bound_db, _make_analysis(id=2006, symbol="USDJPY", entry_zone={"price": "bad_float"})
    )
    assert r_sp_zero is not None and r_sp_zero.executed is False

    svc.mt5.get_current_price = AsyncMock(
        side_effect=[{"bid": 150.0, "ask": 150.02, "time": datetime.now(UTC)}, RuntimeError("spread crash")]
    )
    r_sp_err, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(id=2007, symbol="USDJPY"))
    assert r_sp_err is not None and r_sp_err.executed is False

    # 2g. Market price drift rejection, live equity<=0 abort
    svc.dry_run = True
    svc.settings["trading"].pop("force_live_override", None)
    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.1998, "ask": 1.2000, "time": datetime.now(UTC)})
    r_drift, _ = await svc._validate_analysis_preflight(
        bound_db, _make_analysis(id=2008, entry_zone={"price": 1.1000, "order_type": "market"})
    )
    assert r_drift is not None and r_drift.executed is False

    svc.dry_run = False
    svc.settings["trading"]["force_live_override"] = True
    svc.broker_adapter = MagicMock(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1001, "time": datetime.now(UTC)}),
        get_account_info=AsyncMock(return_value={"equity": 0.0}),
    )
    r_eq_live, _ = await svc._validate_analysis_preflight(bound_db, _make_analysis(id=2009), account_equity=None)
    assert r_eq_live is not None and r_eq_live.executed is False

    # Real RiskGate rejection (paused) & approval (resumed) with real VIXData in SQLite
    svc.dry_run = True
    svc.settings["trading"].pop("force_live_override", None)
    svc.broker_adapter = None
    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": datetime.now(UTC)})
    svc.mt5.get_account_info = AsyncMock(return_value={"equity": 10000.0})
    await _clear_active_db_state(bound_db)
    bound_db.add(VIXData(date=datetime.now(UTC), close=18.5))
    await bound_db.commit()

    await svc.gate.pause_trading(bound_db, "test_rg_reject")
    r_rg_no, _ = await svc._validate_analysis_preflight(
        bound_db, _make_analysis(id=2010, risk_multiplier=0.1), account_equity=None
    )
    assert r_rg_no is not None and r_rg_no.risk_approved is False
    await svc.gate.resume_trading(bound_db)

    # Clear CPI event so real RiskGate approves on EURUSD
    for ec_row in (await bound_db.scalars(select(EconomicCalendar))).all():
        ec_row.impact = "LOW"
    await bound_db.commit()

    class _FlakyFloat:
        def __init__(self) -> None:
            self.calls = 0

        def __float__(self) -> float:
            self.calls += 1
            if self.calls == 1:
                raise ValueError("bad float")
            return 1.0

    r_conf_no, _ = await svc._validate_analysis_preflight(
        bound_db,
        _make_analysis(id=2011, confidence=0.4, decision_source="edge_registry", risk_multiplier=_FlakyFloat()),
        account_equity=10000.0,
    )
    assert r_conf_no is not None and r_conf_no.executed is False

    with patch(
        "monika.application.execution.service.executors.analysis_preflight.evaluate_analysis_scorecard",
        return_value=(False, "low expectancy"),
    ):
        r_sc_no, _ = await svc._validate_analysis_preflight(
            bound_db, _make_analysis(id=2012, confidence=0.9, decision_source="concordant"), account_equity=10000.0
        )
        assert r_sc_no is not None and r_sc_no.executed is False

    with patch(
        "monika.application.execution.service.executors.analysis_preflight.evaluate_analysis_scorecard",
        return_value=(True, "ok"),
    ):
        r_cf_low, _ = await svc._validate_analysis_preflight(
            bound_db, _make_analysis(id=2013, confluence_score=1), account_equity=10000.0
        )
        assert r_cf_low is not None and r_cf_low.executed is False

        with patch(
            "monika.application.analysis.validators.confluence_verifier.verify_confluence",
            AsyncMock(return_value={"verified": False, "blocking_issues": ["fake_fvg"]}),
        ):
            r_vc_no, _ = await svc._validate_analysis_preflight(
                bound_db, _make_analysis(id=2014, confluence_score=8), account_equity=10000.0
            )
            assert r_vc_no is not None and r_vc_no.executed is False

        bound_db.add(SystemConfig(key="adversarial_outcome_2015", value="{bad"))
        await bound_db.commit()
        with (
            patch(
                "monika.application.analysis.validators.confluence_verifier.verify_confluence",
                AsyncMock(return_value={"verified": True, "blocking_issues": []}),
            ),
            patch(
                "monika.application.analysis.validators.adversarial_check.run_adversarial_check",
                AsyncMock(
                    side_effect=[
                        {"hard_block": True, "hard_block_reason": "news trap"},
                        {
                            "hard_block": False,
                            "recommend_block": True,
                            "overall_quality": "low",
                            "block_reason": "weak",
                            "strongest_counter_argument": "divergence",
                        },
                    ]
                ),
            ),
            patch.object(
                oe_mod,
                "AgentNotifier",
                return_value=MagicMock(send_warning=AsyncMock(side_effect=RuntimeError("warn err"))),
            ),
        ):
            r_adv_hard, _ = await svc._validate_analysis_preflight(
                bound_db, _make_analysis(id=2015), account_equity=10000.0
            )
            assert r_adv_hard is not None and r_adv_hard.executed is False

            r_adv_rec, _ = await svc._validate_analysis_preflight(
                bound_db, _make_analysis(id=2016), account_equity=10000.0
            )
            assert r_adv_rec is not None and r_adv_rec.executed is False

    # 3. analysis_submission.py (_submit_and_record_order) against real SQLite
    await _clear_active_db_state(bound_db)
    ctx = PreflightContext(
        start=datetime.now(UTC),
        symbol="EURUSD",
        decision="buy",
        sizing=sizing_ok,
        verdict=verdict_ok,
        is_edge_signal=True,
        current_price=1.1000,
        order_type="market",
        entry_price=1.1000,
        sl_price=1.0950,
        tp_price=1.1100,
        account_equity=10000.0,
        is_post_release=False,
    )

    @asynccontextmanager
    async def _lock_false(*_a: object, **_k: object) -> AsyncIterator[bool]:
        yield False

    with patch.object(oe_mod, "transactional_advisory_lock", side_effect=_lock_false):
        r_nl = await svc._submit_and_record_order(bound_db, _make_analysis(id=3001), ctx)
        assert r_nl.executed is False

    _EXECUTED_ANALYSIS_IDS[3002] = time.time()
    r_dup_pl = await svc._submit_and_record_order(bound_db, _make_analysis(id=3002), ctx)
    assert r_dup_pl.executed is False
    _EXECUTED_ANALYSIS_IDS.clear()

    # 3c. Real open EURUSD position blocks symbol recheck
    pos_sym = Position(
        mt5_ticket=9301,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        status="open",
        is_paper=True,
        source_strategy_id="ae_sym_open",
    )
    bound_db.add(pos_sym)
    await bound_db.commit()
    r_sym_open = await svc._submit_and_record_order(bound_db, _make_analysis(id=3003), ctx)
    assert r_sym_open.executed is False
    pos_sym.status = "closed"
    await bound_db.commit()

    # 3d. Real 5 open positions on other pairs hit max_concurrent in first pre-MT5 recheck
    for idx_m, m_sym in enumerate(["GBPUSD", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD"]):
        bound_db.add(
            Position(
                mt5_ticket=9310 + idx_m,
                symbol=m_sym,
                direction="buy",
                volume=0.1,
                entry_price=1.10,
                status="open",
                is_paper=True,
                source_strategy_id=f"ae_max_{idx_m}",
            )
        )
        bound_db.add(
            PaperTradeRecord(
                symbol=m_sym, direction="buy", entry_price=1.10, stop_loss=1.09, take_profit=1.12, status="open"
            )
        )
    await bound_db.commit()
    r_max_c1 = await svc._submit_and_record_order(bound_db, _make_analysis(id=3004), ctx)
    assert r_max_c1.executed is False
    await _clear_active_db_state(bound_db)

    # 3e. DB execute error in first pre-MT5 recheck
    r_cnt_err1 = await svc._submit_and_record_order(
        _FaultySessionProxy(bound_db, fail_execute_on_call=2, execute_error=RuntimeError("cnt err")),
        _make_analysis(id=3005),
        ctx,
    )
    assert r_cnt_err1.executed is False

    # 3f. Evidence verifier branches
    svc.settings.setdefault("trading", {}).setdefault("risk", {})["confluence_verifier_enabled"] = True
    svc.evidence_verifier = MagicMock(pre_trade_assertions=AsyncMock(return_value=(False, ["missing_ob"])))
    for idx_ev, an_ev in enumerate(
        (
            _make_analysis(id=3006, key_evidence=["ev1"], source_strategy_id="ev_6"),
            _make_analysis(id=3007, key_evidence="plain text evidence\nline2", source_strategy_id="ev_7"),
            _make_analysis(id=3008, key_evidence=None, confluence_factors_json=["cf1"], source_strategy_id="ev_8"),
            _make_analysis(
                id=3009, key_evidence=None, confluence_factors_json='["cf_json"]', source_strategy_id="ev_9"
            ),
            _make_analysis(
                id=3010, key_evidence=None, confluence_factors_json="cf_plain\ncf2", source_strategy_id="ev_10"
            ),
            _make_analysis(
                id=3011,
                key_evidence=None,
                confluence_factors_json=None,
                rationale="First long sentence here. Second long sentence.",
                source_strategy_id="ev_11",
            ),
        )
    ):
        with patch(
            "monika.application.execution.service.executors.analysis_submission.extract_quant_scorecard",
            return_value={"edge": 1},
        ):
            r_ev_fail = await svc._submit_and_record_order(bound_db, an_ev, ctx)
            assert r_ev_fail.executed is False

    # Evidence verifier exception (non-fatal) + RateThrottler rejection
    svc.evidence_verifier = MagicMock(pre_trade_assertions=AsyncMock(side_effect=RuntimeError("ev crash")))
    svc.rate_throttler = MagicMock(
        wait_and_acquire=AsyncMock(return_value=MagicMock(allowed=False, reason="rate limit", retry_after=1.0))
    )
    r_thr = await svc._submit_and_record_order(bound_db, _make_analysis(id=3012, source_strategy_id="ev_12"), ctx)
    assert r_thr.executed is False

    # Second pre-MT5 recheck under mutex: race injection store
    class _PostLockRaceStore(SqlAlchemyExecutionOrderStoreRepository):
        def __init__(self, fail_err: bool = False) -> None:
            self._fail_err = fail_err

        async def count_active_exposure(self, *, exclude_order_id: Any = None, **kwargs: Any) -> tuple[int, int]:
            if exclude_order_id is None:
                return (0, 0)
            if self._fail_err:
                raise RuntimeError("cnt2 err")
            return (5, 0)

    svc.rate_throttler = None
    get_container().register_instance("execution_order_store", _PostLockRaceStore(fail_err=False))
    r_max_c2 = await svc._submit_and_record_order(bound_db, _make_analysis(id=3013, source_strategy_id="ev_13"), ctx)
    assert r_max_c2.executed is False

    get_container().register_instance("execution_order_store", _PostLockRaceStore(fail_err=True))
    r_cnt_err2 = await svc._submit_and_record_order(bound_db, _make_analysis(id=3014, source_strategy_id="ev_14"), ctx)
    assert r_cnt_err2.executed is False
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())

    # Broker submission: EffectGate fail-closed when None, then admitted partial fill
    from monika.application.execution.effect_gate import EffectGate

    await _clear_active_db_state(bound_db)
    svc.effect_gate = None
    svc.evidence_verifier = MagicMock(
        pre_trade_assertions=AsyncMock(return_value=(True, [])),
        post_execution_reconciliation=AsyncMock(return_value={"verified": False, "issues": ["drift"]}),
    )
    svc.broker_adapter = MagicMock(
        spec=MT5LiveAdapter,
        submit_order=AsyncMock(
            return_value={"success": True, "ticket": 7001, "price": 1.1002, "volume": 0.005, "slippage": None}
        ),
        close_position=AsyncMock(return_value={"success": True}),
    )
    ctx_tiny = PreflightContext(
        **{**ctx.__dict__, "sizing": SizingResult(**{**sizing_ok.__dict__, "recommended_lots": 0.01})}
    )
    with (
        patch(
            "monika.application.analytics.paper_tracker.PaperTracker.open_paper_trade",
            AsyncMock(side_effect=RuntimeError("pt err")),
        ),
        patch(
            "monika.application.graph.nodes.risk.proposal_notifier.send_execution_notification",
            AsyncMock(side_effect=RuntimeError("card err")),
        ),
        patch.object(
            oe_mod,
            "AgentNotifier",
            return_value=MagicMock(
                send_warning=AsyncMock(side_effect=RuntimeError("w err")),
                send_info=AsyncMock(side_effect=RuntimeError("i err")),
            ),
        ),
    ):
        r_no_gate = await svc._submit_and_record_order(
            bound_db, _make_analysis(id=30141, source_strategy_id="ev_141"), ctx_tiny
        )
        assert r_no_gate.executed is False
        assert "effect_gate_aborted" in r_no_gate.risk_checks_failed
        _EXECUTED_ANALYSIS_IDS.clear()

        svc.effect_gate = EffectGate()
        r_exec_ok = await svc._submit_and_record_order(
            bound_db, _make_analysis(id=3015, source_strategy_id="ev_15"), ctx_tiny
        )
        assert r_exec_ok.executed is True
        _EXECUTED_ANALYSIS_IDS.clear()

    await _clear_active_db_state(bound_db)

    # Orphan rollback when save_executed_position returns None in live mode, and close_position raises
    svc.dry_run = False
    svc.settings["paper_trading"]["enabled"] = False
    svc.settings["trading"]["paper_trading"]["enabled"] = False
    svc.broker_adapter = MagicMock(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 7002, "price": None, "volume": 0.1}),
        close_position=AsyncMock(side_effect=RuntimeError("close orphan err")),
    )
    _install_exec_store(
        open_positions_count=0,
        skip_order_events=False,
        override_save_pos=True,
        save_pos_result=None,
        log_result_noop=False,
    )
    with patch.object(oe_mod, "AgentNotifier", return_value=MagicMock(send_critical=AsyncMock())):
        with pytest.raises(RuntimeError, match="Failed to persist position"):
            await svc._submit_and_record_order(bound_db, _make_analysis(id=3016, source_strategy_id="ev_16"), ctx)

    # Broker failure path
    svc.dry_run = True
    svc.settings["paper_trading"]["enabled"] = True
    svc.settings["trading"]["paper_trading"]["enabled"] = True
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
    svc.broker_adapter = MagicMock(
        submit_order=AsyncMock(return_value={"success": False, "error": "rejected by broker"})
    )
    with patch.object(
        oe_mod,
        "AgentNotifier",
        return_value=MagicMock(send_warning=AsyncMock(side_effect=RuntimeError("fail notif err"))),
    ):
        r_bfail = await svc._submit_and_record_order(bound_db, _make_analysis(id=3017, source_strategy_id="ev_17"), ctx)
        assert r_bfail.executed is False
    await _clear_active_db_state(bound_db)


@pytest.mark.asyncio
async def test_paired_preplanned_proposal_tranche_executors_full_coverage(bound_db: Any, weekday_clock: None) -> None:
    from monika.application.execution.effect_gate import AbortRequested, EffectGate
    from monika.application.execution.execution_service import ExecutionService
    import monika.application.execution.service.order_executor as oe_mod
    from monika.application.execution.service.order_executor import ExecutionResult, _EXECUTED_ANALYSIS_IDS
    from monika.core.container import get_container
    from monika.domain.risk.position_sizing import SizingResult
    from monika.domain.risk.risk_gate import RiskVerdict
    from monika.domain.risk.trade_proposal import TradeProposal
    from monika.infrastructure.database.repositories.execution_order_store_repository import (
        SqlAlchemyExecutionOrderStoreRepository,
    )

    await _seed_market_context(bound_db, symbol="EURUSD", price=1.1000)
    await _seed_market_context(bound_db, symbol="GBPUSD", price=1.2500)

    svc = ExecutionService(
        settings={
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "trading": {"paper_trading": {"enabled": True}, "risk": {"max_concurrent_positions": 5}},
            "execution": {"max_price_staleness_seconds": 60},
        },
        mt5_client=types.SimpleNamespace(
            is_connected=AsyncMock(return_value=True),
            ensure_connected=AsyncMock(return_value=True),
            get_symbol_info=AsyncMock(return_value={"contract_size": 100000.0}),
            get_open_positions=AsyncMock(return_value=[]),
            get_account_info=AsyncMock(return_value={"equity": 10000.0}),
            place_order=AsyncMock(return_value={"success": True, "ticket": 8001, "price": 1.1000}),
            close_position=AsyncMock(return_value={"success": True}),
            get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
            get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
        ),
        dry_run=True,
    )

    sizing_ok = SizingResult(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.10,
        recommended_lots=0.10,
        rr_ratio=2.0,
        is_valid=True,
    )
    sizing_bad = SizingResult(**{**sizing_ok.__dict__, "is_valid": False, "rejection_reasons": ["bad"]})
    verdict_ok = RiskVerdict(approved=True, symbol="EURUSD", proposed_lots=0.1, checks_passed=["ok"], checks_failed=[])

    @asynccontextmanager
    async def _lock_false(*_a: object, **_k: object) -> AsyncIterator[bool]:
        yield False

    # 1. paired_executor.py (execute_paired_analyses) against real SQLite & real RiskGate
    p_an = types.SimpleNamespace(
        id=1,
        symbol="EURUSD",
        decision="buy",
        entry_zone={"price": 1.1000},
        stop_loss=1.0950,
        take_profit=1.1100,
        take_profit_1=1.1100,
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close below 1.0950",
        decision_source="llm",
        source_strategy_id=None,
        rationale="Primary paired trade rationale. Momentum confirmed.",
    )
    h_an = types.SimpleNamespace(
        id=2,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.2500},
        stop_loss=1.2550,
        take_profit=1.2400,
        take_profit_1=1.2400,
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close above 1.2550",
        decision_source="llm",
        source_strategy_id=None,
        rationale="Hedge paired trade rationale. Resistance rejection.",
    )

    # 1a. Live equity<=0 abort & dry_run equity fallback + lock not acquired
    svc.dry_run = False
    svc.broker_adapter = None
    svc.rate_throttler = None
    svc.mt5.get_account_info = AsyncMock(return_value={"equity": 0.0})
    assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", account_equity=None))[
        "success"
    ] is False

    svc.dry_run = True
    with patch.object(oe_mod, "transactional_advisory_lock", side_effect=_lock_false):
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", account_equity=None))[
            "success"
        ] is False

    # 1b. Invalid primary entry_zone, primary sizing invalid, missing symbol info, invalid hedge entry_zone, hedge_notional<=0, hedge sizing invalid, primary/hedge real RiskGate rejections, real open_count+2 > max_pos
    p_bad_ez = types.SimpleNamespace(
        id=1, symbol="EURUSD", decision="buy", entry_zone={"price": 0}, stop_loss=1.0950, take_profit_1=1.1100
    )
    assert (await svc.execute_paired_analyses(bound_db, p_bad_ez, h_an, "pg_123456", 10000.0))["success"] is False

    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)):
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False

    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)):
        svc.mt5.get_symbol_info = AsyncMock(return_value=None)
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False

        svc.mt5.get_symbol_info = AsyncMock(return_value={"contract_size": 100000.0})
        h_bad_ez = types.SimpleNamespace(
            id=2, symbol="GBPUSD", decision="sell", entry_zone={"price": 0}, stop_loss=1.2550, take_profit_1=1.2400
        )
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_bad_ez, "pg_123456", 10000.0))["success"] is False

        svc.mt5.get_symbol_info = AsyncMock(side_effect=[{"contract_size": 100000.0}, {"contract_size": -1.0}])
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False

        svc.mt5.get_symbol_info = AsyncMock(return_value={"contract_size": 100000.0})
        with patch.object(svc.sizer, "calculate_with_session", AsyncMock(side_effect=[sizing_ok, sizing_bad])):
            assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False

        await svc.gate.pause_trading(bound_db, "pair_prim_reject")
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False
        await svc.gate.resume_trading(bound_db)

        pos_hedge_dup = Position(
            mt5_ticket=9811,
            symbol="GBPUSD",
            direction="sell",
            volume=0.1,
            entry_price=1.25,
            status="open",
            is_paper=True,
            source_strategy_id=None,
        )
        bound_db.add(pos_hedge_dup)
        await bound_db.commit()
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False
        pos_hedge_dup.status = "closed"
        await bound_db.commit()

        for idx_p, sym_p in enumerate(["USDCHF", "USDCAD", "AUDUSD", "NZDUSD"]):
            bound_db.add(
                Position(
                    mt5_ticket=9820 + idx_p,
                    symbol=sym_p,
                    direction="buy",
                    volume=0.1,
                    entry_price=1.0,
                    status="open",
                    is_paper=True,
                    source_strategy_id=f"pair_4_{idx_p}",
                )
            )
        await bound_db.commit()
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False
        await _clear_active_db_state(bound_db)

        # 1c. Primary leg AbortRequested -> primary leg failed
        svc.rate_throttler = types.SimpleNamespace(wait_and_acquire=AsyncMock())
        svc.effect_gate = types.SimpleNamespace(admit=AsyncMock(side_effect=AbortRequested("abort leg1")))
        svc.broker_adapter = types.SimpleNamespace(
            get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()})
        )
        assert (await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0))["success"] is False
        await _clear_active_db_state(bound_db)

        # 1d. Primary leg succeeds (dry_run=False without adapter), Hedge leg fails -> rollback fails -> real Position updated to orphan_pending_close
        svc.broker_adapter = None
        svc.effect_gate = None
        svc.rate_throttler = None
        svc.dry_run = False
        svc.settings["paper_trading"]["enabled"] = False
        svc.settings["trading"]["paper_trading"]["enabled"] = False
        svc.settings["trading"]["force_live_override"] = True
        svc.mt5.place_order = AsyncMock(
            side_effect=[
                {"success": True, "ticket": 8101, "price": 1.1000},
                {"success": False, "error": "leg2 rejected"},
            ]
        )
        svc.mt5.close_position = AsyncMock(return_value={"success": False, "error": "close leg1 failed"})
        p_an_1d = types.SimpleNamespace(
            id=101,
            symbol="EURUSD",
            decision="buy",
            entry_zone={"price": 1.1000},
            stop_loss=1.0950,
            take_profit=1.1100,
            take_profit_1=1.1100,
            confidence=0.85,
            confluence_score=16,
            priced_in_score=2,
            invalidation_condition="Close below 1.0950",
            decision_source="llm",
            source_strategy_id=None,
            rationale="Primary orphan rationale.",
        )
        h_an_1d = types.SimpleNamespace(
            id=102,
            symbol="GBPUSD",
            decision="sell",
            entry_zone={"price": 1.2500},
            stop_loss=1.2550,
            take_profit=1.2400,
            take_profit_1=1.2400,
            confidence=0.85,
            confluence_score=16,
            priced_in_score=2,
            invalidation_condition="Close above 1.2550",
            decision_source="llm",
            source_strategy_id=None,
            rationale="Hedge orphan rationale.",
        )
        from dataclasses import replace as _dc_replace

        _sz_hedge_1d = _dc_replace(
            sizing_ok, symbol="GBPUSD", direction="SELL", entry_price=1.2500, stop_loss=1.2550, take_profit=1.2400
        )
        with (
            patch.object(
                oe_mod,
                "AgentNotifier",
                return_value=MagicMock(send_critical=AsyncMock(side_effect=RuntimeError("n err"))),
            ),
            patch.object(svc.sizer, "calculate_with_session", AsyncMock(side_effect=[sizing_ok, _sz_hedge_1d])),
        ):
            from sqlalchemy import delete as _sa_delete
            from monika.application.execution.effect_gate import EffectGate
            from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
            from monika.infrastructure.database.domain_models.system import IdempotencyInFlight as _IdemModel

            IdempotencyGuard.get_instance()._records.clear()
            await bound_db.execute(_sa_delete(_IdemModel))
            await bound_db.commit()
            svc.effect_gate = EffectGate()
            res_pair_orph = await svc.execute_paired_analyses(bound_db, p_an_1d, h_an_1d, "pg_orph_1", 10000.0)
            assert res_pair_orph["success"] is False
            assert p_an_1d.execution_status == "orphan_emergency"
            orph_rows = (await bound_db.scalars(select(Position).where(Position.mt5_ticket == 8101))).all()
            assert len(orph_rows) == 1 and orph_rows[0].status == "orphan_pending_close"
        await _clear_active_db_state(bound_db)

        # 1e. Both legs succeed + PaperTracker error, then DB save error in live mode closing both legs
        svc.dry_run = True
        svc.settings["paper_trading"]["enabled"] = True
        svc.settings["trading"]["paper_trading"]["enabled"] = True
        svc.settings["trading"].pop("force_live_override", None)
        p_an_1e = types.SimpleNamespace(**{**p_an.__dict__, "id": 103})
        h_an_1e = types.SimpleNamespace(**{**h_an.__dict__, "id": 104})
        with (
            patch(
                "monika.application.analytics.paper_tracker.PaperTracker.open_paper_trade",
                AsyncMock(side_effect=RuntimeError("pt err")),
            ),
            patch.object(svc.sizer, "calculate_with_session", AsyncMock(side_effect=[sizing_ok, _sz_hedge_1d])),
        ):
            res_pair_ok = await svc.execute_paired_analyses(bound_db, p_an_1e, h_an_1e, "pg_ok_1e", 10000.0)
            assert res_pair_ok["success"] is True
        await _clear_active_db_state(bound_db)

        svc.dry_run = False
        svc.settings["paper_trading"]["enabled"] = False
        svc.settings["trading"]["paper_trading"]["enabled"] = False
        svc.settings["trading"]["force_live_override"] = True
        svc.mt5.place_order = AsyncMock(
            side_effect=[
                {"success": True, "ticket": 8201, "price": 1.1000},
                {"success": True, "ticket": 8202, "price": 1.2500},
            ]
        )
        svc.mt5.close_position = AsyncMock(side_effect=RuntimeError("close both failed"))
        _install_exec_store(
            open_positions_count=0, skip_order_events=False, save_pos_result=RuntimeError("db pair crash")
        )
        p_an_db = types.SimpleNamespace(**{**p_an.__dict__, "id": 105})
        h_an_db = types.SimpleNamespace(**{**h_an.__dict__, "id": 106})
        with (
            patch.object(oe_mod, "AgentNotifier", return_value=MagicMock(send_critical=AsyncMock())),
            patch.object(svc.sizer, "calculate_with_session", AsyncMock(side_effect=[sizing_ok, _sz_hedge_1d])),
        ):
            with pytest.raises(RuntimeError, match="db pair crash"):
                await svc.execute_paired_analyses(bound_db, p_an_db, h_an_db, "pg_db_1e", 10000.0)
        get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
        svc.settings["trading"].pop("force_live_override", None)
        svc.settings["paper_trading"]["enabled"] = True
        svc.settings["trading"]["paper_trading"]["enabled"] = True
        await _clear_active_db_state(bound_db)

    # 2. preplanned_executor.py (execute_preplanned_order)
    svc.dry_run = True
    svc.broker_adapter = None
    assert (await svc.execute_preplanned_order(bound_db, "EURUSD", {"decision": "wait"})).executed is False

    svc.mt5.get_current_price = AsyncMock(
        return_value={"bid": 1.1000, "ask": 1.1002, "fetched_at": time.time() - 999.0}
    )
    assert (
        await svc.execute_preplanned_order(
            bound_db, "EURUSD", {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.1100}
        )
    ).executed is False

    svc.dry_run = False
    svc.broker_adapter = None
    svc.mt5.get_current_price = AsyncMock(
        side_effect=[{"bid": 1.1000, "ask": 1.1002, "time": clock.now()}, {"bid": 1.1000, "ask": 1.1500}]
    )
    assert (
        await svc.execute_preplanned_order(
            bound_db, "EURUSD", {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.1100}
        )
    ).executed is False

    svc.mt5.get_current_price = AsyncMock(
        side_effect=[{"bid": 1.1000, "ask": 1.1002, "time": clock.now()}, RuntimeError("sp err")]
    )
    svc.mt5.get_account_info = AsyncMock(return_value={"equity": 0.0})
    assert (
        await svc.execute_preplanned_order(
            bound_db,
            "EURUSD",
            {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.1100},
            account_equity=None,
        )
    ).executed is False

    svc.dry_run = True
    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()})
    svc.mt5.get_account_info = AsyncMock(return_value={"equity": 0.0})
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)):
        assert (
            await svc.execute_preplanned_order(
                bound_db,
                "EURUSD",
                {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.1100},
                account_equity=None,
            )
        ).executed is False

    # 2d. specified_lots clamping with invalid max_lot/min_lot on spec + DB session.get error + real RiskGate pause reject
    bad_spec = MagicMock(max_lot="bad", min_lot="bad")
    sizing_bad_spec = types.SimpleNamespace(**{**sizing_ok.__dict__, "_instrument_spec": bad_spec})
    await svc.gate.pause_trading(bound_db, "pp_gate_rej")
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad_spec)):
        assert (
            await svc.execute_preplanned_order(
                _FaultySessionProxy(bound_db, fail_get=True),
                "EURUSD",
                {
                    "decision": "buy",
                    "entry_price": 1.1000,
                    "stop_loss": 1.0950,
                    "take_profit": 1.1100,
                    "lot_size": 0.2,
                    "analysis_id": 10,
                },
                account_equity=10000.0,
            )
        ).risk_approved is False
    await svc.gate.resume_trading(bound_db)

    _pp_plan_ok = {
        "decision": "buy",
        "entry_price": 1.1000,
        "stop_loss": 1.0950,
        "take_profit": 1.1100,
        "confluence_score": 16,
        "priced_in_score": 2,
        "invalidation_condition": "Close below 1.0950",
        "rationale": "Preplanned.",
    }
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)):
        with patch.object(oe_mod, "transactional_advisory_lock", side_effect=_lock_false):
            assert (
                await svc.execute_preplanned_order(
                    bound_db,
                    "EURUSD",
                    _pp_plan_ok,
                    account_equity=10000.0,
                )
            ).executed is False

        _install_exec_store(open_positions_count=RuntimeError("pos err"), skip_order_events=False)
        assert (
            await svc.execute_preplanned_order(
                bound_db,
                "EURUSD",
                _pp_plan_ok,
                account_equity=10000.0,
            )
        ).executed is False
        get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())

        for idx_pp, sym_pp in enumerate(["GBPUSD", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD"]):
            bound_db.add(
                Position(
                    mt5_ticket=9830 + idx_pp,
                    symbol=sym_pp,
                    direction="buy",
                    volume=0.1,
                    entry_price=1.0,
                    status="open",
                    is_paper=True,
                    source_strategy_id=f"pp_5_{idx_pp}",
                )
            )
        await bound_db.commit()
        assert (
            await svc.execute_preplanned_order(
                bound_db,
                "EURUSD",
                _pp_plan_ok,
                account_equity=10000.0,
            )
        ).executed is False
        await _clear_active_db_state(bound_db)

        svc.rate_throttler = MagicMock(
            wait_and_acquire=AsyncMock(return_value=MagicMock(allowed=False, reason="throttled"))
        )
        assert (
            await svc.execute_preplanned_order(
                bound_db,
                "EURUSD",
                _pp_plan_ok,
                account_equity=10000.0,
            )
        ).executed is False

        svc.rate_throttler = None
        svc.broker_adapter = types.SimpleNamespace(
            get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()})
        )
        svc.effect_gate = types.SimpleNamespace(admit=AsyncMock(side_effect=AbortRequested("abort preplanned")))
        assert (
            await svc.execute_preplanned_order(
                bound_db,
                "EURUSD",
                _pp_plan_ok,
                account_equity=10000.0,
            )
        ).executed is False

        svc.effect_gate = EffectGate()
        svc.broker_adapter = types.SimpleNamespace(
            get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
            submit_order=AsyncMock(return_value={"success": False, "error": "requote", "retcode": 10004}),
        )
        bound_db.add(
            AssetAnalysis(
                id=55,
                symbol="EURUSD",
                decision="buy",
                confidence=0.85,
                confluence_score=16,
                priced_in_score=2,
                invalidation="Close below 1.0950",
                invalidation_price=1.0950,
                invalidation_direction="below",
                stop_loss=1.0950,
                take_profit=1.1100,
                rationale="Preplanned ok.",
                generated_at=clock.now(),
            )
        )
        await bound_db.commit()
        with patch(
            "monika.application.execution.service.self_healing_executor.MT5SelfHealingExecutor.heal_and_reexecute",
            AsyncMock(
                return_value={"success": True, "ticket": 8501, "price": 1.1002, "volume": 0.05, "slippage": None}
            ),
        ):
            res_pp_ok = await svc.execute_preplanned_order(
                bound_db,
                "EURUSD",
                {
                    "decision": "buy",
                    "entry_price": 1.1000,
                    "stop_loss": 1.0950,
                    "take_profit": 1.1100,
                    "analysis_id": 55,
                    "confluence_score": 16,
                    "priced_in_score": 2,
                    "invalidation_condition": "Close below 1.0950",
                    "rationale": "Preplanned ok.",
                },
                account_equity=10000.0,
            )
            assert res_pp_ok.executed is True
            _EXECUTED_ANALYSIS_IDS.clear()
        await _clear_active_db_state(bound_db)

    # 3. proposal_executor.py (execute_proposal) against real RiskGate + IdempotencyGuard + SQLite
    _prop_an = types.SimpleNamespace(
        id=10,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close below 1.0950",
        decision_source="llm",
        source_strategy_id=None,
        rationale="Proposal rationale.",
    )
    prop = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        lot_size=0.1,
        confluence_score=16.0,
        account_equity=10000.0,
        metadata={"analysis_id": 10, "priced_in_score": 2},
        analysis=_prop_an,
    )
    with patch("monika.application.agent.estop.is_estop_active", return_value=True):
        assert (await svc.execute_proposal(bound_db, prop)).executed is False

    with patch(
        "monika.domain.risk.trade_proposal.FortressAdmissionValidator.validate_proposal",
        return_value=(False, ["invalid"]),
    ):
        assert (await svc.execute_proposal(bound_db, prop)).executed is False

    class _FakeGuard:
        def __init__(self) -> None:
            self.failed_keys: list[str] = []

        def generate_key(self, **_kwargs: object) -> str:
            return "k_1"

        async def acquire_lock(self, **_kwargs: object) -> tuple[bool, None]:
            return True, None

        async def release_lock(self, key: str) -> None:
            return None

        async def mark_completed(self, key: str, ticket: int | None = None, **_kwargs: object) -> None:
            return None

        async def mark_failed(self, key: str, reason: str = "", **_kwargs: object) -> None:
            self.failed_keys.append(key)

    fake_guard = _FakeGuard()
    svc.idempotency_guard = fake_guard

    fake_engine_veto = MagicMock(emit_waterfall=AsyncMock(return_value=(False, "vetoed")))
    with patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=fake_engine_veto):
        assert (await svc.execute_proposal(bound_db, prop)).executed is False

    res_unapproved = ExecutionResult(
        symbol="EURUSD",
        analysis_id=10,
        decision="buy",
        sizing=None,
        risk_approved=False,
        risk_checks_passed=[],
        risk_checks_failed=["f"],
        risk_rejection_reasons=["r"],
        executed=False,
        mt5_ticket=None,
        executed_price=None,
        executed_lots=None,
        mt5_error="err",
        position_id=None,
        timestamp=clock.now(),
        elapsed_ms=5,
    )
    res_exec_fail = ExecutionResult(**{**res_unapproved.__dict__, "risk_approved": True, "executed": False})
    fake_engine_ok = MagicMock(emit_waterfall=AsyncMock(return_value=(True, {})), emit_hook=AsyncMock())
    with (
        patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=fake_engine_ok),
        patch.object(svc, "execute_preplanned_order", AsyncMock(side_effect=[res_unapproved, res_exec_fail])),
    ):
        await svc.execute_proposal(bound_db, prop)
        await svc.execute_proposal(bound_db, prop)
        assert fake_guard.failed_keys == ["k_1"]

    # 4. tranche_executor.py (execute_tranche_order) against real RiskGate + SQLite
    sizing_ok.recommended_lots = 0.20
    t_an = types.SimpleNamespace(
        id=90,
        symbol="EURUSD",
        decision="sell",
        current_price=1.1000,
        entry_price=1.1000,
        entry_zone={"price": 1.1000},
        stop_loss=1.1050,
        take_profit=1.0900,
        take_profit_1=1.0900,
        take_profit_2=None,
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close above 1.1050",
        decision_source="llm",
        source_strategy_id=None,
        rationale="Tranche rationale.",
    )
    with patch(
        "monika.application.execution.service.executors.tranche_executor.get_instrument_spec",
        return_value=MagicMock(lot_step=0.01, min_lot=0.01),
    ):
        with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)):
            assert (await svc.execute_tranche_order(bound_db, t_an, account_equity=None))["success"] is False

        with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)):
            await svc.gate.pause_trading(bound_db, "tr_gate_rej")
            assert (await svc.execute_tranche_order(bound_db, t_an, account_equity=10000.0))["success"] is False
            await svc.gate.resume_trading(bound_db)

        svc.broker_adapter = None
        svc.dry_run = True
        svc.rate_throttler = None
        with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)):
            res_tr_dbfail = await svc.execute_tranche_order(
                _FaultySessionProxy(bound_db, fail_commit=True), t_an, account_equity=10000.0
            )
            assert res_tr_dbfail["success"] is False
        await bound_db.rollback()
        await _clear_active_db_state(bound_db)
        _EXECUTED_ANALYSIS_IDS.clear()

        svc.dry_run = False
        svc.settings["paper_trading"]["enabled"] = False
        svc.settings["trading"]["paper_trading"]["enabled"] = False
        svc.settings["trading"]["force_live_override"] = True
        svc.mt5.place_order = AsyncMock(
            side_effect=[{"success": True, "ticket": 9101, "price": 1.1000}, RuntimeError("leg2 crash")]
        )
        svc.mt5.close_position = AsyncMock(side_effect=RuntimeError("rollback crash"))
        _install_exec_store(skip_order_events=False, save_pos_result=RuntimeError("save orphan err"))
        with (
            patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)),
            patch.object(
                oe_mod,
                "AgentNotifier",
                return_value=MagicMock(send_critical=AsyncMock(side_effect=RuntimeError("n err"))),
            ),
        ):
            res_tr_orph = await svc.execute_tranche_order(bound_db, t_an, account_equity=10000.0)
            assert res_tr_orph["success"] is False
        svc.settings["paper_trading"]["enabled"] = True
        svc.settings["trading"]["paper_trading"]["enabled"] = True
        svc.settings["trading"].pop("force_live_override", None)
        _EXECUTED_ANALYSIS_IDS.clear()
        get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
        await _clear_active_db_state(bound_db)


@pytest.mark.asyncio
async def test_application_execution_remaining_143_lines_coverage(
    bound_db: Any, monkeypatch: pytest.MonkeyPatch, weekday_clock: None
) -> None:
    """Close the final remaining branches across monika.application.execution using real SQLite and real RiskGate."""
    from monika.application.agent.estop import disarm_estop
    from monika.application.execution.effect_gate import AbortRequested, EffectGate
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.execution.service.emergency_manager import EmergencyManagerComponent
    from monika.application.execution.service.executors.analysis_preflight import PreflightContext
    import monika.application.execution.service.order_executor as oe_mod
    from monika.application.execution.service.order_executor import ExecutionResult, _EXECUTED_ANALYSIS_IDS
    from monika.core.container import get_container
    from monika.domain.risk.position_sizing import SizingResult
    from monika.domain.risk.risk_gate import RiskVerdict
    from monika.domain.risk.trade_proposal import TradeProposal
    from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
    from monika.infrastructure.database.repositories.execution_order_store_repository import (
        SqlAlchemyExecutionOrderStoreRepository,
    )

    await _seed_market_context(bound_db, symbol="EURUSD", price=1.1000)
    await _seed_market_context(bound_db, symbol="GBPUSD", price=1.2500)
    await _seed_market_context(bound_db, symbol="USDJPY", price=150.00)

    svc = ExecutionService(
        settings={
            "paper_trading": {"enabled": True, "initial_balance": 10000.0, "pause_system_on_daily_sl_limit": False},
            "trading": {
                "paper_trading": {"enabled": True, "pause_system_on_daily_sl_limit": False},
                "auto_execute": False,
                "min_paper_trades_before_live": 5,
                "graduation_min_win_rate": 0.6,
                "risk": {
                    "dynamic_risk_scaling": True,
                    "max_concurrent_positions": 5,
                    "max_daily_sl_hits": 1,
                },
            },
            "execution": {"max_execute_age_minutes": 15, "max_price_staleness_seconds": 60},
            "data_quality": {"max_brief_age_execution_hours": 12.0},
        },
        mt5_client=types.SimpleNamespace(
            is_connected=AsyncMock(return_value=True),
            ensure_connected=AsyncMock(return_value=True),
            get_symbol_info=AsyncMock(return_value={"contract_size": 100000.0}),
            get_open_positions=AsyncMock(return_value=[]),
            get_account_info=AsyncMock(return_value={"equity": 10000.0}),
            place_order=AsyncMock(return_value={"success": True, "ticket": 8001, "price": 1.1000}),
            close_position=AsyncMock(return_value={"success": True, "profit": 10.0}),
            get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
            get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
        ),
        dry_run=True,
    )

    # 1. emergency_manager.py: broker_adapter=None live close, _BareEM without _get_current_price, circuit breaker & kill_switch
    svc.broker_adapter = None
    svc.mt5.close_position = AsyncMock(return_value={"success": True, "profit": 12.0})
    bound_db.add(
        Position(
            mt5_ticket=101,
            symbol="EURUSD",
            direction="buy",
            status="open",
            is_paper=False,
            volume=1.0,
            entry_price=1.1000,
            pnl=0.0,
            source_strategy_id="rem_101",
        )
    )
    await bound_db.commit()
    assert (await svc.close_position_by_ticket(101))["success"] is True

    class _BareEM(EmergencyManagerComponent):
        def __init__(self, mt5_obj: object, gate_obj: Any) -> None:
            self.mt5 = mt5_obj
            self.gate = gate_obj
            self.dry_run = True
            self.settings = {"paper_trading": {"initial_balance": 10000.0}}

    bare_em = _BareEM(
        MagicMock(get_current_price=AsyncMock(return_value={"bid": 1.1005, "ask": 1.1007})),
        svc.gate,
    )
    pos_p1 = Position(
        mt5_ticket=102,
        symbol="EURUSD",
        direction="buy",
        status="open",
        is_paper=True,
        volume=1.0,
        entry_price=1.1000,
        source_strategy_id="rem_102",
    )
    bound_db.add(pos_p1)
    await bound_db.commit()
    res_p1 = await bare_em._close_paper_position(bound_db, pos_p1, "user", "manual")
    assert res_p1["success"] is True

    bare_em.mt5 = MagicMock(get_current_price=AsyncMock(side_effect=RuntimeError("mt5 price err")))
    pos_p2 = Position(
        mt5_ticket=103,
        symbol="EURUSD",
        direction="sell",
        status="open",
        is_paper=True,
        volume=1.0,
        entry_price=1.1000,
        source_strategy_id="rem_103",
    )
    bound_db.add_all(
        [
            pos_p2,
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="M15",
                timestamp=clock.now() + timedelta(minutes=1),
                open=1.0990,
                high=1.1000,
                low=1.0980,
                close=1.0990,
                volume=100.0,
            ),
        ]
    )
    await bound_db.commit()
    res_p2 = await bare_em._close_paper_position(bound_db, pos_p2, "user", "manual")
    assert res_p2["success"] is True

    with patch(
        "monika.infrastructure.notifications.telegram_notifier.AgentNotifier.send_warning",
        AsyncMock(side_effect=RuntimeError("cb notif err")),
    ):
        assert (await svc.trigger_circuit_breaker("drawdown", 60))["success"] is True

    # kill_switch TimeoutError retry, no adapter/mt5 fallback, and paper_session query error
    await _clear_active_db_state(bound_db)
    bound_db.add_all(
        [
            PaperTradeRecord(
                symbol="EURUSD",
                entry_price=1.1000,
                stop_loss=1.1050,
                take_profit=1.0900,
                direction="sell",
                risk_pct=1.0,
                opened_at=clock.now() - timedelta(hours=1),
                status="open",
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                entry_price=0.0,
                stop_loss=0.0,
                take_profit=0.0,
                direction="buy",
                risk_pct=1.0,
                opened_at=None,
                status="open",
            ),
        ]
    )
    await bound_db.commit()
    svc.broker_adapter = MagicMock(
        cancel_all_orders=AsyncMock(return_value={"cancelled": 0}),
        close_all_positions=AsyncMock(
            side_effect=[TimeoutError("close timeout"), {"closed": 0, "failed": 0, "total": 0, "errors": []}]
        ),
        get_open_positions=AsyncMock(return_value=[]),
    )
    svc.mt5.sync_positions_from_mt5 = AsyncMock()
    with patch("asyncio.sleep", AsyncMock()):
        ks_res1 = await svc.kill_switch("test_timeout_and_papers")
        assert ks_res1["paper_closed"] == 2

    orig_mt5 = svc.mt5
    svc.broker_adapter = None
    svc.mt5 = MagicMock(spec=[])
    bound_db.add(
        PaperTradeRecord(
            symbol="EURUSD",
            entry_price=1.1000,
            stop_loss=1.1050,
            take_profit=1.0900,
            direction="sell",
            risk_pct=1.0,
            opened_at=clock.now() - timedelta(hours=1),
            status="open",
        )
    )
    await bound_db.commit()
    with patch("asyncio.sleep", AsyncMock()):
        ks_res2 = await svc.kill_switch("no_adapter_no_mt5")
        assert ks_res2["total"] == 1

    orig_em_get_session = em_mod.get_session
    em_sess_calls = 0

    @asynccontextmanager
    async def _ks_paper_err_sess(*_a: object, **_k: object) -> AsyncIterator[Any]:
        nonlocal em_sess_calls
        em_sess_calls += 1
        if em_sess_calls == 3:
            yield _FaultySessionProxy(bound_db, fail_execute=True, execute_error=RuntimeError("paper query err"))
        else:
            yield bound_db

    monkeypatch.setattr(em_mod, "get_session", _ks_paper_err_sess)
    try:
        with patch("asyncio.sleep", AsyncMock()):
            await svc.kill_switch("paper_query_err")
    finally:
        monkeypatch.setattr(em_mod, "get_session", orig_em_get_session)

    svc.mt5 = orig_mt5
    disarm_estop()
    await svc.resume_trading(session=bound_db, requested_by="test")
    if svc.effect_gate is not None:
        svc.effect_gate.reset()

    # 2. risk_evaluator.py: Kelly positive and non-positive risk scaling
    with patch(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(
            side_effect=[
                {"by_symbol": {"EURUSD": {"trades": 20, "win_rate": 60.0, "payoff_ratio": 2.0}}},
                {"by_symbol": {"EURUSD": {"trades": 20, "win_rate": 10.0, "payoff_ratio": 0.0}}},
            ]
        ),
    ):
        r_kelly_pos = await svc._get_dynamic_risk_percent(bound_db, "EURUSD", 1.0)
        assert r_kelly_pos > 0
        r_kelly_neg = await svc._get_dynamic_risk_percent(bound_db, "EURUSD", 1.0)
        assert r_kelly_neg == 0.0

    # 4. position_synchronizer.py: closed_positions comment variants, _handle_stop_loss_hit non-pause, bad params_json reconcile
    now_dt = clock.now()
    bound_db.add(
        AssetAnalysis(id=550, symbol="EURUSD", decision="buy", confidence=0.8, generated_at=now_dt - timedelta(hours=2))
    )
    await bound_db.commit()
    comment_list = ["trailing_stop", "breakeven_sl", "be_close", "below_stop", "partial_tp", "manual_close"]
    for idx in range(1, len(comment_list) + 1):
        bound_db.add(
            Position(
                id=20 + idx,
                mt5_ticket=5000 + idx,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1000,
                sl=1.0950,
                tp=1.1100,
                pnl=10.0,
                status="open",
                is_paper=False,
                source_strategy_id=f"strat_comment_{idx}",
                opened_at=now_dt - timedelta(hours=1),
                closed_at=now_dt,
            )
        )
    await bound_db.commit()
    closed_with_comments = [
        MagicMock(
            id=20 + idx,
            mt5_ticket=5000 + idx,
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.1000,
            sl=1.0950,
            tp=1.1100,
            pnl=10.0,
            opened_at=now_dt - timedelta(hours=1),
            closed_at=now_dt,
            _mt5_close_reason=999,
            _mt5_exit_price=1.1010,
            comment=c_txt,
        )
        for idx, c_txt in enumerate(comment_list, start=1)
    ]
    svc.mt5.sync_positions_from_mt5 = AsyncMock(return_value={"closed_positions": closed_with_comments})
    svc.mt5.get_open_positions = AsyncMock(return_value=[])
    svc.mt5.get_account_info = AsyncMock(return_value={"equity": 10500.0})
    await svc.sync_positions()
    if getattr(svc, "_bg_tasks", None):
        await asyncio.gather(*list(svc._bg_tasks), return_exceptions=True)

    outcomes = (await bound_db.execute(select(TradeOutcome).order_by(TradeOutcome.position_id))).scalars().all()
    reasons_by_pos = {o.position_id: o.exit_reason for o in outcomes}
    assert reasons_by_pos[23] == "breakeven_sl"
    assert reasons_by_pos[24] == "other"

    for _i in range(2):
        bound_db.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.10,
                stop_loss=1.095,
                take_profit=1.11,
                status="closed",
                closed_at=now_dt,
                exit_reason="sl_hit",
            )
        )
    await bound_db.commit()
    await svc._handle_stop_loss_hit(bound_db, closed_with_comments[0])

    ord_bad_json = Order(
        client_order_id="c_bad_json",
        mt5_ticket=6001,
        symbol="EURUSD",
        direction="buy",
        order_type="market",
        requested_volume=0.1,
        requested_price=1.1000,
        analysis_id=550,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="rem_bad_json",
    )
    bound_db.add(ord_bad_json)
    await bound_db.commit()
    ord_bad_json.params_json = "{invalid_json"
    svc.broker_adapter = None
    svc.mt5.get_open_positions = AsyncMock(
        return_value=[
            {
                "ticket": 6001,
                "symbol": "EURUSD",
                "direction": "buy",
                "comment": "c_bad_json",
                "price_open": 1.1000,
                "volume": 0.1,
            }
        ]
    )
    svc.mt5.get_orders = AsyncMock(return_value=[])
    with patch.object(ps_mod.OrderLifecycleService, "transition_order_state", AsyncMock()):
        rec_bad_json = await svc.reconcile_inflight_orders()
        assert rec_bad_json["reconciled"] == 1
    await _clear_active_db_state(bound_db)

    # 5. analysis_preflight.py: winrate, brief mag err, brief sess err, mt5 disc, JPY spread None/err, live equity0, VIX err
    sizing_ok = SizingResult(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.20,
        recommended_lots=0.20,
        rr_ratio=2.0,
        is_valid=True,
    )
    sizing_bad = SizingResult(**{**sizing_ok.__dict__, "is_valid": False, "rejection_reasons": ["r"]})
    verdict_ok = RiskVerdict(approved=True, symbol="EURUSD", proposed_lots=0.20, checks_passed=["ok"], checks_failed=[])

    def _mk_an(**ov: object) -> types.SimpleNamespace:
        d: dict[str, object] = {
            "id": 501,
            "symbol": "EURUSD",
            "decision": "buy",
            "confidence": 0.85,
            "confluence_score": 16,
            "stop_loss": 1.0950,
            "take_profit": 1.1100,
            "take_profit_1": 1.1100,
            "entry_zone": {"price": 1.1000, "order_type": "market"},
            "generated_at": clock.now(),
            "rationale": "post-release bullish setup. Strong momentum.",
            "key_evidence": '["ev1"]',
            "confluence_factors_json": None,
            "decision_source": "llm",
            "source_strategy_id": None,
            "risk_multiplier": 1.0,
            "priced_in_score": 2.0,
            "specialist_biases_json": '{"tech": "bull"}',
            "debate_verdict": "buy",
            "debate_bull_thesis": "bull",
            "brief_id": None,
            "price_at_analysis": 1.1000,
            "brief_price_at_analysis": 1.1000,
            "atr_at_analysis": 0.0050,
            "invalidation": "Close below 1.0950",
            "invalidation_condition": "Close below 1.0950",
            "invalidation_price": 1.0950,
        }
        d.update(ov)
        return types.SimpleNamespace(**d)

    for idx_pt in range(5):
        bound_db.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.10,
                stop_loss=1.095,
                take_profit=1.11,
                status="closed",
                pnl_pct=1.0 if idx_pt == 0 else -1.0,
            )
        )
    await bound_db.commit()

    svc.dry_run = False
    svc.settings["paper_trading"]["enabled"] = False
    svc.settings["trading"]["paper_trading"]["enabled"] = False
    r_winrate, _ = await svc._validate_analysis_preflight(bound_db, _mk_an(), account_equity=10000.0)
    assert r_winrate is not None and "insufficient_paper_win_rate" in r_winrate.risk_checks_failed

    svc.dry_run = True
    svc.settings["paper_trading"]["enabled"] = True
    svc.settings["trading"]["paper_trading"]["enabled"] = True
    svc.broker_adapter = None
    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()})
    brief_ok = FundamentalBrief(generated_at=clock.now() - timedelta(minutes=5))
    bound_db.add(brief_ok)
    await bound_db.commit()

    with (
        patch(
            "monika.application.protocol.brief_contamination_guard.BriefContaminationGuard.check_magnitude_based_staleness",
            AsyncMock(side_effect=RuntimeError("mag err")),
        ),
        patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)),
    ):
        await svc._validate_analysis_preflight(bound_db, _mk_an(brief_id=brief_ok.id), account_equity=10000.0)

    orig_oe_get_session = oe_mod.get_session

    @asynccontextmanager
    async def _fail_brief_sess(*_a: object, **_k: object) -> AsyncIterator[Any]:
        yield _FaultySessionProxy(bound_db, fail_execute=True, execute_error=RuntimeError("brief err"))

    monkeypatch.setattr(oe_mod, "get_session", _fail_brief_sess)
    try:
        with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)):
            await svc._validate_analysis_preflight(bound_db, _mk_an(brief_id=brief_ok.id), account_equity=10000.0)
    finally:
        monkeypatch.setattr(oe_mod, "get_session", orig_oe_get_session)

    svc.dry_run = False
    svc.settings["trading"]["force_live_override"] = True
    svc.broker_adapter = MT5LiveAdapter(svc.mt5, settings=svc.settings, dry_run=False, service=svc)
    svc.mt5.ensure_connected = AsyncMock(return_value=False)
    r_mt5_disc, _ = await svc._validate_analysis_preflight(bound_db, _mk_an(), account_equity=10000.0)
    assert r_mt5_disc is not None and "mt5_disconnected" in r_mt5_disc.risk_checks_failed
    svc.mt5.ensure_connected = AsyncMock(return_value=True)

    svc.broker_adapter = None
    svc.mt5.get_current_price = AsyncMock(side_effect=[{"bid": 150.00, "ask": 150.02, "time": clock.now()}, None])
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)):
        await svc._validate_analysis_preflight(
            bound_db,
            _mk_an(
                symbol="USDJPY",
                entry_zone={"price": 150.00},
                stop_loss=149.00,
                take_profit=152.00,
                take_profit_1=152.00,
            ),
            account_equity=10000.0,
        )

    svc.mt5.get_current_price = AsyncMock(
        side_effect=[{"bid": 150.00, "ask": 150.02, "time": clock.now()}, RuntimeError("spread fetch err")]
    )
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)):
        await svc._validate_analysis_preflight(
            bound_db,
            _mk_an(
                symbol="USDJPY",
                entry_zone={"price": 150.00},
                stop_loss=149.00,
                take_profit=152.00,
                take_profit_1=152.00,
            ),
            account_equity=10000.0,
        )

    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()})
    svc.mt5.get_account_info = AsyncMock(return_value={"equity": 0.0})
    r_zero_eq, _ = await svc._validate_analysis_preflight(
        bound_db, _mk_an(entry_zone={"price": "invalid_float"}), account_equity=None
    )
    assert r_zero_eq is not None and "live_equity_unavailable" in r_zero_eq.risk_checks_failed

    svc.dry_run = True
    svc.settings["trading"].pop("force_live_override", None)
    svc.settings["paper_trading"]["enabled"] = True
    svc.settings["trading"]["paper_trading"]["enabled"] = True
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad)):
        await svc._validate_analysis_preflight(
            _FaultySessionProxy(bound_db, fail_execute_on_call=3, execute_error=RuntimeError("vix err")),
            _mk_an(),
            account_equity=10000.0,
        )

    # 6. analysis_submission.py: broker_adapter=None, partial fill + bad atr/biases/add_all/dl/traj/commit errs, orphan mt5 close
    await _clear_active_db_state(bound_db)
    ctx_sub = PreflightContext(
        start=clock.now(),
        symbol="EURUSD",
        decision="buy",
        sizing=sizing_ok,
        verdict=verdict_ok,
        is_edge_signal=False,
        current_price=1.1000,
        order_type="market",
        entry_price=1.1000,
        sl_price=1.0950,
        tp_price=1.1100,
        account_equity=10000.0,
        is_post_release=False,
    )
    sub_an = _mk_an(id=601, specialist_biases_json="{bad_json", source_strategy_id="rem_601")

    svc.rate_throttler = None
    svc.broker_adapter = None
    svc.effect_gate = None
    with pytest.raises(RuntimeError, match="Broker adapter is not initialized"):
        await svc._submit_and_record_order(bound_db, sub_an, ctx_sub)

    await _clear_active_db_state(bound_db)
    for ti in (
        await bound_db.scalars(
            select(TechnicalIndicator).where(
                TechnicalIndicator.symbol == "EURUSD", TechnicalIndicator.indicator_name == "ATR_14"
            )
        )
    ).all():
        ti.value_json = "bad_json"
    bound_db.add(SystemConfig(key="last_successful_execution", value="old_ts"))
    await bound_db.commit()

    svc.effect_gate = EffectGate()
    svc.broker_adapter = types.SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 7001, "price": 1.1001, "executed_volume": 0.10})
    )
    sess_sub_1 = _FaultySessionProxy(bound_db, fail_add_all=True, fail_commit_on_call=3)
    with (
        patch("monika.application.analytics.paper_tracker.PaperTracker.open_paper_trade", AsyncMock()),
        patch(
            "monika.application.analysis.memory.decision_log.DecisionLogger.log_decision",
            AsyncMock(side_effect=RuntimeError("dl err")),
        ),
        patch.object(svc.trajectory_logger, "log_trajectory", side_effect=RuntimeError("traj err")),
        patch("monika.application.graph.nodes.risk.proposal_notifier.send_execution_notification", AsyncMock()),
    ):
        res_sub_1 = await svc._submit_and_record_order(
            sess_sub_1, _mk_an(id=602, specialist_biases_json="{bad_json", source_strategy_id="rem_602"), ctx_sub
        )
        assert res_sub_1.executed is True
    await _clear_active_db_state(bound_db)

    svc.dry_run = False
    svc.settings["paper_trading"]["enabled"] = False
    svc.settings["trading"]["paper_trading"]["enabled"] = False
    closed_tickets_mt5: list[int] = []

    async def _mt5_close_rec(ticket: int) -> dict[str, object]:
        closed_tickets_mt5.append(ticket)
        return {"success": True}

    svc.mt5.close_position = _mt5_close_rec

    async def _save_pos_clearing_adapter(**_k: object) -> None:
        svc.broker_adapter = None
        return None

    svc.broker_adapter = types.SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 7002, "price": 1.1000, "executed_volume": 0.20})
    )
    _install_exec_store(
        open_positions_count=0,
        skip_order_events=False,
        override_save_pos=True,
        save_pos_fn=_save_pos_clearing_adapter,
        log_result_noop=False,
    )
    with pytest.raises(RuntimeError, match="Failed to persist position"):
        await svc._submit_and_record_order(bound_db, _mk_an(id=603, source_strategy_id="rem_603"), ctx_sub)
    assert closed_tickets_mt5 == [7002]
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
    await _clear_active_db_state(bound_db)
    from sqlalchemy import delete

    await bound_db.execute(delete(PaperTradeRecord))
    await bound_db.execute(delete(Position))
    await bound_db.execute(delete(TradeOutcome))
    await bound_db.commit()
    svc.settings["trading"]["risk"]["max_daily_trades"] = 50

    # 7. paired_executor.py: orphan err, AbortRequested LEG2, adapter=None LEG2 fail flip dry_run
    p_an = _mk_an(
        id=701,
        symbol="EURUSD",
        decision="buy",
        entry_zone={"price": 1.1000},
        stop_loss=1.0950,
        take_profit=1.1100,
        take_profit_1=1.1100,
        source_strategy_id=None,
    )
    h_an = _mk_an(
        id=702,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.2500},
        stop_loss=1.2550,
        take_profit=1.2400,
        take_profit_1=1.2400,
        invalidation_condition="Close above 1.2550",
        source_strategy_id=None,
    )
    svc.mt5.get_symbol_info = AsyncMock(return_value={"contract_size": 100000.0})

    svc.effect_gate = EffectGate()
    svc.dry_run = False
    svc.settings["trading"]["force_live_override"] = True
    svc.rate_throttler = None
    svc.broker_adapter = types.SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
        submit_order=AsyncMock(
            side_effect=[{"success": True, "ticket": 8101, "price": 1.1000}, {"success": False, "error": "leg2 fail"}]
        ),
        close_position=AsyncMock(return_value={"success": False, "error": "rb fail"}),
    )
    _install_exec_store(
        open_positions_count=0,
        skip_order_events=False,
        save_pos_result=RuntimeError("save orphan primary err"),
        log_result_noop=False,
    )
    from dataclasses import replace as _dc_replace

    _sz_hedge_7 = _dc_replace(
        sizing_ok, symbol="GBPUSD", direction="SELL", entry_price=1.2500, stop_loss=1.2550, take_profit=1.2400
    )
    with (
        patch.object(svc.sizer, "calculate_with_session", AsyncMock(side_effect=[sizing_ok, _sz_hedge_7])),
        patch.object(oe_mod, "AgentNotifier", return_value=MagicMock(send_critical=AsyncMock())),
    ):
        r_pair_1 = await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0)
        assert r_pair_1["success"] is False
        assert p_an.execution_status == "orphan_emergency"
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
    await _clear_active_db_state(bound_db)
    svc.settings["trading"].pop("force_live_override", None)
    _EXECUTED_ANALYSIS_IDS.clear()
    if hasattr(svc, "idempotency_guard") and hasattr(svc.idempotency_guard, "_records"):
        svc.idempotency_guard._records.clear()
    from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard as _IG

    _IG.get_instance()._records.clear()
    from sqlalchemy import delete as _sa_delete
    from monika.infrastructure.database.domain_models.system import IdempotencyInFlight as _IdemRec

    await bound_db.execute(_sa_delete(_IdemRec))
    await bound_db.commit()

    svc.dry_run = True
    svc.settings["paper_trading"]["enabled"] = True
    svc.settings["trading"]["paper_trading"]["enabled"] = True
    svc.broker_adapter = types.SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
        submit_order=AsyncMock(return_value={"success": True, "ticket": 8102, "price": 1.1000}),
        close_position=AsyncMock(return_value={"success": True, "error": None}),
    )
    gate_calls = 0

    async def _admit_abort_on_second(fn: object, **_kw: object) -> dict[str, object]:
        nonlocal gate_calls
        gate_calls += 1
        if gate_calls == 2:
            raise AbortRequested("leg2 abort")
        res = fn() if callable(fn) else None
        return await res if hasattr(res, "__await__") else {"success": True, "ticket": 8102}

    svc.effect_gate = types.SimpleNamespace(admit=_admit_abort_on_second)
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(side_effect=[sizing_ok, _sz_hedge_7])):
        r_pair_2 = await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0)
        assert r_pair_2["success"] is False
        assert p_an.execution_status == "rolled_back"
    await _clear_active_db_state(bound_db)
    _EXECUTED_ANALYSIS_IDS.clear()

    svc.broker_adapter = None
    svc.effect_gate = None
    svc.dry_run = True

    async def _emit_flip_dry_on_leg2(payload: dict[str, object]) -> None:
        if payload.get("new_state") == "submitted" and "LEG2" in str(payload.get("reason") or ""):
            svc.dry_run = False

    async def _mt5_leg2_fail_flip_dry(*_a: object, **_k: object) -> dict[str, object]:
        svc.dry_run = True
        return {"success": False, "error": "mt5 leg2 fail"}

    svc.mt5.place_order = _mt5_leg2_fail_flip_dry
    _install_exec_store(
        open_positions_count=0,
        skip_order_events=False,
        log_result_noop=False,
        on_emit_order_event=_emit_flip_dry_on_leg2,
    )
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(side_effect=[sizing_ok, _sz_hedge_7])):
        r_pair_3 = await svc.execute_paired_analyses(bound_db, p_an, h_an, "pg_123456", 10000.0)
        assert r_pair_3["success"] is False
        assert p_an.execution_status == "rolled_back"
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
    await _clear_active_db_state(bound_db)
    _EXECUTED_ANALYSIS_IDS.clear()

    # 8. preplanned_executor.py against real SQLite + real RiskGate
    exec_preplanned_fn = getattr(svc, "execute_preplanned_order")
    assert (await exec_preplanned_fn(bound_db, "EURUSD", "not_a_dict")).executed is False

    assert (
        await svc.execute_preplanned_order(
            bound_db, "EURUSD", {"decision": "buy", "stop_loss": 0.0, "take_profit": 1.1100}
        )
    ).executed is False

    svc.mt5.get_current_price = AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()})
    assert (
        await svc.execute_preplanned_order(
            bound_db, "EURUSD", {"decision": "buy", "stop_loss": 1.1050, "take_profit": 1.1100}
        )
    ).executed is False
    assert (
        await svc.execute_preplanned_order(
            bound_db, "EURUSD", {"decision": "sell", "stop_loss": 1.0950, "take_profit": 1.0900}
        )
    ).executed is False

    assert (
        await svc.execute_preplanned_order(
            bound_db,
            "EURUSD",
            {
                "decision": "buy",
                "entry_price": 1.0000,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "max_slippage_pct": 0.1,
            },
        )
    ).executed is False

    assert (
        await svc.execute_preplanned_order(
            bound_db,
            "EURUSD",
            {
                "decision": "buy",
                "entry_price": 1.0990,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "max_slippage_pct": 50.0,
                "max_slippage_pips": 2.0,
            },
        )
    ).executed is False

    sizing_bad_pips = types.SimpleNamespace(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips="not_a_float",
        pip_value_per_lot=10.0,
        raw_lots=0.10,
        recommended_lots=0.10,
        rr_ratio=2.0,
        is_valid=True,
        rejection_reasons=[],
    )
    svc.broker_adapter = None
    svc.effect_gate = None
    with (
        patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_bad_pips)),
        patch(
            "monika.infrastructure.database.event_store.TradingEventStore.emit",
            AsyncMock(side_effect=RuntimeError("emit err")),
        ),
        pytest.raises(RuntimeError, match="Broker adapter is not initialized"),
    ):
        await svc.execute_preplanned_order(
            bound_db,
            "EURUSD",
            {
                "decision": "buy",
                "entry_price": 1.1000,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "lot_size": 0.15,
                "confluence_score": 16,
                "priced_in_score": 2,
                "invalidation_condition": "Close below 1.0950",
                "rationale": "Preplanned emit.",
                "source_strategy_id": None,
            },
            account_equity=10000.0,
        )
    await _clear_active_db_state(bound_db)

    svc.broker_adapter = types.SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
        submit_order=AsyncMock(return_value={"success": False, "error": "broker rej"}),
    )
    svc.effect_gate = EffectGate()
    with (
        patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)),
        patch(
            "monika.application.execution.service.self_healing_executor.MT5SelfHealingExecutor.heal_and_reexecute",
            AsyncMock(side_effect=RuntimeError("heal crash")),
        ),
    ):
        r_prep_rej = await svc.execute_preplanned_order(
            bound_db,
            "EURUSD",
            {
                "decision": "buy",
                "entry_price": 1.1000,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "confluence_score": 16,
                "priced_in_score": 2,
                "invalidation_condition": "Close below 1.0950",
                "rationale": "Preplanned rej.",
                "source_strategy_id": None,
            },
            account_equity=10000.0,
        )
        assert r_prep_rej.executed is False
    await _clear_active_db_state(bound_db)

    svc.broker_adapter = types.SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
        submit_order=AsyncMock(
            return_value={
                "success": True,
                "ticket": 8901,
                "price": None,
                "slippage_pips": None,
                "executed_volume": 0.05,
            }
        ),
    )
    svc.effect_gate = EffectGate()
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)):
        r_prep_part = await svc.execute_preplanned_order(
            bound_db,
            "EURUSD",
            {
                "decision": "buy",
                "entry_price": 1.1000,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "confluence_score": 16,
                "priced_in_score": 2,
                "invalidation_condition": "Close below 1.0950",
                "rationale": "Preplanned part.",
                "source_strategy_id": None,
            },
            analysis_id=None,
            account_equity=10000.0,
        )
        assert r_prep_part.executed is True
    await _clear_active_db_state(bound_db)

    # 9. proposal_executor.py: pre_order waterfall returns dict_plan with real RiskGate.evaluate_proposal
    prop_ok = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        lot_size=0.10,
        confluence_score=16.0,
        account_equity=10000.0,
        metadata={
            "analysis_id": 10,
            "priced_in_score": 2,
            "confidence": 0.85,
            "rationale": "test",
            "source_agent": "agent",
        },
        analysis=_mk_an(
            id=10,
            symbol="EURUSD",
            decision="buy",
            stop_loss=1.0950,
            take_profit=1.1100,
            take_profit_1=1.1100,
            source_strategy_id=None,
        ),
    )
    svc.idempotency_guard = MagicMock(
        generate_key=MagicMock(return_value="k_dict"),
        acquire_lock=AsyncMock(return_value=(True, None)),
        release_lock=AsyncMock(),
        mark_completed=AsyncMock(),
        mark_failed=AsyncMock(),
    )
    fake_engine_dict = MagicMock(
        emit_waterfall=AsyncMock(
            return_value=(True, {"decision": "buy", "stop_loss": 1.0950, "take_profit": 1.1100, "lot_size": 0.10})
        ),
        emit_hook=AsyncMock(),
    )
    res_exec_ok = ExecutionResult(
        symbol="EURUSD",
        analysis_id=10,
        decision="buy",
        sizing=sizing_ok,
        risk_approved=True,
        risk_checks_passed=["all"],
        risk_checks_failed=[],
        risk_rejection_reasons=[],
        executed=True,
        mt5_ticket=9001,
        executed_price=1.1000,
        executed_lots=0.10,
        mt5_error=None,
        position_id=1,
        timestamp=clock.now(),
        elapsed_ms=5,
    )
    with (
        patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=fake_engine_dict),
        patch.object(svc, "execute_preplanned_order", AsyncMock(return_value=res_exec_ok)),
    ):
        assert (await svc.execute_proposal(bound_db, prop_ok)).executed is True

    # 10. tranche_executor.py: awaitable submit_order result, dry_run rollback, live no-close rollback
    t_an2 = _mk_an(
        id=901,
        symbol="EURUSD",
        decision="buy",
        current_price=1.1000,
        entry_price=1.1000,
        entry_zone={"price": 1.1000},
        stop_loss=1.0950,
        take_profit=1.1100,
        take_profit_1=1.1100,
        take_profit_2=1.1200,
        source_strategy_id=None,
    )
    t_an2_live = _mk_an(
        id=902,
        symbol="EURUSD",
        decision="buy",
        current_price=1.1000,
        entry_price=1.1000,
        entry_zone={"price": 1.1000},
        stop_loss=1.0950,
        take_profit=1.1100,
        take_profit_1=1.1100,
        take_profit_2=1.1200,
        source_strategy_id=None,
    )
    with patch(
        "monika.application.execution.service.executors.tranche_executor.get_instrument_spec",
        return_value=MagicMock(lot_step=0.01, min_lot=0.01),
    ):

        async def _leg1_coro() -> dict[str, object]:
            return {"success": True, "ticket": 9501, "price": 1.1000}

        async def _leg2_coro() -> dict[str, object]:
            return {"success": False, "error": "leg2 dry fail"}

        svc.dry_run = True
        svc.broker_adapter = types.SimpleNamespace(
            get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
            submit_order=AsyncMock(side_effect=[_leg1_coro(), _leg2_coro()]),
        )
        with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)):
            r_tr_dry = await svc.execute_tranche_order(bound_db, t_an2, account_equity=10000.0)
            assert r_tr_dry["success"] is False
            assert t_an2.execution_status == "rolled_back"
        await _clear_active_db_state(bound_db)
        _EXECUTED_ANALYSIS_IDS.clear()

        svc.dry_run = False
        svc.settings["paper_trading"]["enabled"] = False
        svc.settings["trading"]["paper_trading"]["enabled"] = False
        svc.settings["trading"]["force_live_override"] = True
        svc.mt5 = None
        svc.broker_adapter = types.SimpleNamespace(
            get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
            submit_order=AsyncMock(
                side_effect=[
                    {"success": True, "ticket": 9502, "price": 1.1000},
                    {"success": False, "error": "leg2 live fail"},
                ]
            ),
        )
        with (
            patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=sizing_ok)),
            patch.object(oe_mod, "AgentNotifier", return_value=MagicMock(send_critical=AsyncMock())),
        ):
            r_tr_no_close = await svc.execute_tranche_order(bound_db, t_an2_live, account_equity=10000.0)
            assert r_tr_no_close["success"] is False
            assert t_an2_live.execution_status == "orphan_emergency"
        svc.settings["paper_trading"]["enabled"] = True
        svc.settings["trading"]["paper_trading"]["enabled"] = True
        svc.settings["trading"].pop("force_live_override", None)
        _EXECUTED_ANALYSIS_IDS.clear()
        await _clear_active_db_state(bound_db)
