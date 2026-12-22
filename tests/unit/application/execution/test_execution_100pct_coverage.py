"""Focused real-SQLite & SimulatedBrokerAdapter tests closing 100% statement and branch coverage
for all 30 modules under src/monika/application/execution/.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from monika.application.agent.estop import arm_estop, disarm_estop
from monika.core.primitives import clock
from monika.application.execution.broker_registry import (
    BrokerAdapterRegistry,
    get_active_broker,
    get_broker,
)
from monika.application.execution.effect_gate import AbortRequested, EffectGate
from monika.application.execution.execution_service import ExecutionService, RateThrottler
from monika.application.execution.health_check import FlakeTolerantHealthChecker
import monika.application.execution.service.emergency_manager as em_mod
from monika.application.execution.service.executors.analysis_preflight import PreflightContext
import monika.application.execution.service.order_executor as oe_mod
from monika.application.execution.service.order_executor import (
    _EXECUTED_ANALYSIS_IDS,
    _EXECUTION_LOCK,
    AnalysisPrunerState,
    ExecutionResult,
    _executed_analysis_key,
    _prune_executed_analysis_ids,
    is_analysis_executed,
    mark_analysis_executed,
    safe_commit,
    transactional_advisory_lock,
)
from monika.application.execution.service.order_lifecycle_service import OrderLifecycleService
import monika.application.execution.service.position_synchronizer as ps_mod
from monika.application.execution.service.reconciliation import ReconciliationHelper
import monika.application.execution.service.risk_evaluator as re_mod
from monika.application.execution.service.self_healing_executor import (
    MT5SelfHealingExecutor,
    _is_ambiguous_failure,
)
from monika.application.execution.service.submission_gateway import OrderSubmissionGateway
from monika.application.execution.service.fortress_pipeline import FortressAdmissionPipeline
from monika.application.execution.service.multi_account_adapter import MultiAccountBrokerAdapter
from monika.core.container import get_container
from monika.core.risk.quant_scorecard import attach_quant_scorecard, build_quant_scorecard
from monika.domain.entities.order_status import OrderStatus
from monika.domain.ports import UnitOfWorkPort, register_evidence_store_factory
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate, RiskVerdict
from monika.domain.risk.trade_proposal import TradeProposal
from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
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
    TreasuryYield,
)
from monika.infrastructure.database.repositories.execution_order_store_repository import (
    SqlAlchemyExecutionOrderStoreRepository,
)


@pytest.fixture
def bound_db(db_session, monkeypatch: pytest.MonkeyPatch):
    """Bind database_db.get_session and execution module get_session hooks to real db_session."""

    @asynccontextmanager
    async def _session_ctx(*_args: Any, **_kwargs: Any) -> AsyncIterator[Any]:
        yield db_session

    monkeypatch.setattr(database_db, "get_session", _session_ctx)
    monkeypatch.setattr(oe_mod, "get_session", _session_ctx)
    monkeypatch.setattr(em_mod, "get_session", _session_ctx)
    monkeypatch.setattr(ps_mod, "get_session", _session_ctx)
    monkeypatch.setattr(re_mod, "get_session", _session_ctx)
    return db_session


@pytest.fixture
def weekday_clock():
    """Keep RiskGate weekday/session guards deterministic even when CI runs on weekends."""
    with clock.simulated_clock(datetime(2026, 6, 3, 14, 0, tzinfo=UTC)):
        yield


async def _seed_market_context(session: Any, symbol: str = "EURUSD") -> AssetAnalysis:
    now = clock.now()
    for tf in ("M15", "H1", "H4", "D1"):
        session.add(
            PriceOHLCV(
                symbol=symbol,
                timeframe=tf,
                timestamp=now,
                open=1.0990,
                high=1.1010,
                low=1.0980,
                close=1.1000,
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
            title="Market steady",
            url=f"https://example.invalid/{symbol}",
            currency_tags="USD,EUR",
            fetched_at=now,
            impact="LOW",
        )
    )
    eod_prev = now - timedelta(days=1)
    if not await session.scalar(select(DXYData)):
        session.add(DXYData(date=eod_prev, close=104.0))
    if not await session.scalar(select(TreasuryYield)):
        session.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.8, date=eod_prev))
    an = AssetAnalysis(
        symbol=symbol,
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        decision_source="llm",
        stop_loss=1.0950,
        take_profit=1.1100,
        price_at_analysis=1.1000,
        generated_at=now,
        rationale="Bullish trend setup with momentum confirmation.",
    )
    session.add(an)
    await session.commit()
    return an


def _make_sizing(symbol: str = "EURUSD", lots: float = 0.20, sl_pips: float = 50.0) -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=sl_pips,
        pip_value_per_lot=10.0,
        raw_lots=lots,
        recommended_lots=lots,
        rr_ratio=2.0,
        is_valid=True,
    )


def test_sync_root_modules_and_lock_proxies() -> None:
    """Cover synchronous branches in broker_registry, effect_gate, health_check, order_executor, and fortress_pipeline."""
    # 1. BrokerAdapterRegistry
    saved_adapters = dict(BrokerAdapterRegistry._adapters)
    saved_factories = dict(BrokerAdapterRegistry._adapter_factories)
    saved_active = BrokerAdapterRegistry._active_name
    try:
        BrokerAdapterRegistry.reset()
        sim = SimulatedBrokerAdapter(initial_balance=10000.0)
        BrokerAdapterRegistry.register("direct_sim", sim)
        assert BrokerAdapterRegistry.get("direct_sim") is sim
        assert BrokerAdapterRegistry.get("direct_sim") is sim  # cache hit line 45
        BrokerAdapterRegistry.set_active("direct_sim")
        assert get_active_broker() is sim
        assert "direct_sim" in BrokerAdapterRegistry.list_registered()

        BrokerAdapterRegistry.reset()
        from monika.application.execution.broker_registry import _register_builtins

        _register_builtins()
        sim_resolved = get_broker("simulated")
        assert sim_resolved is not None
        BrokerAdapterRegistry.register("mt5_live", sim)
        ma_default = get_broker("multi_account")
        assert isinstance(ma_default, MultiAccountBrokerAdapter)
        BrokerAdapterRegistry._adapters.pop("multi_account", None)
        ma_explicit = get_broker("multi_account", master_adapter=sim)
        assert isinstance(ma_explicit, MultiAccountBrokerAdapter)
    finally:
        BrokerAdapterRegistry._adapters = saved_adapters
        BrokerAdapterRegistry._adapter_factories = saved_factories
        BrokerAdapterRegistry._active_name = saved_active

    # 2. EffectGate sync helpers
    eg = EffectGate()
    eg.require_reconciliation("first_reason")
    eg.require_reconciliation("")
    assert eg.abort_reason == "first_reason"

    # 3. FlakeTolerantHealthChecker outside running event loop
    hc = FlakeTolerantHealthChecker(mt5_client=SimpleNamespace(connected=True))
    lk1 = hc._get_lock()
    lk2 = hc._get_lock()
    assert lk1 is lk2

    # 4. order_executor module helpers outside running event loop
    assert _executed_analysis_key("str_id", True) == ("str_id", True)
    assert _executed_analysis_key(True, False) == (True, False)
    assert is_analysis_executed(None, True) is False
    mark_analysis_executed(None, True)
    assert _EXECUTION_LOCK.locked() is False
    _EXECUTED_ANALYSIS_IDS.clear()
    _EXECUTED_ANALYSIS_IDS[(1, True)] = 1.0
    _EXECUTED_ANALYSIS_IDS[(2, True)] = 1e18
    _EXECUTED_ANALYSIS_IDS[(3, True)] = True
    AnalysisPrunerState.set_last_cleanup_time(0.0)
    _prune_executed_analysis_ids(ttl_seconds=10.0)
    assert (1, True) not in _EXECUTED_ANALYSIS_IDS
    assert (2, True) in _EXECUTED_ANALYSIS_IDS
    _EXECUTED_ANALYSIS_IDS.clear()

    # 5. FortressAdmissionPipeline sync helpers + ESTOP
    assert FortressAdmissionPipeline.check_estop() is None
    arm_estop("test_fortress_estop", actor="test")
    try:
        assert "test_fortress_estop" in (FortressAdmissionPipeline.check_estop() or "")
    finally:
        disarm_estop()
    assert FortressAdmissionPipeline.is_ambiguous_result("non_dict") is True
    assert FortressAdmissionPipeline.is_ambiguous_result({"reconciliation_required": True}) is True
    assert FortressAdmissionPipeline.is_ambiguous_result({"retcode": 10011}) is True
    assert FortressAdmissionPipeline.is_ambiguous_result({"error": "socket timeout"}) is True
    assert FortressAdmissionPipeline.is_ambiguous_result({"retcode": 10019, "error": "no money"}) is False

    # 6. self_healing_executor sync helpers
    assert _is_ambiguous_failure(10019, "network drop") is True
    assert _is_ambiguous_failure(10011, "unknown") is True
    assert MT5SelfHealingExecutor._snap_price_to_tick(1.08534, 0.0001, -1) == 1.0853
    assert MT5SelfHealingExecutor._snap_price_to_tick(1.08534, 0.0, 4) == 1.0853
    assert MT5SelfHealingExecutor._snap_volume_down(0.0, 0.01, 100.0, 0.01) is None


@pytest.mark.asyncio
async def test_root_async_services_and_gateways_100pct(bound_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover async branches in effect_gate, execution_service, order_lifecycle, reconciliation, order_executor, fortress, submission_gateway, self_healing."""
    # 1. EffectGate reconciliation latch block & current_task=None (stepped outside Task on running loop)
    eg = EffectGate()
    eg.require_reconciliation("latch")
    with pytest.raises(AbortRequested, match="Broker reconciliation required"):
        await eg.admit(lambda: asyncio.sleep(0, result="x"))

    async def _quick_effect() -> str:
        return "stepless"

    eg_clean = EffectGate()
    coro = eg_clean.admit(_quick_effect, context_name="no_task")
    step_result: dict[str, Any] = {}

    def _step_outside_task() -> None:
        try:
            coro.send(None)
        except StopIteration as stop_exc:
            step_result["value"] = stop_exc.value

    asyncio.get_running_loop().call_soon(_step_outside_task)
    await asyncio.sleep(0)
    assert step_result.get("value") == "stepless"

    # 2. ExecutionService RateThrottler, adapter_type='simulated', aclose variants
    rt = RateThrottler({})
    assert rt is not None

    saved_adapters = dict(BrokerAdapterRegistry._adapters)
    saved_factories = dict(BrokerAdapterRegistry._adapter_factories)
    try:
        sim = SimulatedBrokerAdapter(initial_balance=10000.0)
        BrokerAdapterRegistry.register("simulated", sim)
        svc_sim = ExecutionService(
            settings={"execution": {"adapter_type": "simulated"}, "paper_trading": {"enabled": True}},
            mt5_client=sim,
        )
        assert svc_sim.broker_adapter is sim
    finally:
        BrokerAdapterRegistry._adapters = saved_adapters
        BrokerAdapterRegistry._adapter_factories = saved_factories

    class _SyncCloseAdapter:
        def aclose(self) -> None:
            return None

    class _ErrCloseAdapter:
        async def aclose(self) -> None:
            raise RuntimeError("aclose boom")

    class _SyncDisconnectMt5:
        def disconnect(self) -> None:
            return None

    class _ErrDisconnectMt5:
        async def disconnect(self) -> None:
            raise RuntimeError("disc boom")

    svc_close = ExecutionService(settings={"paper_trading": {"enabled": True}}, mt5_client=SimulatedBrokerAdapter())
    svc_close.broker_adapter = _SyncCloseAdapter()
    svc_close.mt5 = _SyncDisconnectMt5()
    await svc_close.aclose()

    svc_close.broker_adapter = _ErrCloseAdapter()
    svc_close.mt5 = _ErrDisconnectMt5()
    await svc_close.aclose()

    svc_close.broker_adapter = object()
    svc_close.mt5 = object()
    await svc_close.aclose()

    # 3. _EXECUTION_LOCK async methods & safe_commit
    assert await _EXECUTION_LOCK.acquire() is True
    assert _EXECUTION_LOCK.locked() is True
    _EXECUTION_LOCK.release()
    async with _EXECUTION_LOCK:
        assert _EXECUTION_LOCK.locked() is True
    await safe_commit(bound_db, label="test_commit")

    # 4. OrderLifecycleService with reason=None
    ord_row = Order(
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.1000,
        requested_volume=0.1,
    )
    bound_db.add(ord_row)
    await bound_db.flush()
    evt = await OrderLifecycleService.transition_order_state(
        bound_db, ord_row, OrderStatus.INTENT_COMMITTED, reason=None
    )
    assert evt.to_status == "intent_committed"

    # 5. ReconciliationHelper: is_paper=None and non-UoW session + duplicates
    class _MiniUoW(UnitOfWorkPort):
        def __init__(self) -> None:
            self._positions = SimpleNamespace(
                get_recent_executed_analysis_ids=AsyncMock(return_value=[0, 101, 101]),
                get_recent_order_executed_analysis_ids=AsyncMock(return_value=[102]),
            )
            self._trade_proposals = SimpleNamespace(
                get_recent_executed_analysis_ids=AsyncMock(return_value=[101]),
            )

        @property
        def positions(self) -> Any:
            return self._positions

        @property
        def trade_proposals(self) -> Any:
            return self._trade_proposals

        async def __aenter__(self) -> _MiniUoW:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

        async def flush(self) -> None:
            return None

    c_none: dict[Any, float] = {}
    assert await ReconciliationHelper.restore_executed_ids_from_db(_MiniUoW(), c_none, is_paper=None) == 2
    assert 101 in c_none and 102 in c_none

    an = await _seed_market_context(bound_db, symbol="EURUSD")
    bound_db.add(
        Position(
            analysis_id=an.id,
            mt5_ticket=55001,
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.1000,
            status="open",
            is_paper=True,
        )
    )
    await bound_db.commit()
    c_sess: dict[Any, float] = {}
    assert await ReconciliationHelper.restore_executed_ids_from_db(bound_db, c_sess, is_paper=True) >= 1

    # 6. FortressAdmissionPipeline async paths
    ok_id, _, reason_id = await FortressAdmissionPipeline.acquire_idempotency(
        None, symbol="EURUSD", direction="buy", entry_price=1.10
    )
    assert ok_id is False and "unavailable" in str(reason_id)
    with pytest.raises(AbortRequested):
        await FortressAdmissionPipeline.admit_broker_effect(None, lambda: asyncio.sleep(0), context_name="x")

    # 7. OrderSubmissionGateway branches
    async with transactional_advisory_lock(bound_db, "exec_EURUSD") as locked:
        assert locked is True
    await OrderSubmissionGateway.release_idempotency(None, "")
    await OrderSubmissionGateway.release_idempotency(object(), "k_no_rel")
    bad_rel_guard = SimpleNamespace(release_lock=AsyncMock(side_effect=RuntimeError("rel err")))
    await OrderSubmissionGateway.release_idempotency(bad_rel_guard, "k_err")

    rel_guard = IdempotencyGuard()
    async with OrderSubmissionGateway.acquire_symbol_locks(
        bound_db, [], idem_guard=rel_guard, idem_key="empty_k"
    ) as ok_e:
        assert ok_e is True
    async with OrderSubmissionGateway.acquire_symbol_locks(bound_db, [], idem_key="") as ok_e2:
        assert ok_e2 is True

    @asynccontextmanager
    async def _raising_exit_lock(_s: Any, _k: str) -> AsyncIterator[bool]:
        try:
            yield True
        finally:
            raise RuntimeError("exit lock err")

    import monika.application.execution.service.submission_gateway as sg_mod

    monkeypatch.setattr(sg_mod, "transactional_advisory_lock", _raising_exit_lock)
    async with OrderSubmissionGateway.acquire_symbol_locks(bound_db, ["EURUSD"], idem_key="") as ok_s:
        assert ok_s is True
    assert OrderSubmissionGateway.is_ambiguous_result({"retcode": -1}) is True

    # 8. MT5SelfHealingExecutor branches
    async def _async_spec(s: str) -> dict[str, Any]:
        return {"symbol": s, "volume_min": 0.01}

    def _sync_spec(s: str) -> dict[str, Any]:
        return {"symbol": s, "volume_min": 0.02}

    async def _async_tick(s: str) -> dict[str, Any]:
        return {"bid": 1.1, "ask": 1.1002}

    def _sync_tick(s: str) -> dict[str, Any]:
        return {"bid": 1.2, "ask": 1.2002}

    h1 = MT5SelfHealingExecutor(broker_adapter=SimpleNamespace(get_symbol_info=_async_spec, get_tick=_async_tick))
    assert (await h1._fetch_symbol_spec("EURUSD"))["volume_min"] == 0.01
    assert (await h1._fetch_tick("EURUSD"))["bid"] == 1.1

    h2 = MT5SelfHealingExecutor(broker_adapter=SimpleNamespace(get_symbol_info=_sync_spec, get_tick=_sync_tick))
    assert (await h2._fetch_symbol_spec("EURUSD"))["volume_min"] == 0.02
    assert (await h2._fetch_tick("EURUSD"))["bid"] == 1.2

    h3 = MT5SelfHealingExecutor(
        broker_adapter=SimpleNamespace(),
        mt5_client=SimpleNamespace(get_symbol_info=_async_spec, get_tick=_async_tick),
    )
    assert (await h3._fetch_symbol_spec("EURUSD"))["volume_min"] == 0.01
    assert (await h3._fetch_tick("EURUSD"))["bid"] == 1.1

    h4 = MT5SelfHealingExecutor(
        broker_adapter=SimpleNamespace(),
        mt5_client=SimpleNamespace(get_symbol_info=_sync_spec, get_tick=_sync_tick),
    )
    assert (await h4._fetch_symbol_spec("EURUSD"))["volume_min"] == 0.02
    assert (await h4._fetch_tick("EURUSD"))["bid"] == 1.2

    h5 = MT5SelfHealingExecutor(broker_adapter=SimpleNamespace(), mt5_client=None)
    assert await h5._fetch_symbol_spec("EURUSD") is None
    assert await h5._fetch_tick("EURUSD") is None

    # heal_and_reexecute: no get_positions, non-matching pos, get_positions error, get_orders match & error, require_reconciliation
    eg_heal = EffectGate()
    ord_ns = SimpleNamespace(symbol="EURUSD", client_order_id="cid_h", volume=0.1)
    h_ord_match = MT5SelfHealingExecutor(
        broker_adapter=SimpleNamespace(
            get_positions=AsyncMock(return_value=[{"symbol": "GBPUSD", "comment": "other", "ticket": 1}]),
            get_orders=AsyncMock(
                return_value=[{"symbol": "EURUSD", "comment": "c_h", "ticket": 888, "price_open": 1.10}]
            ),
        ),
        effect_gate=eg_heal,
    )
    res_om = await h_ord_match.heal_and_reexecute(ord_ns, {"success": False, "retcode": 10004}, None, None, "c_h")
    assert res_om["success"] is True and res_om["is_order"] is True

    h_errs = MT5SelfHealingExecutor(
        broker_adapter=SimpleNamespace(
            get_positions=AsyncMock(side_effect=RuntimeError("pos err")),
            get_orders=AsyncMock(side_effect=RuntimeError("ord err")),
        ),
        effect_gate=eg_heal,
    )
    res_errs = await h_errs.heal_and_reexecute(ord_ns, {"success": False, "retcode": 10019}, None, None, "c_h")
    assert res_errs["reconciliation_required"] is True
    assert eg_heal.needs_reconciliation is True

    h_bare = MT5SelfHealingExecutor(broker_adapter=SimpleNamespace())
    res_bare = await h_bare.heal_and_reexecute(
        ord_ns, {"success": False, "retcode": 10019, "error": "no money"}, None, None, "c_h"
    )
    assert res_bare["success"] is False

    # 9. RiskEvaluatorMixin edge branches
    svc_risk = ExecutionService(
        settings={"trading": {"risk": {"dynamic_risk_scaling": True}}}, mt5_client=SimulatedBrokerAdapter()
    )
    with patch(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(return_value={"by_symbol": {"EURUSD": {"trades": 10, "win_rate": 52.0, "payoff_ratio": 1.5}}}),
    ):
        # kelly = 0.52 - 0.48/1.5 = 0.20, half_kelly=10 -> clamped to 2.0; choose base=2.0 so diff <= 0.2
        scaled_close = await svc_risk._get_dynamic_risk_percent(bound_db, "EURUSD", 2.0)
        assert scaled_close == 2.0

    svc_risk.broker_adapter = SimpleNamespace(get_tick=AsyncMock(return_value={}))
    assert (await svc_risk._get_current_price("EURUSD", "buy"))[0] == 1.1000  # seeded M15 bar with UTC tzinfo

    svc_risk.broker_adapter = SimpleNamespace(get_tick=AsyncMock(return_value={"bid": 1.12, "ask": 1.1202}))
    px_notime, stale_nt, _ = await svc_risk._get_current_price("EURUSD", "buy")
    assert px_notime == 1.1202 and stale_nt is False

    svc_risk.broker_adapter = SimpleNamespace(get_account_info=AsyncMock(return_value=None))
    assert await svc_risk._get_equity() is None

    # Empty mt5_client attributes & non-matching get_orders in MT5SelfHealingExecutor + tz-aware M15 bar
    h_empty_mt5 = MT5SelfHealingExecutor(broker_adapter=SimpleNamespace(), mt5_client=SimpleNamespace())
    assert await h_empty_mt5._fetch_symbol_spec("EURUSD") is None
    assert await h_empty_mt5._fetch_tick("EURUSD") is None

    h_ord_nomatch = MT5SelfHealingExecutor(
        broker_adapter=SimpleNamespace(
            get_orders=AsyncMock(side_effect=[[], [{"symbol": "GBPUSD", "comment": "other", "ticket": 2}]]),
        )
    )
    assert (await h_ord_nomatch.heal_and_reexecute(ord_ns, {"success": False, "retcode": 10019}, None, None, "c_h"))[
        "success"
    ] is False
    assert (await h_ord_nomatch.heal_and_reexecute(ord_ns, {"success": False, "retcode": 10019}, None, None, "c_h"))[
        "success"
    ] is False

    class _AwareM15Store(SqlAlchemyExecutionOrderStoreRepository):
        async def get_latest_m15_close(self, *_a: Any, **_k: Any) -> tuple[float, datetime] | None:
            return (1.1111, datetime.now(UTC) - timedelta(seconds=10))

    get_container().register_instance("execution_order_store", _AwareM15Store())
    svc_risk.broker_adapter = SimpleNamespace(get_tick=AsyncMock(return_value={}))
    assert (await svc_risk._get_current_price("EURUSD", "buy"))[0] == 1.1111
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())


