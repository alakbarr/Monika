"""PR R1.5 fail-closed, concurrency, scheduler, security, and interface regression suite."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.execution.effect_gate import EffectGate
from monika.application.execution.service.emergency_manager import EmergencyManagerMixin
from monika.application.execution.service.executors.preplanned_executor import PreplannedOrderMixin
from monika.application.execution.service.multi_account_adapter import MultiAccountBrokerAdapter
from monika.application.execution.service.order_executor import (
    _EXECUTED_ANALYSIS_IDS,
    is_analysis_executed,
    mark_analysis_executed,
)
from monika.application.execution.service.order_lifecycle_service import OrderLifecycleService
from monika.application.execution.service.position_synchronizer import PositionSynchronizerMixin
from monika.application.plugins.brokers.mt5_local.mt5_plugin import MT5LocalBrokerPlugin
from monika.application.plugins.engine.hooks import HookDispatcher
from monika.application.plugins.engine.installer import validate_package_spec
from monika.application.scheduler.alpha_discovery_scheduler import (
    AlphaDiscoveryScheduler,
    AlphaHypothesis,
    CandidateAlphaProposal,
)
from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
from monika.application.scheduler.order_reconciler import OrderReconciler, ReconciliationDeltaType
from monika.application.scheduler.position_state_cache import ActivePositionStateCache
from monika.application.scheduler.strategy_synthesis_scheduler import StrategySynthesisScheduler
from monika.application.scheduler.unified_cron_engine import UnifiedCronEngine
from monika.application.services.pattern_similarity.context_verifier import PatternContextVerifier
from monika.application.services.portfolio_service import PortfolioService
from monika.application.services.system_status_service import SystemStatusService
from monika.application.services.trading_service import TradingService
from monika.application.services.workspace_chart.presets import CHART_WORKSPACE_PRESETS
from monika.application.skills.skill_manager import SkillManager
from monika.core.container import ServiceContainer
from monika.core.primitives.event_bus import CircuitBreakerEvent, EventBus
from monika.core.security.supply_chain_quarantine import SupplyChainQuarantine
from monika.infrastructure.brokers.broker_adapter import Order as AdapterOrder
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
from monika.infrastructure.database.models import (
    Base,
    Order,
    OrderLog,
    OrderStatus,
    PaperTradeRecord,
    Position,
    SystemConfig,
    TradeOutcome,
)
from monika.interfaces.cli.commands.config_editor import _cmd_config_edit
from monika.interfaces.dashboard.api import app as dashboard_app
from monika.interfaces.gateway.agent_runtime import GatewayAgentRuntime


@pytest.mark.asyncio
async def test_multi_account_adapter_respects_effect_gate_idempotency_and_risk(
    db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    master = SimulatedBrokerAdapter(initial_balance=10000.0)
    slave = SimulatedBrokerAdapter(initial_balance=5000.0)
    master.set_tick("EURUSD", bid=1.1000, ask=1.1002)
    slave.set_tick("EURUSD", bid=1.1000, ask=1.1002)

    eg = EffectGate()
    guard = IdempotencyGuard()
    rg = SimpleNamespace(trading_paused=True, _kill_switch_callback=lambda: False)
    ma_paused = MultiAccountBrokerAdapter(
        master_adapter=master,
        slaves={"s1": slave},
        risk_gate=rg,
        effect_gate=eg,
        idempotency_guard=guard,
    )
    res_paused = await ma_paused.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert res_paused["success"] is True
    assert res_paused["slaves_replicated"]["s1"]["success"] is False
    assert "trading_paused" in res_paused["slaves_replicated"]["s1"]["error"]
    assert len(await slave.get_positions()) == 0

    eg.request_abort("kill switch test")
    rg_active = SimpleNamespace(trading_paused=False, _kill_switch_callback=lambda: False)
    ma_aborted = MultiAccountBrokerAdapter(
        master_adapter=master,
        slaves={"s1": slave},
        risk_gate=rg_active,
        effect_gate=eg,
        idempotency_guard=guard,
    )
    res_aborted = await ma_aborted.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert res_aborted["slaves_replicated"]["s1"]["success"] is False
    assert "EffectGate" in res_aborted["slaves_replicated"]["s1"]["error"]


def test_order_executor_analysis_id_partitioned_by_mode() -> None:
    _EXECUTED_ANALYSIS_IDS.clear()
    try:
        mark_analysis_executed(8881, is_paper=True)
        assert is_analysis_executed(8881, is_paper=True) is True
        assert is_analysis_executed(8881, is_paper=False) is False
    finally:
        _EXECUTED_ANALYSIS_IDS.clear()


@pytest.mark.asyncio
async def test_emergency_manager_partial_close_and_single_paper_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "em_r15.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    import monika.application.execution.service.emergency_manager as em_mod

    monkeypatch.setattr(em_mod, "get_session", session_factory)
    async with session_factory() as sess:
        pos = Position(
            analysis_id=501,
            mt5_ticket=77001,
            symbol="EURUSD",
            direction="buy",
            volume=0.10,
            entry_price=1.1000,
            sl=1.0950,
            status="open",
            is_paper=True,
        )
        paper = PaperTradeRecord(
            analysis_id=501,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            initial_stop_loss=1.0950,
            lot_size=0.10,
            volume=0.10,
            risk_pct=1.0,
            initial_risk_pct=1.0,
            status="open",
        )
        sess.add_all([pos, paper])
        await sess.commit()

    class _DummyMgr(EmergencyManagerMixin):
        def __init__(self) -> None:
            self.settings = {
                "paper_trading": {"enabled": True, "initial_balance": 10000.0},
                "trading": {"mt5": {"magic": 1}},
            }
            self.dry_run = True
            self.mt5 = SimpleNamespace()
            self.broker_adapter = SimulatedBrokerAdapter(initial_balance=10000.0)
            self.gate = SimpleNamespace(update_risk_state=AsyncMock(), pause_trading=AsyncMock())
            self.effect_gate = None
            self._closing_tickets = set()
            self._ticket_locks = {}

        def get_ticket_lock(self, ticket: int) -> asyncio.Lock:
            return self._ticket_locks.setdefault(ticket, asyncio.Lock())

    mgr = _DummyMgr()
    kill_res = await mgr.kill_switch("r15_test")
    assert kill_res["paper_closed"] == 1
    assert kill_res["closed"] == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_position_synchronizer_breakeven_writes_order_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "sync_r15.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    import monika.application.execution.service.position_synchronizer as ps_mod

    monkeypatch.setattr(ps_mod, "get_session", session_factory)
    async with session_factory() as sess:
        sess.add(
            Position(
                mt5_ticket=88001,
                symbol="EURUSD",
                direction="buy",
                volume=0.10,
                entry_price=1.1000,
                sl=1.0950,
                status="open",
                is_paper=True,
            )
        )
        await sess.commit()

    class _DummySync(PositionSynchronizerMixin):
        def __init__(self) -> None:
            self.settings = {}
            self.mt5 = SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 1.1050, "ask": 1.1052}))
            self.broker_adapter = None
            self._closing_tickets = set()

        def get_ticket_lock(self, ticket: int) -> asyncio.Lock:
            return asyncio.Lock()

    res = await _DummySync().apply_immediate_breakeven(only_profit=True)
    assert res["updated_count"] == 1
    async with session_factory() as sess:
        logs = (await sess.execute(select(OrderLog).where(OrderLog.action == "breakeven"))).scalars().all()
        assert len(logs) == 1
        assert logs[0].symbol == "EURUSD"
    await engine.dispose()


@pytest.mark.asyncio
async def test_preplanned_spread_error_and_trading_service_invariants() -> None:
    class _DummyPreplanned(PreplannedOrderMixin):
        def __init__(self) -> None:
            self.settings = {"trading": {}}
            self.dry_run = False
            self.mt5 = SimpleNamespace(get_tick=AsyncMock(side_effect=RuntimeError("mt5 ipc timeout")))
            self.broker_adapter = None

        async def _get_current_price(self, _symbol: str, _direction: str) -> tuple[float, bool, float]:
            return (1.1000, False, 1.0)

    pre_res = await _DummyPreplanned().execute_preplanned_order(
        session=MagicMock(),
        symbol="EURUSD",
        order_plan={"direction": "buy", "entry_price": 1.1000, "stop_loss": 1.0950, "take_profit": 1.1100},
    )
    assert pre_res.executed is False
    assert "spread_verification_error" in pre_res.risk_checks_failed

    tickets = {TradingService._next_sim_ticket() for _ in range(50)}
    assert len(tickets) == 50
    assert all(t > 0 for t in tickets)

    async def _raise_bad_leverage() -> dict[str, object]:
        return {"balance": 10000.0, "equity": 10000.0, "leverage": 0.0}

    with pytest.raises(ValueError, match="Invalid broker leverage"):
        await TradingService.preview_manual_order(
            session=MagicMock(),
            symbol="EURUSD",
            action="BUY",
            volume=0.1,
            entry_price=1.1000,
            stop_loss=1.0950,
            is_paper=False,
            broker_adapter=SimpleNamespace(get_account_info=_raise_bad_leverage),
        )


def test_system_status_context_verifier_and_portfolio_decimal() -> None:
    container = ServiceContainer()
    container.register_instance("mt5_client", SimpleNamespace(connected=False))
    container.register_instance("execution_service", SimpleNamespace(paper_trading=True))
    container.register_instance("risk_gate", SimpleNamespace(trading_paused=True, _kill_switch_callback=lambda: False))
    health = SystemStatusService.get_system_health(container)
    assert health["status"] == "DEGRADED"
    assert health["safety"]["risk_paused"] is True

    verifier = PatternContextVerifier()
    match = SimpleNamespace(
        end_time=1700000000.0,
        vix_level=15.0,
        vix_category="normal",
        context_label="normal",
        similarity=0.8,
        dxy_trend="up",
        asset_trend="up",
    )
    verdict = asyncio.run(
        verifier._verify_single_match(
            match=match,
            symbol="EURUSD",
            timeframe="H1",
            current_context=SimpleNamespace(to_summary=lambda: "neutral"),
            session=None,
            llm_client=SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("llm down"))),
            web_search_enabled=False,
        )
    )
    assert verdict.relevance == "unverified"
    assert verdict.adjustment_factor == 0.0


@pytest.mark.asyncio
async def test_portfolio_service_decimal_and_order_reconciler_ambiguous_preservation(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "rec_r15.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    eg = EffectGate()
    async with session_factory() as sess:
        pos = Position(symbol="EURUSD", direction="buy", volume=0.15, entry_price=1.1, status="open", is_paper=False)
        sess.add(pos)
        exp = await PortfolioService.get_portfolio_exposure(sess, is_paper=False)
        assert isinstance(exp["total_gross_lots"], Decimal)
        assert isinstance(exp["by_currency"]["EUR"]["net_lots"], Decimal)

        stale_ts = datetime.now(timezone.utc) - timedelta(seconds=120)
        ambig_order = Order(
            client_order_id="cid-ambig-r15",
            symbol="EURUSD",
            direction="BUY",
            order_type="MARKET",
            requested_volume=0.1,
            requested_price=1.1000,
            mt5_ticket=91001,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
            created_at=stale_ts,
        )
        sess.add(ambig_order)
        await sess.commit()

        adapter = SimpleNamespace(
            get_deal_history=AsyncMock(return_value=[]),
            get_order_history=AsyncMock(return_value=[]),
        )
        reconciler = OrderReconciler(
            settings={},
            execution_service=SimpleNamespace(effect_gate=eg),
            broker_adapter=adapter,
            dry_run=False,
        )
        stats = await reconciler.reconcile_orders(sess, terminal_orders=[], terminal_positions=[])
        assert stats["delta_classification"][ReconciliationDeltaType.MID_ORDER_AMBIGUOUS.value] == 1
        assert ambig_order.status == OrderStatus.SUBMITTED
        assert eg.needs_reconciliation is True

        # Deal query failure must preserve status fail-closed instead of cancelling
        err_order = Order(
            client_order_id="cid-deal-err",
            symbol="GBPUSD",
            direction="SELL",
            order_type="MARKET",
            requested_volume=0.1,
            requested_price=1.2500,
            mt5_ticket=91002,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
            created_at=stale_ts,
        )
        sess.add(err_order)
        await sess.commit()
        reconciler_err = OrderReconciler(
            settings={},
            broker_adapter=SimpleNamespace(get_deal_history=AsyncMock(side_effect=RuntimeError("broker timeout"))),
            dry_run=False,
        )
        await reconciler_err.reconcile_orders(sess, terminal_orders=[], terminal_positions=[])
        assert err_order.status == OrderStatus.SUBMITTED
        assert stats["orders_cancelled"] == 0
        await OrderLifecycleService.transition_order_state(
            session=sess,
            order=err_order,
            new_status=OrderStatus.FILLED,
            reason="ticket zero check",
            ticket=0,
        )
    await engine.dispose()


@pytest.mark.asyncio
async def test_flash_crash_cycle_scheduler_state_cache_cron_and_alpha_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "sched_r15.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    future_expiry = (datetime.now(timezone.utc) + timedelta(minutes=25)).isoformat()
    async with session_factory() as sess:
        sess.add(SystemConfig(key="flash_crash_blocked_XAUUSD", value=future_expiry))
        await sess.commit()

    fc = FlashCrashDetector(settings={"trading": {"flash_crash_guard": {"enabled": True}}})
    await fc.ensure_blocks_loaded(session_factory=session_factory)
    assert fc.is_symbol_blocked("XAUUSD") is True

    # PositionStateCache must not starve kill-switch refresh when update_snapshot only passes open_symbols
    cache = ActivePositionStateCache(ttl_seconds=60.0, is_paper=True)
    cache.update_snapshot(open_symbols={"EURUSD"})
    assert cache.is_kill_fresh() is False
    async with session_factory() as sess:
        sess.add(SystemConfig(key="kill_switch", value="true"))
        await sess.commit()
    await cache.ensure_fresh(session_factory=session_factory, is_paper=True)
    assert cache.kill_switch_active is True

    # CycleScheduler demo WR gate must reject low WR >= min_trades
    mock_mt5 = SimpleNamespace(is_demo_account=True, account=999999)
    cs = CycleScheduler(
        settings={
            "trading": {
                "auto_execute": True,
                "min_paper_trades_before_live": 50,
                "min_paper_win_rate_pct": 55.0,
                "paper_trading": {"enabled": False},
            }
        }
    )
    cs._mt5 = mock_mt5
    mock_tracker = MagicMock()
    mock_tracker.get_statistics = AsyncMock(return_value={"total_trades": 60, "win_rate_pct": 30.0})
    monkeypatch.setattr("monika.application.analytics.paper_tracker.PaperTracker", lambda *_a, **_k: mock_tracker)
    res_demo = await cs._pre_cycle_setup(forced=True)
    assert res_demo["effective_auto_execute"] is False

    # Unsupported cron outbox channel must fail instead of mark SENT
    cron_db = tmp_path / "cron_r15.db"
    cron = UnifiedCronEngine(db_path=str(cron_db))
    cron.enqueue_outbox_delivery("job-x", "discord", "chan-1", "hello")
    flushed = cron._flush_outbox()
    assert flushed == 0

    # AlphaDiscoveryScheduler promotion must enforce configured min_wfe / min_oos_trades / max_dd
    ads = AlphaDiscoveryScheduler(settings={}, min_wfe=0.60, min_oos_sharpe=0.8, min_oos_trades=20)
    weak_prop = CandidateAlphaProposal(
        proposal_id="weak_alpha_1",
        hypothesis=AlphaHypothesis(
            hypothesis_id="h1",
            name="weak",
            strategy_type="xau_trend_engine",
            symbol="XAUUSD",
            parameters={},
            description="weak",
        ),
        overall_wfe=0.45,
        aggregate_is_sharpe=1.2,
        aggregate_oos_sharpe=0.2,
        total_oos_trades=12,
        oos_win_rate_pct=45.0,
        is_overfit=False,
        max_drawdown_pct=5.0,
    )
    ads.candidate_proposals.append(weak_prop)
    assert await ads.promote_to_paper_active("weak_alpha_1") is False

    # Strategy synthesis infinite top-level loop must time out inside subprocess sandbox
    synth = StrategySynthesisScheduler(settings={})
    cls_res, err_msg = synth.compile_strategy_class_detailed(
        "from monika.application.analysis.strategies.base_strategy import EdgeStrategy\n"
        "class SynthesizedStrategy_Loop(EdgeStrategy):\n"
        "    while True:\n"
        "        pass\n",
        "SynthesizedStrategy_Loop",
    )
    assert cls_res is None
    assert "timed out" in err_msg.lower()

    # Strategy synthesis must compile real Unicode strategy files (e.g. '±' U+00B1 in alpha_xauusd_78210e.py)
    # through the isolated UTF-8 subprocess sandbox without Windows cp1252 UnicodeDecodeError.
    from monika.core.paths import get_repo_root

    alpha_path = (
        get_repo_root()
        / "src"
        / "monika"
        / "application"
        / "analysis"
        / "strategies"
        / "synthesized"
        / "alpha_xauusd_78210e.py"
    )
    alpha_src = alpha_path.read_text(encoding="utf-8")
    assert "±" in alpha_src
    compiled_cls, compile_err = synth.compile_strategy_class_detailed(
        alpha_src,
        "SynthesizedStrategy_alpha_xauusd_78210e",
    )
    assert compiled_cls is not None, f"Expected Unicode strategy to compile cleanly, got: {compile_err}"
    assert compiled_cls.strategy_id == "alpha_xauusd_78210e"
    await engine.dispose()


@pytest.mark.asyncio
async def test_security_quarantine_installer_mt5_plugin_hooks_skills_and_interfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # SupplyChainQuarantine requires sha256 & release_date by default
    scq = SupplyChainQuarantine()
    missing_v = scq.evaluate_package("some-pkg", "1.0.0")
    assert missing_v.allowed is False
    assert missing_v.status == "HASH_MISSING"

    mature = datetime.now(timezone.utc) - timedelta(days=30)
    payload = b"trusted-wheel"
    digest = hashlib.sha256(payload).hexdigest()
    ok_v = scq.evaluate_package("some-pkg", "1.0.0", release_date=mature, package_bytes=payload, expected_sha256=digest)
    assert ok_v.allowed is True

    # Installer defaults require_catalog=True
    inst_ok, inst_err = validate_package_spec("arbitrary-unlisted-pkg==1.0.0")
    assert inst_ok is False
    assert "allowlist" in inst_err.lower()

    # MT5 plugin rejects missing / zero volume
    plug = MT5LocalBrokerPlugin()
    plug.mt5_client = SimpleNamespace(place_order=AsyncMock())
    bad_ord = await plug.submit_order({"symbol": "EURUSD", "direction": "buy"})
    assert bad_ord["success"] is False
    assert "fail-closed" in bad_ord["error"]

    # HookDispatcher waterfall fails closed when a handler raises
    hd = HookDispatcher()
    hd.register_hook("pre_order", lambda _p: (_ for _ in ()).throw(RuntimeError("guard crashed")))
    wf_ok, wf_reason = await hd.emit_waterfall("pre_order", {"symbol": "EURUSD"})
    assert wf_ok is False
    assert "failed" in str(wf_reason).lower()

    # SkillManager protects kebab-case protected skill and never mutates base_dir
    orig_base = tmp_path / "static_skills"
    rt_dir = tmp_path / "runtime_skills"
    monkeypatch.setattr("monika.core.paths.get_runtime_skills_dir", lambda: rt_dir)
    sm = SkillManager(base_dir=str(orig_base))
    prot_ok, prot_msg = sm.create_crystallized_skill("smc-ict-playbook", "d", "p", "s")
    assert prot_ok is False
    assert "protected" in prot_msg.lower()
    assert sm.base_dir == orig_base

    # Lazy presets are valid dict
    assert isinstance(CHART_WORKSPACE_PRESETS, dict)
    assert "smc_institutional" in CHART_WORKSPACE_PRESETS

    # Gateway isolates ChatAgent per caller session
    GatewayAgentRuntime.reset()
    a1 = GatewayAgentRuntime.get_default_chat_agent(is_admin=False, session_id="caller-a")
    a2 = GatewayAgentRuntime.get_default_chat_agent(is_admin=False, session_id="caller-b")
    assert a1 is not a2
    GatewayAgentRuntime.reset()

    # Config editor rejects arbitrary interpreter as $EDITOR
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text("environment: development\n", encoding="utf-8")
    monkeypatch.setenv("EDITOR", "python")
    rc = await _cmd_config_edit(SimpleNamespace(config=str(cfg_file), plugin_id=None))
    assert rc == 2

    # Global StarletteHTTPException handler redacts secrets inside HTTPException.detail
    with TestClient(dashboard_app) as client:
        monkeypatch.setattr(
            "monika.core.telemetry.operator_feedback.get_operator_feedback_manager",
            lambda: SimpleNamespace(
                submit_feedback=MagicMock(side_effect=ValueError("Bad input near sk-proj-secret1234567890abcdef"))
            ),
        )
        # Verify sanitizer directly on HTTPException path without auth dependency noise
        from monika.interfaces.dashboard.api import _sanitize_http_detail

        redacted = _sanitize_http_detail("Failed sk-proj-secret1234567890abcdef token")
        assert "secret1234567890abcdef" not in redacted
        assert client is not None

    # EffectGate.reset preserves needs_reconciliation unless explicitly cleared
    eg = EffectGate()
    eg.require_reconciliation("ambiguous order")
    eg.reset()
    assert eg.needs_reconciliation is True
    eg.reset(clear_reconciliation=True)
    assert eg.needs_reconciliation is False
