"""Wave 19G tests closing remaining tot=3 gaps across context_blocks, proposal_executor, trigger_checker, preview, mt5, and timesfm server."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.stages.per_asset import context_blocks as cb_mod
from monika.application.execution.service.executors.proposal_executor import ProposalOrderComponent
from monika.application.execution.service.order_executor import ExecutionResult
from monika.application.execution.service.submission_gateway import OrderSubmissionGateway
from monika.application.scheduler import trigger_checker as tc_mod
from monika.application.services import trading_service_preview as tsp_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.scheduler_trigger_store_port import SchedulerTriggerStorePort
from monika.infrastructure.brokers.mt5 import connection as mt5_conn_mod
from monika.infrastructure.brokers.mt5 import order_ops
from monika.infrastructure.ml.timesfm import server as srv_mod


@pytest.mark.asyncio
async def test_context_blocks_causal_telemetry_error_and_calm_vix(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers context_blocks.py: 362-363, 387->398
    from monika.application.analysis.calculators import causal_telemetry as ct_mod
    from monika.application.analysis.calculators import liquidity_sweep_detector as lsd_mod

    bars = [{"timestamp": i, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1 + i * 0.01} for i in range(6)]
    data_port = SimpleNamespace(
        get_system_config=AsyncMock(return_value=None),
        get_ohlcv_bars=AsyncMock(return_value=bars),
        get_active_smc_zones=AsyncMock(return_value={"order_blocks": []}),
    )
    macro_port = SimpleNamespace(get_latest_vix=AsyncMock(return_value={"close": 15.0}))
    monkeypatch.setattr(cb_mod, "get_analysis_data_port", lambda _s: data_port)
    monkeypatch.setattr(cb_mod, "get_macro_data_port", lambda _s: macro_port)
    monkeypatch.setattr(lsd_mod, "detect_liquidity_sweep", AsyncMock(return_value={"sweep_detected": False}))
    monkeypatch.setattr(
        ct_mod,
        "compute_timeframe_ssr_metrics",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("causal fail")),
    )
    from monika.application.analytics import analysis_tracker as at_mod

    monkeypatch.setattr(at_mod, "compute_dynamic_factor_weights", AsyncMock(return_value=""))

    fake_self = SimpleNamespace(
        settings={"trading": {"risk": {"vix_thresholds": {"caution": 25, "defensive": 30}}}},
        _fetch_stage1_confidence=AsyncMock(return_value=0.5),
        _compute_final_threshold_note=AsyncMock(return_value=""),
        _get_performance_context=AsyncMock(return_value=""),
        _fetch_previous_analysis=AsyncMock(return_value=""),
        _fetch_dynamic_micro_lessons=AsyncMock(return_value=""),
    )
    blocks = await cb_mod._context_blocks__build_stage2_context_blocks(
        fake_self,
        SimpleNamespace(),
        "EURUSD",
        None,
        datetime(2026, 9, 1, tzinfo=timezone.utc),
        None,
        0.5,
        "",
    )
    assert all(title != "VIX CONTEXT" for title, _body in blocks)


@pytest.mark.asyncio
async def test_proposal_executor_ambiguous_and_unsettled_release(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers proposal_executor.py: 331, 346->351
    from monika.application.agent import estop as estop_mod
    from monika.application.plugins.engine import engine as eng_mod
    from monika.domain.risk import trade_proposal as tp_mod

    monkeypatch.setattr(estop_mod, "is_estop_active", lambda: False)
    monkeypatch.setattr(tp_mod.FortressAdmissionValidator, "validate_proposal", lambda *_a, **_k: (True, []))
    monkeypatch.setattr(eng_mod, "get_plugin_engine", lambda: None)

    ambig_calls: list[str] = []
    rel_calls: list[str] = []
    monkeypatch.setattr(
        OrderSubmissionGateway,
        "mark_idempotency_ambiguous",
        AsyncMock(side_effect=lambda _g, key, _msg: ambig_calls.append(key)),
    )
    monkeypatch.setattr(
        OrderSubmissionGateway,
        "release_idempotency_if_unsettled",
        AsyncMock(side_effect=lambda _g, key: rel_calls.append(key)),
    )

    guard = SimpleNamespace(
        generate_key=lambda **_k: "k1",
        acquire_lock=AsyncMock(return_value=(True, None)),
        release_lock=AsyncMock(return_value=None),
    )
    proposal = SimpleNamespace(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        lot_size=0.1,
        confluence_score=7,
        metadata={"analysis_id": 1},
    )
    exec_res = ExecutionResult(
        symbol="EURUSD",
        analysis_id=1,
        decision="buy",
        sizing=None,
        risk_approved=True,
        risk_checks_passed=[],
        risk_checks_failed=["broker_submit_timeout_reconciliation_required"],
        risk_rejection_reasons=["timeout"],
        executed=False,
        mt5_ticket=None,
        executed_price=None,
        executed_lots=None,
        mt5_error="timeout",
        position_id=None,
        timestamp=datetime(2026, 9, 1, tzinfo=timezone.utc),
        elapsed_ms=1.0,
    )
    comp = ProposalOrderComponent.__new__(ProposalOrderComponent)
    comp.idempotency_guard = guard
    comp.risk_gate = SimpleNamespace(evaluate_proposal=AsyncMock(return_value=SimpleNamespace(approved=True)))
    comp.execute_preplanned_order = AsyncMock(return_value=exec_res)
    comp.dry_run = True

    out = await comp.execute_proposal(SimpleNamespace(), proposal, account_equity=10000.0)
    assert out.executed is False and ambig_calls == ["k1"]

    comp.risk_gate = SimpleNamespace(evaluate_proposal=AsyncMock(side_effect=RuntimeError("boom before dispatch")))
    with pytest.raises(RuntimeError, match="boom before dispatch"):
        await comp.execute_proposal(SimpleNamespace(), proposal, account_equity=10000.0)
    assert rel_calls == ["k1"]


@pytest.mark.asyncio
async def test_trigger_checker_skips_already_claimed_trigger(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers trigger_checker.py: 185-188
    @asynccontextmanager
    async def _fake_tx(*, read_only: bool = False):
        yield SimpleNamespace()

    trig = SimpleNamespace(id=42, symbol="EURUSD", trigger_type="price_above", target_price=1.2)
    fake_store = MagicMock(spec=SchedulerTriggerStorePort)
    fake_store.open_tx = _fake_tx
    fake_store.claim_trigger_for_execution = AsyncMock(return_value=False)

    container = ServiceContainer.get_instance()
    had = container.has("scheduler_trigger_store")
    prev = container.get("scheduler_trigger_store") if had else None
    container.register_instance("scheduler_trigger_store", fake_store)

    from monika.application.scheduler import _trigger_actions as ta_mod

    monkeypatch.setattr(ta_mod, "validate_non_exit_trigger_with_decision_model", AsyncMock(return_value=True))
    checker = tc_mod.TriggerChecker(settings={})
    checker._expire_stale_triggers = AsyncMock(return_value=None)
    checker._get_pending_triggers = AsyncMock(return_value=[trig])
    checker._evaluate_trigger = AsyncMock(return_value=True)
    checker._fire_trigger = AsyncMock(return_value="EURUSD")
    checker.check_invalidation_conditions = AsyncMock(return_value=[])
    try:
        res = await checker.run_once()
    finally:
        if had and prev is not None:
            container.register_instance("scheduler_trigger_store", prev)
    assert res["fired"] == 0
    checker._fire_trigger.assert_not_awaited()


@pytest.mark.asyncio
async def test_trading_service_preview_invalid_paper_balance(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers trading_service_preview.py: 485->502, 490-491
    from monika.application.services.trading_service import TradingService
    from monika.core.config import settings as cfg_settings_mod

    captured_eq: list[object] = []

    async def _eval_prop(_sess, _prop, *, account_equity=None, analysis=None, is_paper=True):
        captured_eq.append(account_equity)
        return SimpleNamespace(approved=True, rejection_reasons=[])

    monkeypatch.setattr(tsp_mod, "_resolve_latest_analysis", AsyncMock(return_value=None))
    monkeypatch.setattr(cfg_settings_mod, "get_paper_trading_config", lambda _s: {"initial_balance": "not-a-float"})
    fake_rg = SimpleNamespace(settings={}, evaluate_proposal=_eval_prop)
    res_bad = await tsp_mod.preview_manual_order(
        TradingService,
        SimpleNamespace(),
        "EURUSD",
        "BUY",
        0.1,
        1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        is_paper=True,
        risk_gate=fake_rg,
    )
    monkeypatch.setattr(cfg_settings_mod, "get_paper_trading_config", lambda _s: {})
    res_none = await tsp_mod.preview_manual_order(
        TradingService,
        SimpleNamespace(),
        "EURUSD",
        "BUY",
        0.1,
        1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        is_paper=True,
        risk_gate=fake_rg,
    )
    assert res_bad.risk_gate_allowed is True and res_none.risk_gate_allowed is True
    assert captured_eq == [None, None]


@pytest.mark.asyncio
async def test_mt5_connection_process_isolation_fallthrough() -> None:
    # Covers mt5/connection.py: 630->657
    conn = mt5_conn_mod.MT5ConnectionComponent.__new__(mt5_conn_mod.MT5ConnectionComponent)
    q: asyncio.Queue[object] = asyncio.Queue()
    conn._uses_process_isolation = lambda: True
    conn._resolve_process_op = lambda _fn: None
    conn._resolve_priority = lambda _fn, p: 0 if p is None else p
    conn._default_ipc_timeout = 5.0
    conn._ensure_worker = lambda: q
    conn._queue_counter = 0
    conn._worker_generation = 0

    async def _worker() -> None:
        item = await q.get()
        fut = item[-1]
        fut.set_result("fallback-ok")

    task = asyncio.create_task(_worker())
    out = await conn._run(lambda: "x")
    await task
    assert out == "fallback-ok"


def test_mt5_order_ops_valid_margin_and_group_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers mt5/order_ops.py: 180->195, 650->654, 708->712
    fake_info = SimpleNamespace(
        visible=True,
        trade_mode=4,
        filling_mode=1,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        digits=2,
        point=0.01,
        stops_level=0,
        trade_stops_level=0,
        spread=10,
        ask=150.0,
        bid=149.9,
        trade_tick_size=0.01,
    )
    deal = {
        "ticket": 11,
        "order": 22,
        "position_id": 777,
        "symbol": "EURUSD",
        "time": 1700000000,
        "profit": 10.0,
        "volume": 0.1,
        "price": 1.1,
    }
    ord_row = {"ticket": 777, "position_id": 777, "symbol": "EURUSD", "time_setup": 1700000000, "volume_initial": 0.1}
    fake_mt5 = SimpleNamespace(
        SYMBOL_TRADE_MODE_SHORTONLY=2,
        SYMBOL_TRADE_MODE_FULL=4,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        TRADE_ACTION_DEAL=1,
        TRADE_ACTION_PENDING=5,
        ORDER_TIME_GTC=0,
        TRADE_RETCODE_DONE=10009,
        symbol_info=lambda _s: fake_info,
        symbol_info_tick=lambda _s: SimpleNamespace(bid=149.9, ask=150.0, last=149.95, time=1700000000),
        symbol_select=lambda _s, _v: True,
        order_calc_margin=lambda *_a: 100.0,
        order_check=lambda _r: SimpleNamespace(retcode=0),
        order_send=lambda _r: SimpleNamespace(retcode=10009, order=1, deal=2, price=149.9, comment="ok"),
        last_error=lambda: (0, "ok"),
        history_deals_get=lambda *a, **k: (deal,) if "group" in k else (),
        history_orders_get=lambda *a, **k: (ord_row,) if "group" in k else (),
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    monkeypatch.setattr(order_ops, "_resolve_broker_symbol", lambda s: s)

    res = order_ops._place_order("#AAPL", "sell", 1.0, None, 160.0, 130.0, "t", "MARKET")
    assert res["success"] is True
    dt = datetime(2026, 9, 1, tzinfo=timezone.utc)
    assert len(order_ops._get_deal_history(ticket=777, symbol="EURUSD", date_from=dt, date_to=dt, as_dicts=True)) == 1
    assert len(order_ops._get_order_history(ticket=777, symbol="EURUSD", date_from=dt, date_to=dt, as_dicts=True)) == 1


def test_timesfm_server_cleanup_owner_mismatch_and_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers timesfm/server.py: 612-613, 614->exit
    import atexit

    registered: list[object] = []
    monkeypatch.setattr(srv_mod, "_resolve_run_dir", lambda: tmp_path)
    monkeypatch.setattr(srv_mod, "_assert_port_available", lambda *_a: None)
    monkeypatch.setattr(srv_mod, "_init_sidecar_auth_token", lambda _d: "tok")
    monkeypatch.setattr(atexit, "register", lambda fn: registered.append(fn))
    monkeypatch.setattr(sys, "argv", ["server.py", "--host", "127.0.0.1", "--port", "8991"])

    class _FakeServer:
        def __init__(self, _cfg) -> None:
            self.should_exit = False

        def run(self) -> None:
            pid_file = tmp_path / ".sidecar.pid"
            pid_file.write_text("999999999", encoding="utf-8")

    monkeypatch.setattr(srv_mod.uvicorn, "Server", _FakeServer)
    assert srv_mod.main() == 0
    assert (tmp_path / ".sidecar.pid").exists()
    assert callable(registered[0])

    # Trigger OSError branch inside _cleanup when read_text raises
    orig_read_text = Path.read_text

    def _boom_read_text(self: Path, *a, **k):
        if self.name == ".sidecar.pid":
            raise OSError("disk fail")
        return orig_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", _boom_read_text)
    registered[0]()
    assert (tmp_path / ".sidecar.pid").exists()