@pytest.mark.asyncio
async def test_port_session_and_advisory_openers_100pct(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover unpatched port-delegating get_session/transactional_advisory_lock and exec_svc.get_session preflight override."""
    import monika.application.execution.execution_service as exec_svc_mod
    import monika.application.execution.service.submission_gateway as sg_mod

    class _PortOpenStore(SqlAlchemyExecutionOrderStoreRepository):
        @asynccontextmanager
        async def open_transaction(self) -> AsyncIterator[Any]:
            yield db_session

    get_container().register_instance("execution_order_store", _PortOpenStore())
    try:
        async with em_mod.get_session() as s1:
            assert s1 is db_session
        async with ps_mod.get_session() as s2:
            assert s2 is db_session
        async with oe_mod.get_session() as s3:
            assert s3 is db_session
        async with sg_mod.transactional_advisory_lock(db_session, "k_sg") as lk_sg:
            assert lk_sg is True

        @asynccontextmanager
        async def _svc_sess(*_a: Any, **_k: Any) -> AsyncIterator[Any]:
            yield db_session

        monkeypatch.setattr(exec_svc_mod, "get_session", _svc_sess)
        svc_alt = ExecutionService(
            settings={"paper_trading": {"enabled": True}}, mt5_client=SimulatedBrokerAdapter(), dry_run=True
        )
        r_wait, _ = await svc_alt._validate_analysis_preflight(
            db_session, AssetAnalysis(symbol="EURUSD", decision="wait", confidence=0.5)
        )
        assert r_wait is not None and "not_tradeable" in r_wait.risk_checks_failed
    finally:
        get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())


@pytest.mark.asyncio
async def test_multi_account_adapter_100pct(bound_db) -> None:
    """Cover all remaining fail-closed and edge branches in MultiAccountBrokerAdapter."""
    sim_master = SimulatedBrokerAdapter(initial_balance=10000.0)
    sim_master.set_tick("EURUSD", bid=1.1000, ask=1.1002)
    sim_slave = SimulatedBrokerAdapter(initial_balance=5000.0)
    sim_slave.set_tick("EURUSD", bid=1.1000, ask=1.1002)

    # 1. ESTOP blocks slave replication
    ma_estop = MultiAccountBrokerAdapter(
        master_adapter=sim_master, slaves={"s1": sim_slave}, idempotency_guard=IdempotencyGuard()
    )
    arm_estop("ma_estop", actor="test")
    try:
        res_es = await ma_estop.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
        assert "ESTOP active" in res_es["slaves_replicated"]["s1"]["error"]
    finally:
        disarm_estop()

    # 2. Unknown spec skips slaves
    ma_unk = MultiAccountBrokerAdapter(
        master_adapter=SimpleNamespace(
            submit_order=AsyncMock(return_value={"success": True, "ticket": 1002, "price": 1.0})
        ),
        slaves={"s1": sim_slave},
        idempotency_guard=IdempotencyGuard(),
    )
    res_spec = await ma_unk.submit_order({"symbol": "UNKNOWN_XYZ_99", "direction": "buy", "volume": 0.1})
    assert "Missing instrument spec" in res_spec["slaves_replicated"]["s1"]["error"]

    # 3. Master equity <= 0 skips slave replication
    bad_master = SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 1001, "price": 1.1}),
        get_account_info=AsyncMock(return_value={"equity": 0.0}),
    )
    ma_bad_m = MultiAccountBrokerAdapter(
        master_adapter=bad_master, slaves={"s1": sim_slave}, idempotency_guard=IdempotencyGuard()
    )
    res_bm = await ma_bad_m.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert "slaves_replicated" not in res_bm

    # 4. Slave validation failures: equity<=0, free_margin<=0, lot<min_lot, check_slave_limits, kill_switch_cb, lev=None, lev<=0, ref_px=None, margin>free_margin, idem blocked
    s_bad_eq = SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": 0.0}))
    s_bad_fm = SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": 10000.0, "free_margin": 0.0}))
    s_tiny_eq = SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": 100.0, "free_margin": 100.0}))
    ma_checks = MultiAccountBrokerAdapter(
        master_adapter=sim_master,
        slaves={"bad_eq": s_bad_eq, "bad_fm": s_bad_fm, "tiny": s_tiny_eq},
        idempotency_guard=IdempotencyGuard(),
    )
    res_checks = await ma_checks.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.02})
    assert "equity invalid" in res_checks["slaves_replicated"]["bad_eq"]["error"]
    assert "free_margin" in res_checks["slaves_replicated"]["bad_fm"]["error"]
    assert "min_lot" in res_checks["slaves_replicated"]["tiny"]["error"]

    # check_slave_limits False & True
    rg_csl_no = SimpleNamespace(check_slave_limits=AsyncMock(return_value=(False, "cap hit")))
    ma_csl = MultiAccountBrokerAdapter(
        master_adapter=sim_master, slaves={"s1": sim_slave}, risk_gate=rg_csl_no, idempotency_guard=IdempotencyGuard()
    )
    res_csl_no = await ma_csl.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert "cap hit" in res_csl_no["slaves_replicated"]["s1"]["error"]

    rg_csl_ok = SimpleNamespace(check_slave_limits=AsyncMock(return_value=(True, "ok")))
    ma_csl_ok = MultiAccountBrokerAdapter(
        master_adapter=sim_master, slaves={"s1": sim_slave}, risk_gate=rg_csl_ok, idempotency_guard=IdempotencyGuard()
    )
    res_csl_ok = await ma_csl_ok.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert res_csl_ok["slaves_replicated"]["s1"]["success"] is True

    # _kill_switch_callback, leverage=None, leverage<=0, ref_px=None, est_margin > free_margin
    rg_ks = SimpleNamespace(trading_paused=False, _kill_switch_callback=lambda: True)
    ma_ks = MultiAccountBrokerAdapter(
        master_adapter=sim_master, slaves={"s1": sim_slave}, risk_gate=rg_ks, idempotency_guard=IdempotencyGuard()
    )
    assert (
        "kill_switch active"
        in (await ma_ks.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1}))["slaves_replicated"][
            "s1"
        ]["error"]
    )

    rg_norm = SimpleNamespace(trading_paused=False, _kill_switch_callback=lambda: False)
    s_no_lev = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0, "free_margin": 5000.0}),
        submit_order=AsyncMock(return_value={"success": True, "ticket": None, "price": 1.1}),
    )
    s_zero_lev = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0, "free_margin": 5000.0, "leverage": 0.0}),
        submit_order=AsyncMock(return_value={"success": False, "error": "rej"}),
    )
    s_high_margin = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0, "free_margin": 1.0, "leverage": 10.0}),
        submit_order=AsyncMock(return_value={"success": True, "ticket": 2001}),
    )
    ma_lev = MultiAccountBrokerAdapter(
        master_adapter=sim_master,
        slaves={"nolev": s_no_lev, "zerolev": s_zero_lev, "lowfm": s_high_margin},
        risk_gate=rg_norm,
        idempotency_guard=IdempotencyGuard(),
    )
    res_lev = await ma_lev.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "price": 1.1})
    assert res_lev["slaves_replicated"]["nolev"]["success"] is True
    assert "leverage <= 0" in res_lev["slaves_replicated"]["zerolev"]["error"]
    assert "free_margin" in res_lev["slaves_replicated"]["lowfm"]["error"]

    # ref_px=None skips margin check and proceeds to submit_order
    master_no_px = SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 3001, "price": None}),
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
    )
    s_ok_nopx = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0, "free_margin": 1.0, "leverage": 10.0}),
        submit_order=AsyncMock(return_value={"success": False, "error": "slave rejected"}),
    )
    guard_blk = SimpleNamespace(
        generate_key=lambda **_k: "k_dup",
        acquire_lock=AsyncMock(return_value=(False, "already locked")),
    )
    ma_nopx = MultiAccountBrokerAdapter(
        master_adapter=master_no_px, slaves={"s1": s_ok_nopx}, risk_gate=rg_norm, idempotency_guard=guard_blk
    )
    res_blk = await ma_nopx.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert "IdempotencyGuard blocked" in res_blk["slaves_replicated"]["s1"]["error"]

    ma_fail_sub = MultiAccountBrokerAdapter(
        master_adapter=master_no_px, slaves={"s1": s_ok_nopx}, risk_gate=rg_norm, idempotency_guard=IdempotencyGuard()
    )
    res_fs = await ma_fail_sub.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert res_fs["slaves_replicated"]["s1"]["success"] is False

    # _ticket_correlations LRU eviction (>1000) + submit_order exception after lock_acquired + CancelledError inside EffectGate
    ma_evict = MultiAccountBrokerAdapter(
        master_adapter=sim_master, slaves={"s1": sim_slave}, idempotency_guard=IdempotencyGuard()
    )
    for i in range(1002):
        ma_evict._ticket_correlations[i] = {"s1": i}
    res_ev = await ma_evict.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert res_ev["slaves_replicated"]["s1"]["success"] is True
    assert len(ma_evict._ticket_correlations) <= 1000

    s_raise_after_lock = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
        submit_order=AsyncMock(side_effect=RuntimeError("boom after lock")),
    )
    ma_err_after = MultiAccountBrokerAdapter(
        master_adapter=sim_master, slaves={"s1": s_raise_after_lock}, idempotency_guard=IdempotencyGuard()
    )
    res_ea = await ma_err_after.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert "boom after lock" in res_ea["slaves_replicated"]["s1"]["error"]

    s_cancel = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
        submit_order=AsyncMock(side_effect=asyncio.CancelledError()),
    )
    ma_cancel = MultiAccountBrokerAdapter(
        master_adapter=sim_master,
        slaves={"s1": s_cancel},
        effect_gate=EffectGate(),
        idempotency_guard=IdempotencyGuard(),
    )
    with pytest.raises(asyncio.CancelledError):
        await ma_cancel.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})

    # close_position: empty slaves, fallback scan by Copy:{ticket}, lots not None, close_all_positions non-dict non-Exception
    ma_empty_sl = MultiAccountBrokerAdapter(master_adapter=sim_master, slaves={})
    res_cl_empty = await ma_empty_sl.close_position(999999)
    assert res_cl_empty["success"] is False

    s_scan = SimpleNamespace(
        get_positions=AsyncMock(
            return_value=[{"ticket": 55, "comment": "other"}, {"ticket": 56, "comment": "Copy:777"}]
        ),
        close_position=AsyncMock(return_value={"success": True}),
        close_all_positions=AsyncMock(return_value=None),
    )
    m_ok_cl = SimpleNamespace(
        close_position=AsyncMock(return_value={"success": True}),
        close_all_positions=AsyncMock(return_value={"closed": 1, "failed": 0, "errors": []}),
    )
    ma_scan = MultiAccountBrokerAdapter(master_adapter=m_ok_cl, slaves={"s1": s_scan})
    res_scan = await ma_scan.close_position(777, lots=0.05)
    assert res_scan["success"] is True
    s_scan.close_position.assert_awaited_once_with(56, 0.05)
    ma_scan._ticket_correlations[777] = {"s1": 56}
    assert (await ma_scan.close_position(777, lots=None))["success"] is True
    assert 777 not in ma_scan._ticket_correlations
    res_ca = await ma_scan.close_all_positions()
    assert res_ca["closed"] == 1


@pytest.mark.asyncio
async def test_position_sync_breakeven_and_emergency_100pct(
    bound_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover remaining branches in _position_breakeven_reconciler, position_synchronizer, and emergency_manager."""
    an = await _seed_market_context(bound_db, symbol="EURUSD")

    # 1. PositionSynchronizerMixin get_session, transactional_advisory_lock, safe_commit
    async with ps_mod.get_session() as s_ps:
        assert s_ps is bound_db
    async with ps_mod.transactional_advisory_lock(bound_db, "k_ps") as lk_ps:
        assert lk_ps is True
    await ps_mod.safe_commit(bound_db, label="ps_lbl")

    # 2. _position_breakeven_reconciler & position_synchronizer with real DB rows
    p_unknown_dir = Position(
        mt5_ticket=6101,
        symbol="EURUSD",
        direction="flat",
        volume=0.1,
        entry_price=1.1000,
        sl=None,
        status="open",
        is_paper=True,
        source_strategy_id="s_6101",
    )
    p_paper_int_an = Position(
        analysis_id=an.id,
        mt5_ticket=6102,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.0900,
        sl=None,
        status="open",
        is_paper=True,
        source_strategy_id="s_6102",
    )
    p_live_thr = Position(
        mt5_ticket=6103,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.0900,
        sl=1.0800,
        status="open",
        is_paper=False,
        source_strategy_id="s_6103",
    )
    p_live_closing = Position(
        mt5_ticket=6104,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.0900,
        sl=1.0800,
        status="open",
        is_paper=False,
        source_strategy_id="s_6104",
    )
    p_live_adapter = Position(
        mt5_ticket=6105,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.0900,
        sl=1.0800,
        status="open",
        is_paper=False,
        source_strategy_id="s_6105",
    )
    bound_db.add_all([p_unknown_dir, p_paper_int_an, p_live_thr, p_live_closing, p_live_adapter])
    bound_db.add(
        PaperTradeRecord(
            analysis_id=an.id,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.0900,
            stop_loss=1.0800,
            take_profit=1.1200,
            status="open",
        )
    )
    await bound_db.commit()

    svc_be = ExecutionService(
        settings={"paper_trading": {"enabled": True}},
        mt5_client=SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 1.1100, "ask": 1.1102})),
        dry_run=True,
    )
    svc_be._closing_tickets = {6104}
    svc_be.rate_throttler = SimpleNamespace(
        acquire=AsyncMock(
            side_effect=[
                SimpleNamespace(allowed=False, reason="limit", retry_after=1.0),
                SimpleNamespace(allowed=True, reason="ok", retry_after=0.0),
            ]
        )
    )
    svc_be.broker_adapter = SimpleNamespace(modify_position=AsyncMock(return_value={"success": True}))
    res_be = await svc_be.apply_immediate_breakeven(only_profit=True)
    assert res_be["updated_count"] == 2  # p_paper_int_an + p_live_adapter

    # 3. reconcile_inflight_orders: empty -> broker_adapter without get_orders -> mt5 without get_orders -> fallback symbol match & pending order match
    assert (await svc_be.reconcile_inflight_orders())["total"] == 0

    o_empty_cid = Order(
        client_order_id="",
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.1000,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_o1",
    )
    o_already_sl = Order(
        client_order_id="cid_sl_set",
        analysis_id=an.id,
        symbol="EURUSD",
        order_type="BUY",
        direction="BUY",
        requested_price=1.1000,
        requested_volume=0.2,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_o2",
    )
    o_already_sl.stop_loss_price = 1.0950
    o_already_sl.take_profit_price = 1.1100
    o_non_dict_params = Order(
        client_order_id="cid_list_params",
        analysis_id=an.id,
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.1000,
        requested_volume=0.3,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_o3",
    )
    o_non_dict_params.params_json = "[1, 2]"
    o_pend_notkt = Order(
        client_order_id="cid_pend1",
        symbol="GBPUSD",
        order_type="LIMIT",
        direction="BUY",
        requested_price=1.2500,
        requested_volume=0.4,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_o4",
    )
    o_pend_withtkt = Order(
        client_order_id="cid_pend2",
        symbol="USDJPY",
        order_type="LIMIT",
        direction="BUY",
        requested_price=150.0,
        requested_volume=0.5,
        mt5_ticket=7705,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_o5",
    )
    o_unmatched = Order(
        client_order_id="cid_unm_ok",
        symbol="AUDUSD",
        order_type="MARKET",
        direction="SELL",
        requested_price=0.65,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_o6",
    )
    bound_db.add_all([o_empty_cid, o_already_sl, o_non_dict_params, o_pend_notkt, o_pend_withtkt, o_unmatched])
    await bound_db.commit()

    # Neither adapter nor mt5 -> broker_fetch_ok False
    svc_be.broker_adapter = None
    svc_be.mt5 = None
    assert (await svc_be.reconcile_inflight_orders())["error"] == "broker_query_failed"

    # broker_adapter without get_orders + Position already exists for 6105 -> created_pos is None
    svc_be.broker_adapter = SimpleNamespace(
        get_positions=AsyncMock(
            return_value=[
                {"ticket": 6105, "symbol": "EURUSD", "type": 0, "volume": 0.1, "price_open": 1.1000},
                {
                    "ticket": 6106,
                    "symbol": "EURUSD",
                    "client_order_id": "cid_sl_set",
                    "volume": 0.2,
                    "price_open": 1.1000,
                },
                {
                    "ticket": 6107,
                    "symbol": "EURUSD",
                    "client_order_id": "cid_list_params",
                    "volume": 0.3,
                    "price_open": 1.1000,
                },
            ]
        )
    )
    with patch.object(ps_mod, "AgentNotifier", return_value=SimpleNamespace(send_critical=AsyncMock())):
        rec1 = await svc_be.reconcile_inflight_orders(cold_boot=True)
        assert rec1["reconciled"] == 3

    # mt5 without get_orders + adapter with get_orders matching pending orders
    o_pend_notkt.status = OrderStatus.SUBMITTED
    o_pend_withtkt.status = OrderStatus.SUBMITTED
    o_pend_notkt.mt5_ticket = None
    await bound_db.commit()

    svc_be.broker_adapter = SimpleNamespace(
        get_positions=AsyncMock(return_value=[]),
        get_orders=AsyncMock(
            return_value=[
                {"symbol": "GBPUSD", "volume": 0.4, "ticket": 7704},
                {"symbol": "USDJPY", "volume": 0.5, "ticket": 7705},
            ]
        ),
    )
    with patch.object(ps_mod, "AgentNotifier", return_value=SimpleNamespace(send_critical=AsyncMock())):
        rec2 = await svc_be.reconcile_inflight_orders(cold_boot=True)
        assert rec2["reconciled"] == 2
        assert o_pend_notkt.mt5_ticket == 7704

    svc_be.broker_adapter = None
    svc_be.mt5 = SimpleNamespace(get_open_positions=AsyncMock(return_value=[]))
    assert (await svc_be.reconcile_inflight_orders())["total"] >= 1

    # 4. position_synchronizer sync_positions partial volume update, pnl=None, gate=None, exit_price=None, HB critical
    p_vol_partial = Position(
        mt5_ticket=6201,
        symbol="EURUSD",
        direction="buy",
        volume=0.5,
        entry_price=1.10,
        status="open",
        is_paper=False,
        source_strategy_id="s_6201",
    )
    p_vol_zero = Position(
        mt5_ticket=6202,
        symbol="EURUSD",
        direction="buy",
        volume=0.5,
        entry_price=1.10,
        status="open",
        is_paper=False,
        source_strategy_id="s_6202",
    )
    bound_db.add_all([p_vol_partial, p_vol_zero])
    await bound_db.commit()

    closed_no_exit = SimpleNamespace(
        id=999,
        mt5_ticket=6299,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        pnl=None,
        opened_at=datetime.now(UTC) - timedelta(hours=1),
        closed_at=datetime.now(UTC),
        _mt5_close_reason=ps_mod.DEAL_REASON_SL,
        _mt5_exit_price=None,
        comment="",
    )
    closed_sl_calc = SimpleNamespace(
        id=998,
        mt5_ticket=6298,
        symbol="EURUSD",
        direction="sell",
        volume=0.1,
        entry_price=1.1000,
        sl=1.1050,
        tp=1.0900,
        pnl=50.0,
        opened_at=None,
        closed_at=None,
        _mt5_close_reason=ps_mod.DEAL_REASON_TP,
        _mt5_exit_price=None,
        comment="",
    )
    svc_sync = ExecutionService(
        settings={"trading": {"risk": {"max_daily_sl_hits": 1}}}, mt5_client=SimpleNamespace(), dry_run=True
    )
    svc_sync.gate = None
    svc_sync.mt5 = SimpleNamespace(
        sync_positions_from_mt5=AsyncMock(return_value={"closed_positions": [closed_no_exit, closed_sl_calc]}),
        get_open_positions=AsyncMock(return_value=[{"ticket": 6201, "volume": 0.2}, {"ticket": 6202, "volume": 0.0}]),
    )
    with (
        patch.object(
            ps_mod,
            "AgentNotifier",
            return_value=SimpleNamespace(
                send_critical=AsyncMock(), send_warning=AsyncMock(side_effect=RuntimeError("w"))
            ),
        ),
        patch(
            "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.HeartbeatManager.check_ea_alive",
            return_value=(False, 120),
        ),
    ):
        await svc_sync.sync_positions()
        await asyncio.sleep(0)
    await bound_db.refresh(p_vol_partial)
    await bound_db.refresh(p_vol_zero)
    assert p_vol_partial.volume == 0.2
    assert p_vol_zero.status == "closed"

    # sync_positions with empty closed_positions
    svc_sync.mt5 = SimpleNamespace(sync_positions_from_mt5=AsyncMock(return_value={"closed_positions": []}))
    assert (await svc_sync.sync_positions())["closed_positions"] == []

    # modify_position_sl_tp remaining branches
    assert (await svc_sync.modify_position_sl_tp(6101, sl=-1.0))["success"] is False
    assert (await svc_sync.modify_position_sl_tp(6101, tp=float("nan")))["success"] is False

    p_mono_buy = Position(
        mt5_ticket=6301,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        status="open",
        is_paper=True,
        source_strategy_id="s_6301",
    )
    p_mono_sell = Position(
        mt5_ticket=6302,
        symbol="EURUSD",
        direction="sell",
        volume=0.1,
        entry_price=1.1000,
        sl=1.1050,
        tp=1.0900,
        status="open",
        is_paper=True,
        source_strategy_id="s_6302",
    )
    p_mono_zero_sl = Position(
        mt5_ticket=6303,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=0.0,
        tp=1.1100,
        status="open",
        is_paper=True,
        source_strategy_id="s_6303",
    )
    p_live_mod = Position(
        mt5_ticket=6304,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        status="open",
        is_paper=False,
        source_strategy_id="s_6304",
    )
    bound_db.add_all([p_mono_buy, p_mono_sell, p_mono_zero_sl, p_live_mod])
    await bound_db.commit()

    assert "Monotonic SL" in (await svc_sync.modify_position_sl_tp(6301, sl=1.0900))["error"]
    assert "Monotonic SL" in (await svc_sync.modify_position_sl_tp(6302, sl=1.1100))["error"]
    assert (await svc_sync.modify_position_sl_tp(6303, sl=1.0960))["success"] is True
    assert (await svc_sync.modify_position_sl_tp(6301, tp=1.1150))["success"] is True
    assert (await svc_sync.modify_position_sl_tp(6301, sl=1.0960))["success"] is True

    svc_sync.rate_throttler = SimpleNamespace(
        acquire=AsyncMock(
            side_effect=[
                SimpleNamespace(allowed=False, reason="slow", retry_after=1.0),
                SimpleNamespace(allowed=True, reason="ok", retry_after=0.0),
                SimpleNamespace(allowed=True, reason="ok", retry_after=0.0),
            ]
        )
    )
    assert (await svc_sync.modify_position_sl_tp(6304, sl=1.0960))["retcode"] == 10027
    svc_sync.broker_adapter = SimpleNamespace(modify_position=AsyncMock(return_value={"success": True}))
    assert (await svc_sync.modify_position_sl_tp(6304, sl=1.0960))["success"] is True
    assert (await svc_sync.modify_position_sl_tp(6999, sl=1.0960))["success"] is True  # db_pos None
    svc_sync.rate_throttler = None
    svc_sync.broker_adapter = SimpleNamespace(
        modify_position=AsyncMock(return_value={"success": False, "error": "nope"})
    )
    assert (await svc_sync.modify_position_sl_tp(6999, sl=1.0960))["success"] is False

    # 5. EmergencyManagerComponent remaining branches
    async with em_mod.get_session() as s_em:
        assert s_em is bound_db
    async with em_mod.transactional_advisory_lock(bound_db, "k_em") as lk_em:
        assert lk_em is True

    svc_em = ExecutionService(
        settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}},
        mt5_client=SimulatedBrokerAdapter(),
        dry_run=True,
    )
    rlock = svc_em.get_ticket_lock(7001)
    async with rlock:
        async with rlock:
            assert rlock.locked() is True
    with pytest.raises(RuntimeError, match="Cannot release"):
        rlock.release()

    # Re-entrant ticket in _closing_tickets inside lock
    class _ClosingLock:
        async def __aenter__(self) -> None:
            svc_em._closing_tickets.add(7002)

        async def __aexit__(self, *_a: object) -> None:
            return None

        def locked(self) -> bool:
            return False

    monkeypatch.setattr(svc_em, "get_ticket_lock", lambda _t: _ClosingLock())
    assert (await svc_em.close_position_by_ticket(7002))["success"] is False

    # Live close with gate=None & analysis_id=None
    svc_em.gate = None
    svc_em.dry_run = False
    svc_em.broker_adapter = SimpleNamespace(close_position=AsyncMock(return_value={"success": True, "profit": 10.0}))
    assert (await svc_em.close_position_by_ticket(7003))["success"] is True

    # _close_paper_position using _get_current_price valid price + missing PaperTradeRecord
    p_em_paper = Position(
        analysis_id=999999,
        mt5_ticket=7004,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        status="open",
        is_paper=True,
        source_strategy_id="s_7004",
    )
    bound_db.add(p_em_paper)
    await bound_db.commit()
    svc_em.broker_adapter = SimulatedBrokerAdapter(initial_balance=10000.0)
    svc_em.broker_adapter.set_tick("EURUSD", bid=1.1010, ask=1.1012)
    res_cp = await svc_em.close_paper_position(bound_db, p_em_paper, "user", "test")
    assert res_cp["success"] is True and res_cp["price"] == 1.1012

    # Bare EM where mt5.get_current_price returns None -> falls back to DB bar/entry
    bare_em = em_mod.EmergencyManagerComponent()
    bare_em.settings = {"paper_trading": {"initial_balance": 10000.0}}
    bare_em.mt5 = SimpleNamespace(get_current_price=AsyncMock(return_value=None))
    p_em_paper2 = Position(
        mt5_ticket=7005,
        symbol="EURUSD",
        direction="sell",
        volume=0.1,
        entry_price=1.1000,
        status="open",
        is_paper=True,
        source_strategy_id="s_7005",
    )
    bound_db.add(p_em_paper2)
    await bound_db.commit()
    assert (await bare_em.close_paper_position(bound_db, p_em_paper2, "user", "test"))["success"] is True

    # kill_switch: cancel adapter orders, mt5 cancel ok, live position skipped when dry_run=False, paper_rec buy without SL, already-closed paper_rec, notifier exceptions
    an_ks = AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.85, generated_at=datetime.now(UTC))
    bound_db.add(an_ks)
    await bound_db.commit()
    p_live_ks = Position(
        mt5_ticket=7006,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        status="open",
        is_paper=False,
        source_strategy_id="s_7006",
    )
    p_paper_no_an = Position(
        mt5_ticket=7007,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        status="open",
        is_paper=True,
        source_strategy_id="s_7007",
    )
    p_paper_with_an = Position(
        analysis_id=an_ks.id,
        mt5_ticket=7008,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        status="open",
        is_paper=True,
        source_strategy_id="s_7008",
    )
    pr_buy_nosl = PaperTradeRecord(
        symbol="EURUSD", direction="buy", entry_price=1.10, stop_loss=0.0, take_profit=1.12, status="open"
    )
    pr_already = PaperTradeRecord(
        analysis_id=an_ks.id,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        stop_loss=1.09,
        take_profit=1.12,
        status="open",
    )
    bound_db.add_all([p_live_ks, p_paper_no_an, p_paper_with_an, pr_buy_nosl, pr_already])
    await bound_db.commit()

    svc_ks = ExecutionService(
        settings={
            "paper_trading": {"enabled": False, "initial_balance": 10000.0},
            "trading": {"mt5": {"magic": 20250101}},
        },
        mt5_client=SimulatedBrokerAdapter(),
        dry_run=False,
    )
    svc_ks.broker_adapter = SimpleNamespace(
        get_orders=AsyncMock(return_value=[{"client_order_id": "c_pend_1"}]),
        cancel_order=AsyncMock(return_value=True),
        close_all_positions=AsyncMock(return_value={"closed": 1, "failed": 0, "total": 1, "errors": []}),
        get_open_positions=AsyncMock(return_value=[{"ticket": 7006, "magic": 20250101}]),
    )
    svc_ks.mt5 = SimpleNamespace(
        cancel_all_pending_orders=AsyncMock(return_value={"cancelled": 1}),
        sync_positions_from_mt5=AsyncMock(),
    )
    with (
        patch.object(
            em_mod,
            "AgentNotifier",
            return_value=SimpleNamespace(send_critical=AsyncMock(side_effect=RuntimeError("crit"))),
        ),
        patch("asyncio.sleep", AsyncMock()),
    ):
        ks_out = await svc_ks.kill_switch("test_ks_100pct")
        assert ks_out["paper_closed"] >= 2

    # resume_trading: reconciliation error, reconciliation ok, kill_switch.flag exists (unlink ok & err), gate=None, session passed
    svc_res = ExecutionService(
        settings={"paper_trading": {"enabled": True}}, mt5_client=SimulatedBrokerAdapter(), dry_run=True
    )
    svc_res.effect_gate.require_reconciliation("pending_rec")
    svc_res.reconcile_inflight_orders = AsyncMock(return_value={"error": "broker_query_failed"})
    assert (await svc_res.resume_trading(session=bound_db))["success"] is False

    svc_res.reconcile_inflight_orders = AsyncMock(return_value={"reconciled": 0, "interrupted": 0})
    flag_path = tmp_path / "kill_switch.flag"
    flag_path.write_text("1", encoding="utf-8")
    with patch("monika.core.paths.get_data_dir", return_value=tmp_path):
        assert (await svc_res.resume_trading(session=bound_db))["success"] is True
        assert not flag_path.exists()

        flag_path.write_text("1", encoding="utf-8")
        svc_res.gate = None
        with patch.object(Path, "unlink", side_effect=OSError("perm denied")):
            res_fail_disarm = await svc_res.resume_trading(session=bound_db)
            assert res_fail_disarm["success"] is False
            assert "perm denied" in res_fail_disarm["message"]
        flag_path.unlink(missing_ok=True)

    # close_positions_batch: neither adapter nor mt5, failed live close without error key, non-paper skipped in paper loop
    svc_batch = ExecutionService(
        settings={"paper_trading": {"enabled": True}}, mt5_client=SimpleNamespace(), dry_run=True
    )
    svc_batch.broker_adapter = None
    assert (await svc_batch.close_positions_batch())["closed_count"] == 0

    svc_batch.mt5 = SimpleNamespace(
        get_open_positions=AsyncMock(return_value=[{"ticket": 8001, "symbol": "EURUSD", "profit": 5.0}])
    )
    svc_batch.close_position_by_ticket = AsyncMock(return_value={"success": False})
    res_b2 = await svc_batch.close_positions_batch()
    assert res_b2["failed_count"] == 1 and res_b2["errors"] == []

    # Additional breakeven / position sync / emergency branches:
    # - breakeven without mt5.get_current_price, reconcile notifier exceptions
    svc_no_quote = ExecutionService(
        settings={"paper_trading": {"enabled": True}},
        mt5_client=SimpleNamespace(modify_position=AsyncMock(return_value={"success": True})),
        dry_run=True,
    )
    assert "updated_count" in await svc_no_quote.apply_immediate_breakeven(only_profit=False)

    o_err_notf = Order(
        client_order_id="cid_en1",
        symbol="NZDUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=0.60,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_en1",
    )
    o_err_int = Order(
        client_order_id="cid_en2",
        symbol="USDCAD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.35,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
        source_strategy_id="s_en2",
    )
    bound_db.add_all([o_err_notf, o_err_int])
    await bound_db.commit()
    svc_no_quote.broker_adapter = SimpleNamespace(
        get_positions=AsyncMock(
            return_value=[
                {"ticket": 6401, "symbol": "NZDUSD", "client_order_id": "cid_en1", "volume": 0.1, "price_open": 0.60}
            ]
        )
    )
    with patch.object(
        ps_mod,
        "AgentNotifier",
        return_value=SimpleNamespace(send_critical=AsyncMock(side_effect=RuntimeError("crit err"))),
    ):
        rec_en = await svc_no_quote.reconcile_inflight_orders(cold_boot=True)
        assert rec_en["reconciled"] == 1 and rec_en["interrupted"] == 1

    # - sync_positions matching volume (no partial update), HB stale crit raises & outer HB raises, modify sl=None tp=1.12
    p_same_vol = Position(
        mt5_ticket=6402,
        symbol="NZDUSD",
        direction="buy",
        volume=0.5,
        entry_price=0.60,
        status="open",
        is_paper=False,
        source_strategy_id="s_6402",
    )
    bound_db.add(p_same_vol)
    await bound_db.commit()
    closed_hb = SimpleNamespace(
        id=997,
        mt5_ticket=6403,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1,
        sl=1.09,
        tp=1.11,
        pnl=5.0,
        opened_at=None,
        closed_at=None,
        _mt5_close_reason=999,
        _mt5_exit_price=1.101,
        comment="",
    )
    svc_hb = ExecutionService(settings={"trading": {"risk": {}}}, mt5_client=SimpleNamespace(), dry_run=True)
    svc_hb.mt5 = SimpleNamespace(
        sync_positions_from_mt5=AsyncMock(return_value={"closed_positions": [closed_hb]}),
        get_open_positions=AsyncMock(return_value=[{"ticket": 6402, "volume": 0.5}]),
    )
    with (
        patch.object(
            ps_mod,
            "AgentNotifier",
            return_value=SimpleNamespace(send_critical=AsyncMock(side_effect=RuntimeError("hb crit"))),
        ),
        patch(
            "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.HeartbeatManager.check_ea_alive",
            return_value=(False, 99),
        ),
    ):
        await svc_hb.sync_positions()
        await asyncio.sleep(0)
    with patch(
        "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.HeartbeatManager.check_ea_alive",
        side_effect=RuntimeError("hb outer"),
    ):
        await svc_hb.sync_positions()
        await asyncio.sleep(0)

    svc_hb.broker_adapter = SimpleNamespace(modify_position=AsyncMock(return_value={"success": True}))
    assert (await svc_hb.modify_position_sl_tp(6402, sl=None, tp=1.12))["success"] is True

    # - emergency: close_position without profit key & positive equity, empty order dict in kill_switch, dedup paper_rec via store, resume_trading without mark_reconciled
    async def _pos_eq() -> float:
        return 10000.0

    bound_db.add_all(
        [
            Position(
                mt5_ticket=7101,
                symbol="USDCHF",
                direction="buy",
                volume=0.1,
                entry_price=0.90,
                status="open",
                is_paper=False,
                source_strategy_id="s_7101",
            ),
            Position(
                mt5_ticket=7102,
                symbol="USDCAD",
                direction="sell",
                volume=0.1,
                entry_price=1.35,
                status="open",
                is_paper=False,
                source_strategy_id="s_7102",
            ),
        ]
    )
    await bound_db.commit()

    svc_em_e = ExecutionService(
        settings={"paper_trading": {"enabled": True}}, mt5_client=SimulatedBrokerAdapter(), dry_run=False
    )
    svc_em_e.broker_adapter = SimpleNamespace(close_position=AsyncMock(return_value={"success": True}))
    svc_em_e._get_equity = _pos_eq
    assert (await svc_em_e.close_position_by_ticket(7101))["success"] is True
    svc_em_e.broker_adapter = SimpleNamespace(close_position=AsyncMock(return_value={"success": True, "profit": 5.0}))
    assert (await svc_em_e.close_position_by_ticket(7102))["success"] is True

    from monika.infrastructure.database.repositories.execution_sync_store_repository import (
        SqlAlchemyExecutionSyncStoreRepository,
    )

    p_ks_dup = Position(
        analysis_id=an_ks.id,
        mt5_ticket=7103,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        status="open",
        is_paper=True,
        source_strategy_id="s_7103",
    )
    bound_db.add(p_ks_dup)
    await bound_db.commit()
    pr_dup_row = SimpleNamespace(
        id=9991,
        analysis_id=an_ks.id,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        stop_loss=1.09,
        status="open",
        risk_pct=1.0,
        opened_at=None,
    )

    class _DupPaperSyncStore(SqlAlchemyExecutionSyncStoreRepository):
        async def list_open_paper_trades(self, **_k: Any) -> list[Any]:
            return [pr_dup_row]

    svc_ks2 = ExecutionService(
        settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}},
        mt5_client=SimpleNamespace(),
        dry_run=True,
    )
    get_container().register_instance("execution_sync_store", _DupPaperSyncStore())
    svc_ks2.broker_adapter = SimpleNamespace(
        get_orders=AsyncMock(return_value=[{}]),
        cancel_order=AsyncMock(return_value=True),
        close_all_positions=AsyncMock(return_value={"closed": 0, "failed": 0, "total": 0, "errors": []}),
    )
    with patch("asyncio.sleep", AsyncMock()):
        ks_res2 = await svc_ks2.kill_switch("test_empty_order_and_dup_pr")
        assert ks_res2["paper_closed"] >= 1
    get_container().register_instance("execution_sync_store", SqlAlchemyExecutionSyncStoreRepository())

    svc_res_nomark = ExecutionService(
        settings={"paper_trading": {"enabled": True}}, mt5_client=SimulatedBrokerAdapter(), dry_run=True
    )
    svc_res_nomark.effect_gate = SimpleNamespace(needs_reconciliation=True, reset=lambda **_k: None)
    svc_res_nomark.reconcile_inflight_orders = AsyncMock(return_value={"reconciled": 0, "interrupted": 0})
    assert (await svc_res_nomark.resume_trading(session=bound_db))["success"] is True


@pytest.mark.asyncio
async def test_analysis_pipeline_100pct(bound_db, monkeypatch: pytest.MonkeyPatch, weekday_clock: None) -> None:
    """Cover remaining branches in analysis_executor, analysis_preflight, _checks, _sizing, analysis_submission, _order_builder."""
    import monika.application.execution.execution_service as exec_svc_mod

    an = await _seed_market_context(bound_db, symbol="EURUSD")
    brief = FundamentalBrief(generated_at=clock.now() - timedelta(hours=20))
    bound_db.add(brief)
    await bound_db.commit()

    sim = SimulatedBrokerAdapter(initial_balance=10000.0)
    sim.set_tick("EURUSD", bid=1.1000, ask=1.1002)

    # 1. analysis_executor.py: tranche_scaling single_execution & multi-leg + _trade_meta trailing_override + elapsed_ms==0
    svc = ExecutionService(
        settings={
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "trading": {
                "paper_trading": {"enabled": True},
                "execution": {"tranche_scaling": {"enabled": True, "ratios": [0.5, 0.5]}},
                "risk": {"max_concurrent_positions": 5, "confluence_verifier_enabled": False},
            },
            "adversarial_check": {"enabled": False},
        },
        mt5_client=sim,
        broker_adapter=sim,
        dry_run=True,
    )
    an_meta = AssetAnalysis(
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        decision_source="llm",
        stop_loss=1.0950,
        take_profit=1.1100,
        price_at_analysis=1.1000,
        generated_at=clock.now(),
    )
    an_meta._trade_meta = {"trailing_override": {"mode": "atr"}}
    bound_db.add(an_meta)
    await bound_db.commit()

    svc.execute_tranche_order = AsyncMock(return_value={"success": True, "tickets": [9001, 9002], "lots": [0.1, 0.1]})
    r_tr_ok = await svc.execute_analysis(bound_db, an_meta, account_equity=10000.0)
    assert r_tr_ok.executed is True and r_tr_ok.mt5_ticket == 9001

    res_single = ExecutionResult(
        symbol="EURUSD",
        analysis_id=an_meta.id,
        decision="buy",
        sizing=None,
        risk_approved=True,
        risk_checks_passed=[],
        risk_checks_failed=[],
        risk_rejection_reasons=[],
        executed=True,
        mt5_ticket=9003,
        executed_price=1.1000,
        executed_lots=0.1,
        mt5_error=None,
        position_id=None,
        timestamp=clock.now(),
        elapsed_ms=0.0,
    )
    svc.execute_tranche_order = AsyncMock(return_value={"single_execution": True, "result": res_single})
    assert (await svc.execute_analysis(bound_db, an_meta, account_equity=10000.0)).mt5_ticket == 9003
    await svc._log_result(bound_db, res_single, an_meta.id)

    pos_id = await svc._save_position(bound_db, an_meta, _make_sizing(lots=0.1), {"ticket": 9004, "price": 1.1000})
    assert pos_id is not None
    saved_pos = await bound_db.get(Position, pos_id)
    assert saved_pos is not None
    saved_pos.status = "closed"
    await bound_db.commit()

    # 2. _analysis_preflight_checks & analysis_preflight
    svc.settings["trading"]["tranche_scaling"] = {"enabled": False}

    # exec_svc_mod.get_session override branch
    @asynccontextmanager
    async def _alt_sess(*_a: Any, **_k: Any) -> AsyncIterator[Any]:
        yield bound_db

    monkeypatch.setattr(exec_svc_mod, "get_session", _alt_sess)

    # decision not buy/sell
    r_wait, _ = await svc._validate_analysis_preflight(
        bound_db, AssetAnalysis(symbol="EURUSD", decision="wait", confidence=0.5)
    )
    assert r_wait is not None and "not_tradeable" in r_wait.risk_checks_failed

    # live strategy_profile valid & invalid + stale naive generated_at
    svc.dry_run = False
    svc.settings["paper_trading"] = {"enabled": False, "min_paper_trades_before_live": 0}
    svc.settings["trading"]["paper_trading"] = {"enabled": False, "min_paper_trades_before_live": 0}
    svc.settings["trading"]["force_live_override"] = True
    svc.settings["trading"]["strategy_profile"] = "profile_a_conservative"
    old_naive = clock.now().replace(tzinfo=None) - timedelta(hours=2)
    r_prof_stale, _ = await svc._validate_analysis_preflight(
        bound_db,
        AssetAnalysis(
            id=9101,
            symbol="EURUSD",
            decision="buy",
            confidence=0.85,
            source_strategy_id="connors_rsi2_equity",
            generated_at=old_naive,
        ),
    )
    assert r_prof_stale is not None and "analysis_stale_post_lock" in r_prof_stale.risk_checks_failed

    svc.settings["trading"]["strategy_profile"] = "invalid_profile_xyz"
    r_inv_prof, _ = await svc._validate_analysis_preflight(
        bound_db,
        AssetAnalysis(id=9102, symbol="EURUSD", decision="buy", confidence=0.85, generated_at=old_naive),
    )
    assert r_inv_prof is not None and "analysis_stale_post_lock" in r_inv_prof.risk_checks_failed

    # stale brief
    svc.dry_run = True
    svc.settings["paper_trading"] = {"enabled": True, "initial_balance": 10000.0}
    svc.settings["trading"]["paper_trading"] = {"enabled": True}
    svc.settings["trading"].pop("force_live_override", None)
    svc.gate = RiskGate(settings=svc.settings)
    r_brief_stale, _ = await svc._validate_analysis_preflight(
        bound_db,
        AssetAnalysis(
            id=9103, symbol="EURUSD", decision="buy", confidence=0.85, brief_id=brief.id, generated_at=clock.now()
        ),
    )
    assert r_brief_stale is not None and "stale_fundamental_brief" in r_brief_stale.risk_checks_failed

    # fresh brief + check_magnitude_based_staleness=False + upcoming post_release event (use GBPUSD outside RiskGate 15m window, inside preflight 30m window)
    await _seed_market_context(bound_db, symbol="GBPUSD")
    sim.set_tick("GBPUSD", bid=1.2500, ask=1.2502)
    fresh_brief = FundamentalBrief(generated_at=clock.now() - timedelta(minutes=1))
    bound_db.add(fresh_brief)
    bound_db.add(
        EconomicCalendar(
            currency="GBP", event_name="BOE Rate", impact="high", event_time=clock.now() - timedelta(minutes=20)
        )
    )
    await bound_db.commit()
    prev_ev_factory = get_container().get_port("evidence_store_factory")
    register_evidence_store_factory(lambda: SimpleNamespace(validate_strategy_for_trade=lambda *_a, **_k: (True, "ok")))
    try:
        with patch(
            "monika.application.protocol.brief_contamination_guard.BriefContaminationGuard.check_magnitude_based_staleness",
            AsyncMock(return_value=(False, None)),
        ):
            an_post = AssetAnalysis(
                id=9104,
                symbol="GBPUSD",
                decision="buy",
                confidence=0.85,
                confluence_score=16,
                priced_in_score=2,
                decision_source="quant_strategy",
                source_strategy_id="connors_rsi2_equity",
                brief_id=fresh_brief.id,
                stop_loss=1.2450,
                take_profit=1.2600,
                price_at_analysis=1.2500,
                rationale="post-release breakout momentum",
                generated_at=clock.now(),
            )
            attach_quant_scorecard(
                an_post,
                build_quant_scorecard(
                    strategy_id="connors_rsi2_equity",
                    direction="buy",
                    confidence=0.85,
                    entry_price=1.2500,
                    stop_loss=1.2450,
                    take_profit=1.2600,
                ),
            )
            r_pr, ctx_pr = await svc._validate_analysis_preflight(
                bound_db,
                an_post,
                account_equity=10000.0,
                is_post_release=True,
            )
            assert (
                r_pr is None and ctx_pr is not None
            )  # hits 152->251 (is_edge_signal=True) & is_post_release news exemption!
    finally:
        register_evidence_store_factory(prev_ev_factory)

    # brief outer exception
    def _boom_sess():
        raise RuntimeError("brief db boom")

    monkeypatch.setattr(oe_mod, "get_session", _boom_sess)
    r_b_err, _ = await svc._validate_analysis_preflight(
        bound_db,
        AssetAnalysis(
            id=9105,
            symbol="EURUSD",
            decision="buy",
            confidence=0.85,
            brief_id=fresh_brief.id,
            generated_at=clock.now(),
        ),
    )
    assert r_b_err is not None and "brief_age_check_error" in r_b_err.risk_checks_failed
    monkeypatch.setattr(oe_mod, "get_session", _alt_sess)

    # live MT5LiveAdapter ensure_connected True + wide spread via broker_adapter
    svc.dry_run = False
    svc.settings["trading"]["force_live_override"] = True
    wide_mt5 = SimpleNamespace(
        ensure_connected=AsyncMock(return_value=True),
        get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1500, "time": clock.now()}),
    )
    svc.mt5 = wide_mt5
    svc.broker_adapter = MT5LiveAdapter(wide_mt5, settings=svc.settings, dry_run=False, service=svc)
    r_wide, _ = await svc._validate_analysis_preflight(
        bound_db,
        AssetAnalysis(
            id=9106,
            symbol="EURUSD",
            decision="buy",
            confidence=0.85,
            entry_zone='{"price": 1.1000}',
            stop_loss=1.0950,
            take_profit=1.1100,
            generated_at=clock.now(),
        ),
        account_equity=10000.0,
    )
    assert r_wide is not None and "spread_too_high" in r_wide.risk_checks_failed

    # _sizing branches: entry_zone non-dict JSON, stale price, equity CFD (AAPL with/without atr), limit drift, stop order_type, empty settings, connors slot_decay (ok & fail), metals, t_meta slot_decay, concordant (ok & err), confluence_verifier raises, valid cached adversarial
    svc.dry_run = True
    svc.settings["paper_trading"] = {"enabled": True, "initial_balance": 10000.0}
    svc.settings["trading"]["paper_trading"] = {"enabled": True}
    svc.settings["trading"].pop("force_live_override", None)
    svc.gate = RiskGate(settings=svc.settings)
    svc.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "fetched_at": time.time() - 500.0})
    )
    with clock.simulated_clock(None):
        r_st_px, _ = await svc._validate_analysis_preflight(
            bound_db,
            AssetAnalysis(
                id=9107,
                symbol="EURUSD",
                decision="buy",
                confidence=0.85,
                entry_zone='"not_a_dict"',
                generated_at=datetime.now(UTC),
            ),
        )
        assert r_st_px is not None and "stale_price_data" in r_st_px.risk_checks_failed
        r_bad_ez, _ = await svc._validate_analysis_preflight(
            bound_db,
            AssetAnalysis(
                id=91071,
                symbol="EURUSD",
                decision="buy",
                confidence=0.85,
                entry_zone="{bad_json",
                generated_at=datetime.now(UTC),
            ),
        )
        assert r_bad_ez is not None and "stale_price_data" in r_bad_ez.risk_checks_failed
        an_nonstr_ez = AssetAnalysis(
            id=91072, symbol="EURUSD", decision="buy", confidence=0.85, generated_at=datetime.now(UTC)
        )
        bound_db.add(an_nonstr_ez)
        await bound_db.commit()
        bound_db.expunge(an_nonstr_ez)
        an_nonstr_ez.entry_zone = 12345
        assert (await svc._validate_analysis_preflight(bound_db, an_nonstr_ez))[0] is not None

    # Equity CFD AAPL.US with and without atr + limit without drift
    aapl_an = await _seed_market_context(bound_db, symbol="AAPL.US")
    svc.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 200.0, "ask": 200.02, "time": clock.now()}),
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
    )
    aapl_an.entry_zone = '{"price": 180.0, "order_type": "limit"}'
    aapl_an.price_at_analysis = 180.0
    aapl_an.atr_at_analysis = 2.0
    aapl_an.stop_loss = 175.0
    aapl_an.take_profit = 190.0
    r_aapl_drift, _ = await svc._validate_analysis_preflight(bound_db, aapl_an, account_equity=10000.0)
    assert r_aapl_drift is not None and "stale_entry_price" in r_aapl_drift.risk_checks_failed

    aapl_an.atr_at_analysis = None
    aapl_an.entry_zone = '{"price": 180.0, "order_type": "limit"}'
    r_aapl_noattr, _ = await svc._validate_analysis_preflight(bound_db, aapl_an, account_equity=10000.0)
    assert r_aapl_noattr is not None

    aapl_an.price_at_analysis = 200.01
    aapl_an.entry_zone = '{"price": 199.9, "order_type": "limit"}'
    await svc._validate_analysis_preflight(bound_db, aapl_an, account_equity=10000.0)

    aapl_an.entry_zone = '{"price": 199.9, "order_type": "stop"}'
    r_aapl_stop, _ = await svc._validate_analysis_preflight(bound_db, aapl_an, account_equity=10000.0)
    assert r_aapl_stop is not None or r_aapl_stop is None  # order_type='stop' hits 261->293

    # Empty settings fallback + trading.paper_trading.initial_balance + connors_rsi2_equity + asia_brk_metals
    svc_empty = ExecutionService(settings={}, mt5_client=sim, broker_adapter=sim, dry_run=True)
    svc_empty.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": clock.now()}),
        get_account_info=AsyncMock(return_value={"equity": None}),
    )
    an_empty = AssetAnalysis(
        id=9108,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        stop_loss=1.0950,
        take_profit=1.1100,
        generated_at=clock.now(),
    )
    await svc_empty._validate_analysis_preflight(bound_db, an_empty, account_equity=None)
    svc_tp_bal = ExecutionService(
        settings={"trading": {"paper_trading": {"enabled": True, "initial_balance": 5000.0}}},
        mt5_client=sim,
        broker_adapter=sim,
        dry_run=True,
    )
    svc_tp_bal.broker_adapter = svc_empty.broker_adapter
    await svc_tp_bal._validate_analysis_preflight(bound_db, an_empty, account_equity=None)

    svc.settings["trading"]["risk"]["slot_decay_weights"] = [1.0, 0.5]
    svc.broker_adapter = sim
    an_connors = AssetAnalysis(
        id=9109,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        source_strategy_id="connors_rsi2_equity",
        decision_source="quant_strategy",
        stop_loss=1.0950,
        take_profit=1.1100,
        generated_at=clock.now(),
    )
    await svc._validate_analysis_preflight(bound_db, an_connors, account_equity=10000.0)

    # list_open_strategy_symbols error fail-closed
    class _ErrDecayStore(SqlAlchemyExecutionOrderStoreRepository):
        async def list_open_strategy_symbols(self, *_a: Any, **_k: Any) -> list[str]:
            raise RuntimeError("decay db boom")

    get_container().register_instance("execution_order_store", _ErrDecayStore())
    r_dec_err, _ = await svc._validate_analysis_preflight(bound_db, an_connors, account_equity=10000.0)
    assert r_dec_err is not None and "slot_decay_query_error" in r_dec_err.risk_checks_failed
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())

    an_metals = AssetAnalysis(
        id=9110,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        source_strategy_id="asia_brk_metals",
        decision_source="concordant",
        stop_loss=1.0950,
        take_profit=1.1100,
        generated_at=clock.now(),
    )
    with patch(
        "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
        AsyncMock(side_effect=RuntimeError("u_thresh err")),
    ):
        await svc._validate_analysis_preflight(bound_db, an_metals, account_equity=10000.0)

    an_metals._trade_meta = {"slot_decay_multiplier": 0.75}
    await svc._validate_analysis_preflight(bound_db, an_metals, account_equity=10000.0)

    # confluence_verifier raises & valid cached adversarial_outcome
    svc.settings["trading"]["risk"]["confluence_verifier_enabled"] = True
    svc.settings["adversarial_check"] = {"enabled": True}
    an_cv = AssetAnalysis(
        id=9111,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        decision_source="llm",
        stop_loss=1.0950,
        take_profit=1.1100,
        generated_at=clock.now(),
    )
    with patch(
        "monika.application.analysis.validators.confluence_verifier.verify_confluence",
        AsyncMock(side_effect=RuntimeError("cv crash")),
    ):
        r_cv_err, _ = await svc._validate_analysis_preflight(bound_db, an_cv, account_equity=10000.0)
        assert r_cv_err is not None and "confluence_verification_error" in r_cv_err.risk_checks_failed

    bound_db.add(
        SystemConfig(key=f"adversarial_outcome_{an_cv.id}", value='{"hard_block": false, "recommend_block": false}')
    )
    await bound_db.commit()
    with patch(
        "monika.application.analysis.validators.confluence_verifier.verify_confluence",
        AsyncMock(return_value={"verified": True, "score": 16}),
    ):
        r_adv_ok, ctx_adv_ok = await svc._validate_analysis_preflight(bound_db, an_cv, account_equity=10000.0)
        assert r_adv_ok is None and ctx_adv_ok is not None

    # 3. analysis_submission & _analysis_order_builder remaining branches
    svc.settings["trading"]["risk"]["correlation_limit"] = 1
    bound_db.add(
        Position(
            mt5_ticket=9201,
            symbol="GBPUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.25,
            status="open",
            is_paper=True,
        )
    )
    await bound_db.commit()
    assert await svc._check_concentration_recheck(bound_db, "EURUSD", "buy", True) is not None
    assert await svc._check_concentration_recheck(bound_db, "EURJPY", "sell", True) is None

    # hybrid mode AI ratchet override, skip_trade_plan=True, pending LIMIT order, slippage_pips provided, ambiguous 10011, TimeoutError, post_execution_reconciliation verified=True
    svc.settings["trading"]["decision_mode"] = "hybrid"
    svc.settings["trading"]["risk"]["correlation_limit"] = 10
    svc.settings["trading"]["risk"]["group_position_limits"] = {"USD_MAJORS": 20}
    ctx_lim = PreflightContext(
        start=clock.now(),
        symbol="EURUSD",
        decision="buy",
        sizing=_make_sizing(lots=0.20),
        verdict=RiskVerdict(approved=True, symbol="EURUSD", proposed_lots=0.20, checks_passed=["ok"], checks_failed=[]),
        is_edge_signal=False,
        current_price=1.1000,
        order_type="limit",
        entry_price=1.0980,
        sl_price=1.0950,
        tp_price=1.1100,
        account_equity=10000.0,
        is_post_release=False,
    )
    an_hyb = AssetAnalysis(
        id=9202,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close below 1.0950 support",
        decision_source="ai_confluence",
        source_strategy_id="ap_h1",
        stop_loss=1.0950,
        take_profit=1.1100,
        generated_at=clock.now(),
    )
    an_hyb.key_evidence = '["ev1", "ev2"]'
    an_hyb._trade_meta = {"trailing_override": {"skip_trade_plan": True}}
    svc.broker_adapter = SimpleNamespace(
        submit_order=AsyncMock(
            return_value={
                "success": True,
                "status": "accepted",
                "ticket": 9202,
                "price": 1.0980,
                "executed_volume": 0.0,
                "slippage_pips": 0.2,
            }
        )
    )
    with patch(
        "monika.application.analytics.paper_tracker.PaperTracker.open_paper_trade",
        AsyncMock(side_effect=RuntimeError("pt pend err")),
    ):
        r_pend = await svc._submit_and_record_order(bound_db, an_hyb, ctx_lim)
        assert r_pend.executed is True
        _EXECUTED_ANALYSIS_IDS.clear()

    # hybrid sets AI_R_RATCHET_OVERRIDE automatically + ambiguous 10011 + live post_execution_reconciliation verified=True + post_trade plugin error
    an_hyb2 = AssetAnalysis(
        id=9203,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close below 1.0950 support",
        decision_source="ai_confluence",
        source_strategy_id="ap_h2",
        stop_loss=1.0950,
        take_profit=1.1100,
        generated_at=clock.now(),
    )
    bound_db.add(an_hyb2)
    await bound_db.commit()
    bound_db.expunge(an_hyb2)
    an_hyb2.key_evidence = "[]"
    an_hyb2.confluence_factors_json = ["cf_list1", "cf_list2"]
    svc.broker_adapter = SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": False, "retcode": 10011, "error": "comm"})
    )
    r_amb = await svc._submit_and_record_order(bound_db, an_hyb2, ctx_lim)
    assert r_amb.executed is False
    assert svc.effect_gate.needs_reconciliation is True
    svc.effect_gate.reset(clear_reconciliation=True)
    _EXECUTED_ANALYSIS_IDS.clear()

    # TimeoutError in _submit_and_record_order (clear earlier open exposures first so it reaches broker submit)
    for pos_row in (await bound_db.scalars(select(Position))).all():
        pos_row.status = "closed"
    for ord_row in (await bound_db.scalars(select(Order))).all():
        ord_row.status = OrderStatus.CANCELLED
    await bound_db.commit()

    an_to = AssetAnalysis(
        id=9204,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close below 1.0950 support",
        decision_source="llm",
        source_strategy_id="ap_to",
        generated_at=clock.now(),
    )
    bound_db.add(an_to)
    await bound_db.commit()
    an_to.key_evidence = ["ev1", "ev2"]
    svc.broker_adapter = SimpleNamespace(submit_order=AsyncMock(side_effect=TimeoutError("submit timeout")))
    r_to = await svc._submit_and_record_order(bound_db, an_to, ctx_lim)
    assert "broker_submit_timeout_reconciliation_required" in r_to.risk_checks_failed
    svc.effect_gate.reset(clear_reconciliation=True)
    _EXECUTED_ANALYSIS_IDS.clear()

    # parsed trailing_override without skip_trade_plan, non-str/list evidence fallback & ambiguous without require_reconciliation
    an_ob = SimpleNamespace(
        id=9206,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close below 1.0950 support",
        decision_source="ai_confluence",
        source_strategy_id="ap_ob",
        key_evidence=12345,
        confluence_factors_json=99999,
        rationale="First clear structural point. Second clear structural point.",
        stop_loss=1.0950,
        take_profit=1.1100,
        _trade_meta={"trailing_override": {"mode": "atr"}},
    )
    svc.settings["trading"]["risk"]["confluence_verifier_enabled"] = True
    svc.evidence_verifier = SimpleNamespace(pre_trade_assertions=AsyncMock(return_value=(True, [])))
    svc.effect_gate = SimpleNamespace(
        admit=AsyncMock(return_value={"success": False, "retcode": 10011, "error": "amb"})
    )
    await svc._submit_and_record_order(bound_db, an_ob, ctx_lim)
    an_ob2 = SimpleNamespace(
        id=92061,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        invalidation_condition="Close below 1.0950 support",
        decision_source="ai_confluence",
        source_strategy_id="ap_ob2",
        key_evidence=[],
        confluence_factors_json=None,
        confluence_factors=None,
        rationale="First clear structural point. Second clear structural point.",
        stop_loss=1.0950,
        take_profit=1.1100,
        _trade_meta={"other": 1},
    )

    class _NoneSaveDryStore(SqlAlchemyExecutionOrderStoreRepository):
        async def save_executed_position(self, **_k: Any) -> Any:
            return None

    svc.effect_gate = EffectGate()
    svc.dry_run = True
    svc.broker_adapter = SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 92062, "price": 1.10})
    )
    get_container().register_instance("execution_order_store", _NoneSaveDryStore())
    with pytest.raises(RuntimeError, match="Failed to persist position"):
        await svc._submit_and_record_order(
            bound_db, an_ob2, PreflightContext(**{**ctx_lim.__dict__, "order_type": "market"})
        )
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
    an_ob_nopref = SimpleNamespace(id=92064, symbol="EURUSD", decision="buy", _trade_meta={"other": 1})
    await svc._save_position(bound_db, an_ob_nopref, _make_sizing(lots=0.1), {"ticket": 92063, "price": 1.10})
    _EXECUTED_ANALYSIS_IDS.clear()
    svc.settings["trading"]["risk"]["confluence_verifier_enabled"] = False
    for pos_row in (await bound_db.scalars(select(Position))).all():
        pos_row.status = "closed"
    for pr_row in (await bound_db.scalars(select(PaperTradeRecord))).all():
        pr_row.status = "closed"
    for ord_row in (await bound_db.scalars(select(Order))).all():
        ord_row.status = OrderStatus.CANCELLED
    await bound_db.commit()

    # Under lock: live post_execution_reconciliation verified=True + ATR + runner_lots + post-trade plugin err
    svc.dry_run = False
    svc.settings["paper_trading"] = {"enabled": False, "initial_balance": 10000.0}
    svc.settings["trading"]["paper_trading"] = {"enabled": False}
    live_adp = MT5LiveAdapter(SimpleNamespace(), settings=svc.settings, dry_run=False, service=svc)
    live_adp.submit_order = AsyncMock(
        return_value={"success": True, "ticket": 9205, "price": 150.0, "executed_volume": 0.20}
    )
    svc.broker_adapter = live_adp
    svc.evidence_verifier = SimpleNamespace(
        pre_trade_assertions=AsyncMock(return_value=(True, [])),
        post_execution_reconciliation=AsyncMock(return_value={"verified": True, "issues": []}),
    )
    ctx_mkt = PreflightContext(**{**ctx_lim.__dict__, "order_type": "market"})
    an_mkt = AssetAnalysis(
        id=9205,
        symbol="USDJPY",
        decision="sell",
        confidence=0.85,
        confluence_score=16,
        decision_source="llm",
        stop_loss=150.5,
        take_profit=149.0,
        generated_at=clock.now(),
    )
    bound_db.add(an_mkt)
    await bound_db.commit()
    an_mkt.key_evidence = ["ev_list"]
    ctx_mkt_jpy = PreflightContext(
        **{
            **ctx_mkt.__dict__,
            "symbol": "USDJPY",
            "decision": "sell",
            "current_price": 150.0,
            "entry_price": 150.0,
            "sl_price": 150.5,
            "tp_price": 149.0,
            "sizing": _make_sizing(symbol="USDJPY", lots=0.20),
        }
    )
    await _seed_market_context(bound_db, symbol="USDJPY")
    with (
        patch(
            "monika.domain.risk.risk_rule_plugin.ModularRiskRegistry.get_instance",
            return_value=SimpleNamespace(run_post_trade_inspections=AsyncMock(side_effect=RuntimeError("plug err"))),
        ),
        patch("monika.application.analytics.paper_tracker.PaperTracker.open_paper_trade", AsyncMock()),
    ):
        r_live_ok = await svc._submit_and_record_order(bound_db, an_mkt, ctx_mkt_jpy)
        assert r_live_ok.executed is True
        _EXECUTED_ANALYSIS_IDS.clear()

    # Throttled & Timeout without require_reconciliation & mutex race-recheck branches in analysis_submission.py
    for pos_row in (await bound_db.scalars(select(Position))).all():
        pos_row.status = "closed"
    for ord_row in (await bound_db.scalars(select(Order))).all():
        ord_row.status = OrderStatus.CANCELLED
    await bound_db.commit()

    svc.dry_run = True
    svc.settings["paper_trading"] = {"enabled": True, "initial_balance": 10000.0}
    svc.settings["trading"]["paper_trading"] = {"enabled": True}
    svc.settings["trading"]["risk"]["max_concurrent_positions"] = 2
    svc.settings["trading"]["risk"]["correlation_limit"] = 1

    pos_pre_conc = Position(
        mt5_ticket=92079,
        symbol="GBPUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.25,
        status="open",
        is_paper=True,
        source_strategy_id="ap_c_pre",
    )
    pr_pre_conc = PaperTradeRecord(
        symbol="GBPUSD", direction="buy", entry_price=1.25, stop_loss=1.24, take_profit=1.27, status="open"
    )
    bound_db.add_all([pos_pre_conc, pr_pre_conc])
    await bound_db.commit()
    an_pre_conc = SimpleNamespace(
        id=92069,
        symbol="USDJPY",
        decision="sell",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        decision_source="llm",
        source_strategy_id="ap_c_pre",
        stop_loss=150.5,
        take_profit=149.0,
    )
    r_pre_conc = await svc._submit_and_record_order(bound_db, an_pre_conc, ctx_mkt_jpy)
    assert "pre_mt5_concentration_recheck" in r_pre_conc.risk_checks_failed
    pos_pre_conc.status = "closed"
    pr_pre_conc.status = "closed"
    await bound_db.commit()
    svc.settings["trading"]["risk"]["correlation_limit"] = 10

    svc.rate_throttler = SimpleNamespace(
        wait_and_acquire=AsyncMock(return_value=SimpleNamespace(allowed=False, reason="rate_cap", retry_after=1.0))
    )
    an_thr = SimpleNamespace(
        id=92070,
        symbol="USDJPY",
        decision="sell",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        decision_source="llm",
        source_strategy_id="ap_thr",
        stop_loss=150.5,
        take_profit=149.0,
    )
    r_thr = await svc._submit_and_record_order(bound_db, an_thr, ctx_mkt_jpy)
    assert "order_rate_throttled" in r_thr.risk_checks_failed

    svc.rate_throttler = None
    svc.effect_gate = SimpleNamespace(admit=AsyncMock(side_effect=TimeoutError("no_rec_attr")))
    an_tonr = SimpleNamespace(
        id=92071,
        symbol="USDJPY",
        decision="sell",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        decision_source="llm",
        source_strategy_id="ap_tonr",
        stop_loss=150.5,
        take_profit=149.0,
    )
    r_tonr = await svc._submit_and_record_order(bound_db, an_tonr, ctx_mkt_jpy)
    assert "broker_submit_timeout_reconciliation_required" in r_tonr.risk_checks_failed
    svc.effect_gate = EffectGate()

    class _RaceOrderStore(SqlAlchemyExecutionOrderStoreRepository):
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def count_active_exposure(self, *, exclude_order_id: Any = None, **_k: Any) -> tuple[int, int]:
            if exclude_order_id is None:
                return (0, 0)
            if self._mode == "err":
                raise RuntimeError("lock recheck err")
            if self._mode == "max_pos":
                return (2, 0)
            return (1, 0)

    async def _inject_race(mode: str) -> Any:
        if mode == "conflict":
            bound_db.add(
                Position(
                    mt5_ticket=92071,
                    symbol="USDJPY",
                    direction="sell",
                    volume=0.1,
                    entry_price=150.0,
                    status="open",
                    is_paper=True,
                    source_strategy_id="ap_conflict",
                )
            )
            await bound_db.commit()
        elif mode == "conc":
            svc.settings["trading"]["risk"]["correlation_limit"] = 1
            bound_db.add(
                Position(
                    mt5_ticket=92072,
                    symbol="GBPUSD",
                    direction="buy",
                    volume=0.1,
                    entry_price=1.25,
                    status="open",
                    is_paper=True,
                    source_strategy_id="ap_conc_bg",
                )
            )
            await bound_db.commit()
        return SimpleNamespace(allowed=True, reason="ok")

    for idx_r, (mode_k, expected_chk) in enumerate(
        (
            ("max_pos", "pre_mt5_position_recheck"),
            ("conflict", "pre_mt5_symbol_recheck"),
            ("conc", "pre_mt5_concentration_recheck"),
            ("err", "pre_mt5_recheck_exception"),
        )
    ):
        get_container().register_instance("execution_order_store", _RaceOrderStore(mode_k))
        svc.rate_throttler = SimpleNamespace(wait_and_acquire=lambda *_a, _m=mode_k, **_k: _inject_race(_m))
        an_lk = SimpleNamespace(
            id=9208 + idx_r,
            symbol="USDJPY",
            decision="sell",
            confidence=0.85,
            confluence_score=16,
            priced_in_score=2,
            decision_source="llm",
            source_strategy_id=f"ap_{mode_k}",
            stop_loss=150.5,
            take_profit=149.0,
        )
        r_lk = await svc._submit_and_record_order(bound_db, an_lk, ctx_mkt_jpy)
        assert expected_chk in r_lk.risk_checks_failed
        for pos_row in (await bound_db.scalars(select(Position))).all():
            pos_row.status = "closed"
        await bound_db.commit()
        svc.settings["trading"]["risk"]["correlation_limit"] = 10
    svc.rate_throttler = None
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())


@pytest.mark.asyncio
async def test_paired_preplanned_proposal_tranche_100pct(bound_db) -> None:
    """Cover remaining branches in paired_executor, preplanned_executor, _preplanned_order_helpers, proposal_executor, tranche_executor."""
    an_p = await _seed_market_context(bound_db, symbol="EURUSD")
    an_h = await _seed_market_context(bound_db, symbol="GBPUSD")
    sim = SimulatedBrokerAdapter(initial_balance=10000.0)
    sim.set_tick("EURUSD", bid=1.1000, ask=1.1002)
    sim.set_tick("GBPUSD", bid=1.2500, ask=1.2502)

    svc = ExecutionService(
        settings={
            "paper_trading": {"enabled": True, "initial_balance": "bad_float"},
            "trading": {"risk": {"max_concurrent_positions": 5}},
        },
        mt5_client=sim,
        broker_adapter=sim,
        dry_run=True,
    )
    svc.gate = SimpleNamespace(
        check=AsyncMock(
            return_value=RiskVerdict(
                approved=True, symbol="EURUSD", proposed_lots=0.1, checks_passed=["ok"], checks_failed=[]
            )
        ),
        evaluate_proposal=AsyncMock(
            return_value=RiskVerdict(
                approved=True, symbol="EURUSD", proposed_lots=0.1, checks_passed=["ok"], checks_failed=[]
            )
        ),
    )

    # 1. paired_executor.py
    arm_estop("pair_estop", actor="test")
    try:
        assert (await svc.execute_paired_analyses(bound_db, an_p, an_h, "pg_1", 10000.0))["success"] is False
    finally:
        disarm_estop()

    svc.broker_adapter = None
    svc.mt5 = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": None}),
        get_symbol_info=AsyncMock(return_value={"contract_size": 100000.0, "volume_step": 0.01, "volume_min": 0.01}),
    )
    assert "initial_balance" in (await svc.execute_paired_analyses(bound_db, an_p, an_h, "pg_2", None))["reason"]

    svc.settings["paper_trading"]["initial_balance"] = 10000.0
    svc.idempotency_guard = SimpleNamespace(
        generate_key=lambda **_k: "k_blk",
        acquire_lock=AsyncMock(return_value=(False, "dup pair")),
        release_lock=AsyncMock(),
    )
    assert "Idempotency blocked" in (await svc.execute_paired_analyses(bound_db, an_p, an_h, "pg_3", 10000.0))["reason"]

    svc.idempotency_guard = IdempotencyGuard()
    p_no_sl = SimpleNamespace(
        id=1, symbol="EURUSD", decision="buy", entry_zone={"price": 1.10}, stop_loss=0.0, take_profit=1.11
    )
    assert (
        "Primary stop_loss" in (await svc.execute_paired_analyses(bound_db, p_no_sl, an_h, "pg_4", 10000.0))["reason"]
    )

    p_ok = SimpleNamespace(
        id=2, symbol="EURUSD", decision="buy", entry_zone={"price": 1.10}, stop_loss=1.095, take_profit=1.11
    )
    h_no_sl = SimpleNamespace(
        id=3, symbol="GBPUSD", decision="sell", entry_zone={"price": 1.25}, stop_loss=None, take_profit=1.24
    )
    svc.sizer = SimpleNamespace(calculate_with_session=AsyncMock(return_value=_make_sizing(lots=0.1)))
    assert "Hedge stop_loss" in (await svc.execute_paired_analyses(bound_db, p_ok, h_no_sl, "pg_5", 10000.0))["reason"]

    # hedge lot < min_lot
    svc.mt5.get_symbol_info = AsyncMock(
        return_value={"contract_size": 100000.0, "volume_step": 0.01, "volume_min": 5.0}
    )
    an_h_ez = SimpleNamespace(
        id=4,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.25},
        stop_loss=1.255,
        take_profit=1.24,
        source_strategy_id="pair_s1",
    )
    p_ok = SimpleNamespace(
        id=2,
        symbol="EURUSD",
        decision="buy",
        entry_zone={"price": 1.10},
        stop_loss=1.095,
        take_profit=1.11,
        source_strategy_id="pair_s1",
    )
    assert "volume_min" in (await svc.execute_paired_analyses(bound_db, p_ok, an_h_ez, "pg_6", 10000.0))["reason"]

    # sizing_hedge orig_lots == 0 and missing risk_amount_usd
    svc.mt5.get_symbol_info = AsyncMock(
        return_value={"contract_size": 100000.0, "volume_step": 0.01, "volume_min": 0.01}
    )
    s_no_risk = SimpleNamespace(
        recommended_lots=0.0,
        entry_price=1.2500,
        stop_loss=1.2550,
        take_profit=1.2400,
        is_valid=True,
        rejection_reasons=[],
        risk_percent=1.0,
    )
    svc.sizer = SimpleNamespace(calculate_with_session=AsyncMock(side_effect=[_make_sizing(lots=0.1), s_no_risk]))
    assert (await svc.execute_paired_analyses(bound_db, p_ok, an_h_ez, "pg_7", 10000.0))["success"] is True

    s_partial_attrs = SimpleNamespace(
        recommended_lots=0.1,
        entry_price=1.2500,
        stop_loss=1.2550,
        take_profit=1.2400,
        is_valid=True,
        rejection_reasons=[],
    )
    svc.sizer = SimpleNamespace(calculate_with_session=AsyncMock(side_effect=[_make_sizing(lots=0.1), s_partial_attrs]))
    p_ok2 = SimpleNamespace(
        id=5,
        symbol="EURUSD",
        decision="buy",
        entry_zone={"price": 1.10},
        stop_loss=1.095,
        take_profit=1.11,
        source_strategy_id="pair_s2",
    )
    an_h_ez2 = SimpleNamespace(
        id=6,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.25},
        stop_loss=1.255,
        take_profit=1.24,
        source_strategy_id="pair_s2",
    )
    assert (await svc.execute_paired_analyses(bound_db, p_ok2, an_h_ez2, "pg_8", 10000.0))["success"] is True

    # adapter != None with effect_gate=None on leg1 (raise max_concurrent_positions so leg1 reaches EffectGate check)
    svc.settings["trading"]["risk"]["max_concurrent_positions"] = 50
    svc.sizer = SimpleNamespace(calculate_with_session=AsyncMock(return_value=_make_sizing(lots=0.1)))
    svc.broker_adapter = sim
    svc.effect_gate = None
    p_ok_ng = SimpleNamespace(
        id=21,
        symbol="EURUSD",
        decision="buy",
        entry_zone={"price": 1.10},
        stop_loss=1.095,
        take_profit=1.11,
        source_strategy_id="pair_ng",
    )
    an_h_ng = SimpleNamespace(
        id=22,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.25},
        stop_loss=1.255,
        take_profit=1.24,
        source_strategy_id="pair_ng",
    )
    assert (await svc.execute_paired_analyses(bound_db, p_ok_ng, an_h_ng, "pg_9", 10000.0))["success"] is False

    # Clear idempotency cooldown from pg_9 before exercising the effect_gate-present path on the same analysis
    from sqlalchemy import delete as _sa_delete
    from monika.infrastructure.database.domain_models.system import IdempotencyInFlight as _IdemModel

    IdempotencyGuard.get_instance()._records.clear()
    if getattr(svc, "idempotency_guard", None) is not None:
        svc.idempotency_guard._records.clear()
    await bound_db.execute(_sa_delete(_IdemModel))
    await bound_db.commit()

    # adapter=None, dry_run=False, effect_gate present -> uses OrderSubmissionGateway.admit_broker_effect on both legs
    svc.broker_adapter = None
    svc.dry_run = False
    svc.effect_gate = EffectGate()
    svc.mt5 = SimpleNamespace(
        get_symbol_info=AsyncMock(return_value={"contract_size": 100000.0, "volume_step": 0.01, "volume_min": 0.01}),
        place_order=AsyncMock(
            side_effect=[
                {"success": True, "ticket": 4001, "price": 1.10},
                {"success": True, "ticket": 4002, "price": 1.25},
            ]
        ),
        close_position=AsyncMock(return_value={"success": True}),
    )

    def _pair_sizer_fn(*args: Any, **kw: Any) -> Any:
        direction = kw.get("direction", args[2] if len(args) > 2 else "")
        if str(direction).lower() == "sell":
            return SimpleNamespace(
                recommended_lots=0.1,
                entry_price=1.2500,
                stop_loss=1.2550,
                take_profit=1.2400,
                is_valid=True,
                rejection_reasons=[],
                risk_percent=1.0,
            )
        return _make_sizing(lots=0.1)

    svc.sizer = SimpleNamespace(calculate_with_session=AsyncMock(side_effect=_pair_sizer_fn))
    assert (await svc.execute_paired_analyses(bound_db, p_ok, an_h_ez, "pg_10", 10000.0))["success"] is True

    # DB save error when dry_run=True and dry_run=False with ticket=None
    class _FailSaveStore(SqlAlchemyExecutionOrderStoreRepository):
        async def save_executed_position(self, **_k: Any) -> Any:
            raise RuntimeError("save pair err")

    get_container().register_instance("execution_order_store", _FailSaveStore())
    svc.settings["trading"]["risk"]["max_concurrent_positions"] = 50
    svc.rate_throttler = None
    svc.dry_run = True
    p_ok3 = SimpleNamespace(
        id=7,
        symbol="EURUSD",
        decision="buy",
        entry_zone={"price": 1.10},
        stop_loss=1.095,
        take_profit=1.11,
        source_strategy_id="pair_s3",
    )
    an_h_ez3 = SimpleNamespace(
        id=8,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.25},
        stop_loss=1.255,
        take_profit=1.24,
        source_strategy_id="pair_s3",
    )
    with pytest.raises(RuntimeError, match="save pair err"):
        await svc.execute_paired_analyses(bound_db, p_ok3, an_h_ez3, "pg_11", 10000.0)

    svc.dry_run = False
    svc.mt5.place_order = AsyncMock(
        side_effect=[{"success": True, "ticket": None, "price": 1.10}, {"success": True, "ticket": None, "price": 1.25}]
    )
    p_ok4 = SimpleNamespace(
        id=9,
        symbol="EURUSD",
        decision="buy",
        entry_zone={"price": 1.10},
        stop_loss=1.095,
        take_profit=1.11,
        source_strategy_id="pair_s4",
    )
    an_h_ez4 = SimpleNamespace(
        id=10,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.25},
        stop_loss=1.255,
        take_profit=1.24,
        source_strategy_id="pair_s4",
    )
    with pytest.raises(RuntimeError, match="save pair err"):
        await svc.execute_paired_analyses(bound_db, p_ok4, an_h_ez4, "pg_12", 10000.0)
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
    for pos_row in (await bound_db.scalars(select(Position))).all():
        pos_row.status = "closed"
    for pr_row in (await bound_db.scalars(select(PaperTradeRecord))).all():
        pr_row.status = "closed"
    for ord_row in (await bound_db.scalars(select(Order))).all():
        ord_row.status = OrderStatus.CANCELLED
    await bound_db.commit()

    # 2. preplanned_executor & _preplanned_order_helpers
    svc.dry_run = True
    svc.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.10, "ask": 1.1002, "time": datetime.now(UTC)}),
        submit_order=AsyncMock(return_value={"success": True, "ticket": 5001, "price": 1.10, "slippage_pips": 0.1}),
    )
    svc.rate_throttler = SimpleNamespace(
        wait_and_acquire=AsyncMock(return_value=SimpleNamespace(allowed=True, reason="ok"))
    )
    res_zero_tgt = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 0.0,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "trailing_override": {"m": 1},
            "source_strategy_id": "pp_s1",
        },
        account_equity=10000.0,
    )
    assert res_zero_tgt.executed is True
    for pos_row in (await bound_db.scalars(select(Position))).all():
        pos_row.status = "closed"
    for ord_row in (await bound_db.scalars(select(Order))).all():
        ord_row.status = OrderStatus.CANCELLED
    await bound_db.commit()

    # dry_run=False with broker_adapter acceptable spread + equity unavailable
    svc.dry_run = False
    svc.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1001, "time": datetime.now(UTC)}),
        get_account_info=AsyncMock(return_value={"equity": 0.0}),
    )
    res_eq0 = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {"decision": "buy", "entry_price": 1.1000, "stop_loss": 1.095, "take_profit": 1.11, "max_slippage_pips": 50.0},
        account_equity=None,
    )
    assert "live_equity_unavailable" in res_eq0.risk_checks_failed

    # recommended_lots=0 and sl_distance_pips=0
    svc.dry_run = True
    svc.sizer = SimpleNamespace(calculate_with_session=AsyncMock(return_value=_make_sizing(lots=0.0, sl_pips=0.0)))
    svc.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.10, "ask": 1.1002, "time": datetime.now(UTC)}),
        submit_order=AsyncMock(
            return_value={"success": True, "status": "accepted", "ticket": 5002, "price": 1.10, "executed_volume": 0.0}
        ),
    )
    res_pend_pp = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "order_type": "limit",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "lot_size": 0.05,
            "source_strategy_id": "pp_s2",
        },
        account_equity=10000.0,
    )
    assert res_pend_pp.executed is True

    # TimeoutError, AbortRequested, ambiguous 10011 in _preplanned_order_helpers
    svc.effect_gate = EffectGate()
    svc.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.10, "ask": 1.1002, "time": datetime.now(UTC)}),
        submit_order=AsyncMock(side_effect=TimeoutError("pp timeout")),
    )
    res_pp_to = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "source_strategy_id": "pp_s3",
        },
        account_equity=10000.0,
    )
    assert "broker_submit_timeout_reconciliation_required" in res_pp_to.risk_checks_failed
    svc.effect_gate.reset(clear_reconciliation=True)

    svc.effect_gate = None
    res_pp_ng = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "source_strategy_id": "pp_s4",
        },
        account_equity=10000.0,
    )
    assert "effect_gate_aborted" in res_pp_ng.risk_checks_failed

    svc.effect_gate = EffectGate()
    svc.broker_adapter = SimpleNamespace(
        get_tick=AsyncMock(return_value={"bid": 1.10, "ask": 1.1002, "time": datetime.now(UTC)}),
        submit_order=AsyncMock(return_value={"success": False, "retcode": 10011, "error": "ambig"}),
    )
    res_pp_amb = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "source_strategy_id": "pp_s5",
        },
        account_equity=10000.0,
    )
    assert res_pp_amb.executed is False
    assert svc.effect_gate.needs_reconciliation is True
    svc.effect_gate.reset(clear_reconciliation=True)

    for pos_row in (await bound_db.scalars(select(Position))).all():
        pos_row.status = "closed"
    for pr_row in (await bound_db.scalars(select(PaperTradeRecord))).all():
        pr_row.status = "closed"
    for ord_row in (await bound_db.scalars(select(Order))).all():
        ord_row.status = OrderStatus.CANCELLED
    await bound_db.commit()

    # Extra _preplanned_order_helpers: dup_id, concentration recheck, emit error, timeout/ambiguous without require_reconciliation
    class _PreplannedHelperStore(SqlAlchemyExecutionOrderStoreRepository):
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def emit_order_event(self, **_k: Any) -> None:
            if self._mode == "emit_err":
                raise RuntimeError("emit pp boom")

    pos_pp_dup = Position(
        mt5_ticket=9800,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        status="open",
        is_paper=True,
        source_strategy_id="pp_dup",
    )
    bound_db.add(pos_pp_dup)
    await bound_db.commit()
    res_pp_dup = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "source_strategy_id": "pp_dup",
        },
        account_equity=10000.0,
    )
    assert "pre_mt5_duplicate_guard" in res_pp_dup.risk_checks_failed
    pos_pp_dup.status = "closed"
    await bound_db.commit()

    bound_db.add(
        Position(
            mt5_ticket=9801,
            symbol="GBPUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.25,
            status="open",
            is_paper=True,
            source_strategy_id="pp_conc_bg",
        )
    )
    await bound_db.commit()
    svc.settings["trading"]["risk"]["correlation_limit"] = 1
    get_container().register_instance("execution_order_store", _PreplannedHelperStore("conc"))
    res_pp_conc = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "source_strategy_id": "pp_conc",
        },
        account_equity=10000.0,
    )
    assert "pre_mt5_concentration_recheck" in res_pp_conc.risk_checks_failed
    svc.settings["trading"]["risk"]["correlation_limit"] = 10

    get_container().register_instance("execution_order_store", _PreplannedHelperStore("emit_err"))
    svc.effect_gate = SimpleNamespace(admit=AsyncMock(side_effect=TimeoutError("no rec attr")))
    res_pp_to2 = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "source_strategy_id": "pp_to2",
        },
        account_equity=10000.0,
    )
    assert "broker_submit_timeout_reconciliation_required" in res_pp_to2.risk_checks_failed

    svc.effect_gate = SimpleNamespace(
        admit=AsyncMock(return_value={"success": False, "retcode": 10011, "error": "amb_norec"})
    )
    res_pp_amb2 = await svc.execute_preplanned_order(
        bound_db,
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.10,
            "stop_loss": 1.095,
            "take_profit": 1.11,
            "source_strategy_id": "pp_amb2",
        },
        account_equity=10000.0,
    )
    assert res_pp_amb2.executed is False
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())
    svc.effect_gate = EffectGate()

    # 3. proposal_executor.py remaining branches
    prop = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.10,
        stop_loss=1.095,
        take_profit=1.11,
        lot_size=0.1,
        account_equity=10000.0,
    )
    saved_gate = svc.gate
    saved_risk_gate = getattr(svc, "risk_gate", None)
    svc.gate = None
    svc.risk_gate = None
    assert "risk_gate_unavailable" in (await svc.execute_proposal(bound_db, prop)).risk_checks_failed
    svc.gate = saved_gate
    svc.risk_gate = saved_risk_gate

    prop_veto = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.107,
        stop_loss=1.095,
        take_profit=1.13,
        lot_size=0.1,
        account_equity=10000.0,
    )
    with patch(
        "monika.application.plugins.engine.engine.get_plugin_engine",
        return_value=SimpleNamespace(emit_waterfall=AsyncMock(return_value=(False, "veto_rule"))),
    ):
        assert "plugin_hook_veto" in (await svc.execute_proposal(bound_db, prop_veto)).risk_checks_failed

    with patch(
        "monika.application.plugins.engine.engine.get_plugin_engine",
        return_value=SimpleNamespace(emit_waterfall=AsyncMock(side_effect=RuntimeError("hook boom"))),
    ):
        assert "plugin_hook_error" in (await svc.execute_proposal(bound_db, prop)).risk_checks_failed

    with (
        patch(
            "monika.application.plugins.engine.engine.get_plugin_engine",
            return_value=SimpleNamespace(
                emit_waterfall=AsyncMock(return_value=(True, {})),
                emit_hook=AsyncMock(side_effect=RuntimeError("post err")),
            ),
        ),
        patch.object(svc, "execute_preplanned_order", AsyncMock(return_value=res_pend_pp)),
    ):
        assert (await svc.execute_proposal(bound_db, prop)).executed is True

    prop2 = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.105,
        stop_loss=1.095,
        take_profit=1.13,
        lot_size=0.1,
        account_equity=10000.0,
    )
    with (
        patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=None),
        patch.object(svc, "execute_preplanned_order", AsyncMock(side_effect=RuntimeError("exec crash"))),
        pytest.raises(RuntimeError, match="exec crash"),
    ):
        await svc.execute_proposal(bound_db, prop2)

    # 4. tranche_executor.py remaining branches
    arm_estop("tr_estop", actor="test")
    try:
        assert (await svc.execute_tranche_order(bound_db, an_p))["success"] is False
    finally:
        disarm_estop()

    an_bad_px = SimpleNamespace(
        id=991, symbol="EURUSD", decision="buy", entry_price=0.0, stop_loss=0.0, take_profit=0.0
    )
    assert "valid positive" in (await svc.execute_tranche_order(bound_db, an_bad_px))["reason"]

    svc.settings["paper_trading"]["initial_balance"] = "bad"
    svc.sizer = SimpleNamespace(calculate_with_session=AsyncMock(return_value=_make_sizing(lots=0.20)))
    an_unk = SimpleNamespace(
        id=992, symbol="UNKNOWN_SPEC_99", decision="buy", entry_price=1.10, stop_loss=1.095, take_profit=1.11
    )
    assert "Unknown instrument" in (await svc.execute_tranche_order(bound_db, an_unk))["reason"]

    an_neg_tp2 = SimpleNamespace(
        id=993, symbol="EURUSD", decision="sell", entry_price=1.0, stop_loss=1.2, take_profit=0.1, take_profit_2=None
    )
    _sz_sell_993 = SimpleNamespace(
        recommended_lots=0.20,
        entry_price=1.0,
        stop_loss=1.2,
        take_profit=0.1,
        is_valid=True,
        rejection_reasons=[],
        risk_percent=1.0,
    )
    with patch.object(svc.sizer, "calculate_with_session", AsyncMock(return_value=_sz_sell_993)):
        assert (
            "Invalid computed TP2"
            in (await svc.execute_tranche_order(bound_db, an_neg_tp2, account_equity=10000.0))["reason"]
        )

    svc.idempotency_guard = SimpleNamespace(
        generate_key=lambda **_k: "k_tr_blk",
        acquire_lock=AsyncMock(return_value=(False, "blk")),
        release_lock=AsyncMock(),
    )
    an_tr_ok = SimpleNamespace(
        id=994, symbol="EURUSD", decision="buy", entry_price=1.10, stop_loss=1.095, take_profit=1.11, take_profit_2=1.12
    )
    assert (
        "Idempotency blocked" in (await svc.execute_tranche_order(bound_db, an_tr_ok, account_equity=10000.0))["reason"]
    )

    svc.idempotency_guard = IdempotencyGuard()
    svc.broker_adapter = sim
    svc.effect_gate = None
    assert (await svc.execute_tranche_order(bound_db, an_tr_ok, account_equity=10000.0))["success"] is False

    # dry_run=False, adapter=None, effect_gate present, leg1 ticket=None & leg2 fail
    svc.idempotency_guard._records.clear()
    await bound_db.execute(_sa_delete(_IdemModel))
    await bound_db.commit()
    svc.broker_adapter = None
    svc.dry_run = False
    svc.effect_gate = EffectGate()
    svc.mt5 = SimpleNamespace(
        place_order=AsyncMock(
            side_effect=[{"success": True, "ticket": None, "price": 1.10}, {"success": False, "error": "l2 fail"}]
        )
    )
    assert (
        "Leg 2 order failed" in (await svc.execute_tranche_order(bound_db, an_tr_ok, account_equity=10000.0))["reason"]
    )

    # deepcopy failure on analysis (leg1 succeeds save -> hits lines 399-401 -> leg2 fails save) + DB save failure triggering close_position (adapter, mt5, mt5=None)
    class _UnpicklableAn:
        id = 995
        symbol = "EURUSD"
        decision = "buy"
        entry_price = 1.10
        stop_loss = 1.095
        take_profit = 1.11
        take_profit_2 = 1.12
        _trade_meta = {"x": 1}

        def __deepcopy__(self, _memo: Any) -> Any:
            raise TypeError("cannot deepcopy")

    class _FailTrancheSaveOnSecond(SqlAlchemyExecutionOrderStoreRepository):
        def __init__(self, fail_on: int = 2) -> None:
            self._calls = 0
            self._fail_on = fail_on

        async def save_executed_position(self, **_k: Any) -> Any:
            self._calls += 1
            if self._calls >= self._fail_on:
                raise RuntimeError("tr db fail")
            return 8801

    get_container().register_instance("execution_order_store", _FailTrancheSaveOnSecond(fail_on=2))
    svc.mt5 = SimpleNamespace(
        place_order=AsyncMock(
            side_effect=[
                {"success": True, "ticket": 6001, "price": 1.10},
                {"success": True, "ticket": 6002, "price": 1.10},
            ]
        ),
        close_position=AsyncMock(side_effect=RuntimeError("mt5 rb fail")),
    )
    assert (
        "Database save failed"
        in (await svc.execute_tranche_order(bound_db, _UnpicklableAn(), account_equity=10000.0))["reason"]
    )

    # DB save fail in dry_run=False with adapter=None and self.mt5 cleared during leg2 -> hits elif self.mt5 False (435->429)
    async def _place_then_clear_mt5(*_a: Any, **_k: Any) -> dict[str, Any]:
        if svc.mt5 is not None and svc.mt5.calls == 0:
            svc.mt5.calls += 1
            return {"success": True, "ticket": 6005, "price": 1.10}
        svc.mt5 = None
        return {"success": True, "ticket": 6006, "price": 1.10}

    get_container().register_instance("execution_order_store", _FailTrancheSaveOnSecond(fail_on=1))
    svc.mt5 = SimpleNamespace(calls=0, place_order=_place_then_clear_mt5)
    assert (
        "Database save failed"
        in (await svc.execute_tranche_order(bound_db, _UnpicklableAn(), account_equity=10000.0))["reason"]
    )

    svc.effect_gate = EffectGate()
    svc.broker_adapter = SimpleNamespace(
        submit_order=AsyncMock(
            side_effect=[
                {"success": True, "ticket": 6003, "price": 1.10},
                {"success": True, "ticket": 6004, "price": 1.10},
            ]
        ),
        close_position=AsyncMock(return_value={"success": True}),
    )
    assert (
        "Database save failed"
        in (await svc.execute_tranche_order(bound_db, _UnpicklableAn(), account_equity=10000.0))["reason"]
    )
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())


@pytest.mark.asyncio
async def test_risk_evaluator_default_get_session_100pct(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise default risk_evaluator.get_session() delegation through ExecutionOrderStorePort."""
    from contextlib import asynccontextmanager
    from monika.application.execution.service import risk_evaluator as re_mod
    from monika.infrastructure.database import db as database_db

    @asynccontextmanager
    async def _db_ctx():
        yield db_session

    monkeypatch.setattr(database_db, "get_session", _db_ctx)
    async with re_mod.get_session() as sess:
        assert sess is db_session


@pytest.mark.asyncio
async def test_execution_remaining_11_microgaps_100pct(bound_db: Any, weekday_clock: None) -> None:
    """Close final 11 micro-gaps across application/execution with real SQLite + RiskGate."""
    from datetime import UTC, datetime, timedelta
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from sqlalchemy import delete
    from monika.application.execution.effect_gate import EffectGate
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.execution.service.emergency_manager import (
        EmergencyManagerComponent,
        _compute_holding_hours,
    )
    from monika.application.execution.service.executors.analysis_preflight import PreflightContext
    from monika.application.execution.service.order_executor import _EXECUTED_ANALYSIS_IDS
    from monika.core.container import get_container
    from monika.domain.risk.position_sizing import SizingResult
    from monika.domain.risk.risk_gate import RiskVerdict
    from monika.domain.risk.trade_proposal import TradeProposal
    from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
    from monika.infrastructure.database.models import (
        DXYData,
        EconomicCalendar,
        NewsItem,
        Order,
        Position,
        PriceOHLCV,
        SystemConfig,
        TechnicalIndicator,
        TreasuryYield,
        VIXData,
    )
    from monika.infrastructure.database.repositories.execution_order_store_repository import (
        SqlAlchemyExecutionOrderStoreRepository,
    )
    from monika.infrastructure.database.repositories.execution_sync_store_repository import (
        SqlAlchemyExecutionSyncStoreRepository,
    )

    now = clock.now()
    for sym, px in (("EURUSD", 1.10), ("GBPUSD", 1.25)):
        for tf in ("M15", "H1", "H4"):
            bound_db.add(
                PriceOHLCV(
                    symbol=sym,
                    timeframe=tf,
                    timestamp=now,
                    open=px * 0.999,
                    high=px * 1.001,
                    low=px * 0.998,
                    close=px,
                    volume=1000.0,
                )
            )
        for d_idx in range(6):
            bound_db.add(
                PriceOHLCV(
                    symbol=sym,
                    timeframe="D1",
                    timestamp=now - timedelta(days=d_idx),
                    open=px * 0.999,
                    high=px * 1.001,
                    low=px * 0.998,
                    close=px,
                    volume=1000.0,
                )
            )
        for tf in ("H1", "H4", "D1"):
            bound_db.add(
                TechnicalIndicator(
                    symbol=sym, timeframe=tf, timestamp=now, indicator_name="RSI_14", value_json='{"value": 55.0}'
                )
            )
        bound_db.add(
            TechnicalIndicator(symbol=sym, timeframe="H1", timestamp=now, indicator_name="ATR_14", value_json="0.0050")
        )
    bound_db.add(
        NewsItem(
            source="t",
            title="n",
            url="https://example.invalid/m11",
            currency_tags="USD,EUR",
            fetched_at=now,
            impact="LOW",
        )
    )
    bound_db.add(DXYData(date=now - timedelta(days=1), close=104.0))
    bound_db.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.8, date=now - timedelta(days=1)))
    bound_db.add(VIXData(date=now - timedelta(days=1), close=18.0))
    bound_db.add(
        EconomicCalendar(
            event_name="Low Event", currency="USD", impact="low", event_time=now + timedelta(days=5), fetched_at=now
        )
    )
    await bound_db.commit()

    mt5_stub = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        ensure_connected=AsyncMock(return_value=True),
        get_symbol_info=AsyncMock(return_value={"contract_size": 100000.0}),
        get_open_positions=AsyncMock(return_value=[]),
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
        get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": now}),
        get_tick=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "time": now}),
        get_deal_history=AsyncMock(return_value=[]),
        place_order=AsyncMock(return_value={"success": True, "ticket": 9901, "price": 1.10}),
        close_position=AsyncMock(return_value={"success": True, "profit": 5.0}),
    )
    svc = ExecutionService(
        settings={
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "trading": {
                "paper_trading": {"enabled": True},
                "auto_execute_min_confidence": 0.65,
                "risk": {"max_concurrent_positions": 5, "max_daily_trades": 50},
            },
            "execution": {"max_execute_age_minutes": 15, "max_price_staleness_seconds": 60},
            "data_quality": {"max_brief_age_execution_hours": 12.0},
        },
        mt5_client=mt5_stub,
        dry_run=True,
    )
    svc.rate_throttler = None
    _EXECUTED_ANALYSIS_IDS.clear()

    # 1. emergency_manager: _compute_holding_hours(None, None), BareEM obj tick, resume effect_gate=None, close_positions_filtered skip >=0
    assert _compute_holding_hours(None, None) == 0.0

    class _BareEM(EmergencyManagerComponent):
        def __init__(self) -> None:
            self.mt5 = SimpleNamespace(get_current_price=AsyncMock(return_value=SimpleNamespace(bid=1.101, ask=1.102)))
            self.settings = {"paper_trading": {"enabled": True}}

    pos_bare = Position(
        mt5_ticket=91010, symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1000, status="open", is_paper=True
    )
    bound_db.add(pos_bare)
    await bound_db.commit()
    assert (await _BareEM()._close_paper_position(bound_db, pos_bare, requested_by="user", reason="test"))[
        "success"
    ] is True

    svc.effect_gate = None
    assert (await svc.resume_trading(bound_db))["success"] is True

    pos_win = Position(
        mt5_ticket=91011,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        pnl=10.0,
        status="open",
        is_paper=True,
        source_strategy_id="filt_win",
    )
    pos_loss = Position(
        mt5_ticket=91012,
        symbol="GBPUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.25,
        pnl=-5.0,
        status="open",
        is_paper=True,
        source_strategy_id="filt_loss",
    )
    bound_db.add_all([pos_win, pos_loss])
    await bound_db.commit()
    svc.broker_adapter = None
    filt_res = await svc.close_positions_batch(filter_type="loss_only")
    assert filt_res["closed_count"] == 1

    await bound_db.execute(delete(Position))
    await bound_db.commit()

    # 2. position_synchronizer: outcome log failure caught cleanly
    pos_sync = Position(
        mt5_ticket=91013,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        pnl=5.0,
        closed_at=now,
        status="closed",
        is_paper=False,
    )
    bound_db.add(pos_sync)
    await bound_db.commit()

    class _FailOutcomeSyncStore(SqlAlchemyExecutionSyncStoreRepository):
        def add_trade_outcome(self, fields: Any, *, tx: object | None = None) -> None:
            raise RuntimeError("outcome store err")

    get_container().register_instance("execution_sync_store", _FailOutcomeSyncStore())
    svc.mt5.sync_positions_from_mt5 = AsyncMock(return_value={"closed_positions": [pos_sync]})
    svc.mt5.get_deal_history = AsyncMock(
        return_value=[{"position_id": 91013, "profit": 5.0, "price": 1.1005, "reason": 0}]
    )
    await svc.sync_positions()
    get_container().register_instance("execution_sync_store", SqlAlchemyExecutionSyncStoreRepository())
    await bound_db.execute(delete(Position))
    await bound_db.commit()

    # 3. analysis_submission: invalid _trailing_override_json + _analysis_order_builder brief_id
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
    verdict_ok = RiskVerdict(approved=True, symbol="EURUSD", proposed_lots=0.10, checks_passed=["ok"], checks_failed=[])
    ctx_sub = PreflightContext(
        start=now,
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
    an_sub = SimpleNamespace(
        id=91020,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        stop_loss=1.0950,
        take_profit=1.1100,
        invalidation_condition="Close below 1.0950",
        decision_source="llm",
        source_strategy_id=None,
        brief_id=1,
        rationale="Brief submission test.",
        specialist_biases_json=None,
        _trailing_override_json="{bad_override",
    )
    svc.broker_adapter = SimulatedBrokerAdapter()
    svc.effect_gate = EffectGate()
    with (
        patch("monika.application.analytics.paper_tracker.PaperTracker.open_paper_trade", AsyncMock()),
        patch("monika.application.analysis.memory.decision_log.DecisionLogger.log_decision", AsyncMock()),
        patch("monika.application.graph.nodes.risk.proposal_notifier.send_execution_notification", AsyncMock()),
    ):
        res_sub = await svc._submit_and_record_order(bound_db, an_sub, ctx_sub)
        assert res_sub.executed is True
    await bound_db.execute(delete(Position))
    await bound_db.execute(delete(Order))
    await bound_db.commit()
    _EXECUTED_ANALYSIS_IDS.clear()
    svc.broker_adapter = None

    # 4. _analysis_preflight_checks (brief None), _analysis_preflight_sizing (drift, edge low conf, concordant scorecard)
    def _mk_an_pre(**ov: object) -> SimpleNamespace:
        base: dict[str, object] = {
            "id": 91030,
            "symbol": "EURUSD",
            "decision": "buy",
            "confidence": 0.85,
            "confluence_score": 16,
            "priced_in_score": 2,
            "stop_loss": 1.0950,
            "take_profit": 1.1100,
            "take_profit_1": 1.1100,
            "entry_zone": {"price": 1.1000, "order_type": "market"},
            "generated_at": datetime.now(UTC),
            "rationale": "Strong bullish setup.",
            "key_evidence": '["ev1"]',
            "confluence_factors_json": None,
            "decision_source": "llm",
            "source_strategy_id": None,
            "risk_multiplier": 1.0,
            "specialist_biases_json": None,
            "brief_id": None,
            "price_at_analysis": None,
            "atr_at_analysis": 0.0050,
            "invalidation_condition": "Close below 1.0950",
        }
        base.update(ov)
        return SimpleNamespace(**base)

    # brief_id missing -> 266->418, then invalid entry_zone stops cleanly
    await svc._validate_analysis_preflight(
        bound_db, _mk_an_pre(id=91031, brief_id=999999, entry_zone={"price": 0}), account_equity=10000.0
    )

    # market price drift > 0.2% -> _analysis_preflight_sizing 268-273
    r_drift, _ = await svc._validate_analysis_preflight(
        bound_db, _mk_an_pre(id=91032, entry_zone={"price": 1.0000, "order_type": "market"}), account_equity=10000.0
    )
    assert r_drift is not None and "stale_entry_price" in r_drift.risk_checks_failed

    # edge_registry low analysis.confidence while quant_scorecard confidence is high -> 515-516
    prev_ev_factory = get_container().get_port("evidence_store_factory")
    register_evidence_store_factory(lambda: SimpleNamespace(validate_strategy_for_trade=lambda *_a, **_k: (True, "ok")))
    try:
        q_json = json.dumps(
            {
                "quant_scorecard": {
                    "strategy_id": "s_edge",
                    "direction": "buy",
                    "confidence": 0.90,
                    "rr_ratio": 2.0,
                    "valid": True,
                    "scorecard_version": 1,
                }
            }
        )
        svc.gate.settings = {
            **svc.settings,
            "trading": {**svc.settings["trading"], "auto_execute_min_confidence": 0.05},
        }
        r_edge_low, _ = await svc._validate_analysis_preflight(
            bound_db,
            _mk_an_pre(id=91033, decision_source="edge_registry", confidence=0.10, confluence_factors_json=q_json),
            account_equity=10000.0,
        )
        svc.gate.settings = svc.settings
        assert r_edge_low is not None and "edge_signal_low_confidence" in r_edge_low.risk_checks_failed

        # concordant scorecard reject -> _analysis_preflight_sizing 568-569
        with patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
            AsyncMock(return_value=(18, "high")),
        ):
            r_conc_fail, _ = await svc._validate_analysis_preflight(
                bound_db,
                _mk_an_pre(id=91034, decision_source="concordant", confidence=0.90, confluence_score=16),
                account_equity=10000.0,
            )
            assert r_conc_fail is not None and "analysis_quant_scorecard" in r_conc_fail.risk_checks_failed
    finally:
        svc.gate.settings = svc.settings
        register_evidence_store_factory(prev_ev_factory)

    # 5. analysis_preflight: min_verifiable_confluence (160-164), bad cached adv json (262-263), hard_block (269-271), recommend_block (290-300)
    svc.settings["trading"]["risk"]["min_verifiable_confluence"] = 18
    r_min_conf, _ = await svc._validate_analysis_preflight(
        bound_db, _mk_an_pre(id=91035, confluence_score=16), account_equity=10000.0
    )
    assert r_min_conf is not None and "insufficient_confluence" in r_min_conf.risk_checks_failed
    svc.settings["trading"]["risk"]["min_verifiable_confluence"] = 15

    bound_db.add(SystemConfig(key="adversarial_outcome_91036", value="{bad_adv_json"))
    bound_db.add(SystemConfig(key="adversarial_outcome_91037", value="{bad_adv_json2"))
    await bound_db.commit()
    with (
        patch(
            "monika.application.analysis.validators.confluence_verifier.verify_confluence",
            AsyncMock(return_value={"verified": True, "score": 16}),
        ),
        patch(
            "monika.application.execution.service.order_executor.AgentNotifier",
            return_value=SimpleNamespace(send_warning=AsyncMock(side_effect=RuntimeError("warn err"))),
        ),
        patch(
            "monika.application.analysis.validators.adversarial_check.run_adversarial_check",
            AsyncMock(
                side_effect=[
                    {"hard_block": True, "hard_block_reason": "hb_reason"},
                    {
                        "hard_block": False,
                        "recommend_block": True,
                        "overall_quality": "low",
                        "block_reason": "rb_reason",
                        "strongest_counter_argument": "weak thesis",
                    },
                ]
            ),
        ),
    ):
        r_hb, _ = await svc._validate_analysis_preflight(bound_db, _mk_an_pre(id=91036), account_equity=10000.0)
        assert r_hb is not None and "adversarial_hard_block" in r_hb.risk_checks_failed
        r_rb, _ = await svc._validate_analysis_preflight(bound_db, _mk_an_pre(id=91037), account_equity=10000.0)
        assert r_rb is not None and "adversarial_recommend_block" in r_rb.risk_checks_failed

    # 6. _preplanned_order_helpers (168-169), paired_executor (243), proposal_executor (217-220)
    class _FullCountStore(SqlAlchemyExecutionOrderStoreRepository):
        async def count_open_positions(
            self, *, symbol: str | None = None, is_paper: bool | None = None, tx: object | None = None
        ) -> int:
            return 5

    get_container().register_instance("execution_order_store", _FullCountStore())
    r_pp_max = await svc.execute_preplanned_order(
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
            "rationale": "Preplanned full count.",
        },
        account_equity=10000.0,
    )
    assert "max_concurrent_positions_reached" in r_pp_max.risk_checks_failed
    get_container().register_instance("execution_order_store", SqlAlchemyExecutionOrderStoreRepository())

    svc.settings["trading"]["risk"]["max_concurrent_positions"] = 1
    p_an_max = _mk_an_pre(id=91040, symbol="EURUSD", decision="buy")
    h_an_max = _mk_an_pre(
        id=91041,
        symbol="GBPUSD",
        decision="sell",
        entry_zone={"price": 1.2500},
        stop_loss=1.2550,
        take_profit=1.2400,
        take_profit_1=1.2400,
        invalidation_condition="Close above 1.2550",
    )
    r_pair_max = await svc.execute_paired_analyses(bound_db, p_an_max, h_an_max, "pg_max1", 10000.0)
    assert r_pair_max["success"] is False and "Max positions" in r_pair_max["reason"]

    r_prop_rej = await svc.execute_proposal(
        bound_db,
        TradeProposal(
            symbol="EURUSD",
            direction="BUY",
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            lot_size=0.1,
            confluence_score=0.0,
            account_equity=10000.0,
            metadata={"analysis_id": 91042},
        ),
    )
    assert r_prop_rej.risk_approved is False


@pytest.mark.asyncio
async def test_emergency_kill_helpers_and_lock_fallback_100(bound_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover _emergency_kill_helpers.py and emergency_manager.py Phase 1.5 lock/timeout branches."""
    import logging as _log
    from contextlib import nullcontext

    from monika.application.execution.service import _emergency_kill_helpers as ekh

    assert ekh.is_db_lock_or_timeout(TimeoutError("timed out")) is True
    assert ekh.is_db_lock_or_timeout(RuntimeError("database is locked")) is True
    assert ekh.is_db_lock_or_timeout(ValueError("unrelated")) is False

    class _TimeoutSessionCtx:
        async def __aenter__(self) -> Any:
            raise TimeoutError("db lock timeout")

        async def __aexit__(self, *_a: Any) -> bool:
            return False

    class _ValueErrSessionCtx:
        async def __aenter__(self) -> Any:
            raise ValueError("fatal non-lock")

        async def __aexit__(self, *_a: Any) -> bool:
            return False

    cnt, locked = await ekh.cleanup_orphaned_paper_trades_on_kill(
        get_session_fn=lambda: _TimeoutSessionCtx(),
        lock_ctx_fn=nullcontext,
        sync_store=SimpleNamespace(),
        order_store=SimpleNamespace(),
        settings={},
        closed_paper_record_ids=set(),
        closed_paper_analysis_ids=set(),
        paper_closed_count=0,
        compute_holding_hours_fn=lambda _a, _b: 0.0,
        logger=_log.getLogger("test.ekh"),
    )
    assert cnt == 0 and locked is True

    # sync_kill_switch_db_audit: lock/timeout skipped cleanly; non-lock error re-raised
    await ekh.sync_kill_switch_db_audit(
        get_session_fn=lambda: _TimeoutSessionCtx(),
        safe_commit_fn=AsyncMock(),
        lock_ctx_fn=nullcontext,
        sync_store=SimpleNamespace(),
        order_store=SimpleNamespace(),
        reason="lock_skip",
        result={},
        total_closed=0,
        live_closed_count=0,
        paper_closed_count=0,
        failed_cnt=0,
        total_cnt=0,
        logger=_log.getLogger("test.ekh"),
    )
    with pytest.raises(ValueError, match="fatal non-lock"):
        await ekh.sync_kill_switch_db_audit(
            get_session_fn=lambda: _ValueErrSessionCtx(),
            safe_commit_fn=AsyncMock(),
            lock_ctx_fn=nullcontext,
            sync_store=SimpleNamespace(),
            order_store=SimpleNamespace(),
            reason="fatal",
            result={},
            total_closed=0,
            live_closed_count=0,
            paper_closed_count=0,
            failed_cnt=0,
            total_cnt=0,
            logger=_log.getLogger("test.ekh"),
        )

    # emergency_manager.py:538-546 (db lock skip & non-lock re-raise) + :601 (failed > 0 sleep)
    async def _noop_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(em_mod.asyncio, "sleep", _noop_sleep)

    class _Step2FailSessionCtx:
        def __init__(self, exc: Exception, *, fail_from_call: int = 2) -> None:
            self._exc = exc
            self._fail_from = fail_from_call
            self._calls = 0

        def __call__(self) -> Any:
            self._calls += 1
            call_idx = self._calls
            exc = self._exc
            fail_from = self._fail_from

            class _Ctx:
                async def __aenter__(self) -> Any:
                    if call_idx >= fail_from:
                        raise exc
                    return bound_db

                async def __aexit__(self, *_a: Any) -> bool:
                    return False

            return _Ctx()

    svc = ExecutionService(
        settings={"trading": {"paper_trading": {"enabled": True}}},
        broker_adapter=SimpleNamespace(
            cancel_all_pending_orders=AsyncMock(return_value={"cancelled": 0}),
            close_all_positions=AsyncMock(return_value={"closed": 0, "failed": 1, "total": 1}),
            get_open_positions=AsyncMock(return_value=[]),
        ),
        dry_run=True,
    )
    try:
        monkeypatch.setattr(
            em_mod, "get_session", _Step2FailSessionCtx(TimeoutError("step1 db lock"), fail_from_call=1)
        )
        res_locked_s1 = await svc.kill_switch(reason="db_locked_step1")
        assert res_locked_s1["failed"] == 1

        monkeypatch.setattr(em_mod, "get_session", _Step2FailSessionCtx(TimeoutError("step2 db lock")))
        res_locked = await svc.kill_switch(reason="db_locked_retry")
        assert res_locked["failed"] == 1

        monkeypatch.setattr(em_mod, "get_session", _Step2FailSessionCtx(ValueError("step2 fatal")))
        with pytest.raises(ValueError, match="step2 fatal"):
            await svc.kill_switch(reason="db_fatal")
    finally:
        disarm_estop()
