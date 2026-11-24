"""True Unmocked End-to-End (E2E) Crash Recovery, Concurrency, Kill-Switch & Chaos Tests.

Exercises:
1. Parallel double-submit race (`asyncio.gather`) against real file-backed WAL SQLite DB.
2. Mid-flight crash recovery (broker filled before DB commit -> OrderReconciler +
   IdempotencyGuard + EffectGate reconciliation with zero duplicates/phantoms).
3. Kill-switch under REAL SQLite write lock (`BEGIN IMMEDIATE` held by second connection)
   via FastAPI `POST /api/v1/kill`, proving ESTOP latch & <100ms response SLA.
4. Chaos fault injection (`NaN` tick, crossed quote `ask < bid`, future-dated VIX &
   calendar timestamps, and external LLM timeout) proving fail-closed zero-order safety.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, AsyncIterator

from httpx import ASGITransport, AsyncClient
import numpy as np
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import monika.core.paths as core_paths
import monika.core.primitives.clock as clock
from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
from monika.application.analysis.calculators.confluence_calculator import calculate_confluence
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.analysis.strategies.evidence_store import EvidenceStore
from monika.application.bootstrap import ensure_infra_ports_registered, ensure_risk_ports_registered
from monika.application.execution.execution_service import ExecutionService
from monika.application.execution.service import order_executor
from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
from monika.application.scheduler.order_reconciler import OrderReconciler
from monika.application.scheduler.position_guardian import PositionGuardian
from monika.core.container import ServiceContainer, get_container
from monika.core.security.estop import disarm_estop, is_estop_active
from monika.domain.ports import (
    RiskCollaborators,
    register_audit_ledger,
    register_data_freshness_validator,
    register_evidence_store_factory,
    register_notifier,
    register_risk_data_provider_factory,
)
from monika.domain.ports.runtime_ports import register_llm_client_factory
from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.trade_proposal import TradeProposal
from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    AssetAnalysis,
    DXYData,
    EconomicCalendar,
    FundamentalBrief,
    FVGZone,
    IdempotencyInFlight,
    NewsItem,
    Order,
    OrderBlock,
    OrderEvent,
    OrderStatus,
    Position,
    PriceOHLCV,
    RiskState,
    SRZone,
    StructureBreak,
    SwingPoint,
    SystemConfig,
    TechnicalIndicator,
    TreasuryYield,
    VIXData,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.storage.crypto_audit_ledger import CryptographicAuditLedger
from monika.interfaces.dashboard.api import app
from monika.interfaces.dashboard.routes import set_dashboard_dependencies

BASE_TS = datetime(2026, 4, 15, 14, 0, tzinfo=UTC)


class _NoopNotifier:
    async def send_info(self, text: str) -> None:
        return None

    async def send_warning(self, text: str) -> None:
        return None

    async def send_critical(self, text: str) -> None:
        return None


class _TimeoutExternalLLM:
    """External LLM boundary that stalls indefinitely until judge timeout fires."""

    async def classify_json(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        raise TimeoutError("External LLM gateway timed out")


class _ReplayExternalAdversarialLLM:
    """Deterministic Replay LLM ONLY at the external LLM HTTP client boundary."""

    async def classify_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        schema: dict[str, Any] | None = None,
        task_role: str = "adversarial_check",
        **kwargs: Any,
    ) -> dict[str, Any]:
        return {
            "strongest_counter_argument": "Minor intraday resistance near upper ADR band.",
            "hard_block": False,
            "hard_block_reason": "",
            "recommend_block": False,
            "block_reason": "",
            "overall_quality": "high",
            "quality": "high",
            "approve": True,
        }


def _chaos_settings(*, dry_run: bool = False) -> dict[str, Any]:
    return {
        "paper_trading": {"enabled": dry_run, "initial_balance": 10000.0},
        "execution": {
            "max_price_staleness_seconds": 180,
            "max_spread_multiplier": {"EURUSD": 10.0},
        },
        "trading": {
            "paper_trading": {"enabled": dry_run, "initial_balance": 10000.0},
            "dry_run": dry_run,
            "force_live_override": True,
            "auto_execute": True,
            "decision_mode": "hybrid",
            "auto_execute_min_confidence": 0.60,
            "auto_execute_min_confluence": 10,
            "mt5": {"timeframes": ["M15", "H1", "H4", "D1"], "magic": 20250101},
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_daily_drawdown_percent": 4.0,
                "max_weekly_drawdown_percent": 15.0,
                "max_portfolio_heat_pct": 8.0,
                "max_concurrent_positions": 5,
                "max_daily_trades": 5,
                "correlation_limit": 3,
                "news_window_minutes": 15,
                "min_rr_ratio": 1.5,
                "min_verifiable_confluence": 8,
                "max_score_discrepancy_allowed": 4,
                "confluence_verifier_enabled": True,
                "allow_hedging": False,
                "vix_thresholds": {"normal": 20, "caution": 25, "defensive": 30, "pause": 40},
            },
        },
    }


@asynccontextmanager
async def _crash_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, Any],
    *,
    dry_run: bool = False,
) -> AsyncIterator[dict[str, Any]]:
    db_path = tmp_path / "crash_e2e.db"
    rt_dir = tmp_path / "runtime_data"
    rt_dir.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("MONIKA_RUNTIME_DATA_DIR", str(rt_dir))
    monkeypatch.setenv("MONIKA_AUDIT_SECRET", "crash_e2e_secret")
    monkeypatch.setenv("DASHBOARD_API_KEY", "sk-e2e-admin")
    monkeypatch.delenv("DASHBOARD_API_KEYS", raising=False)
    monkeypatch.setattr(core_paths, "DATA_DIR", rt_dir)
    monkeypatch.setattr(core_paths, "get_data_dir", lambda: rt_dir)

    await db_mod.close_db()
    await db_mod.init_db()
    real_eng = db_mod.get_engine()
    real_sm = async_sessionmaker(bind=real_eng, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "_async_session_factory", real_sm)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", real_sm)
    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: real_sm)
    disarm_estop()
    order_executor._EXECUTED_ANALYSIS_IDS.clear()
    IdempotencyGuard.reset()

    orig_container = get_container()
    orig_app_container = getattr(app.state, "container", None)

    ServiceContainer.reset()
    container = get_container()
    ensure_infra_ports_registered()
    container.register("settings", settings)
    ensure_risk_ports_registered(settings)

    audit_ledger = CryptographicAuditLedger(ledger_path=tmp_path / "audit.jsonl", secret=b"crash_e2e_secret")
    register_audit_ledger(lambda: audit_ledger)
    with clock.simulated_clock(BASE_TS):
        ev_store = EvidenceStore(file_path=tmp_path / "evidence.json")
        ev_store.record_evidence(
            strategy_id="smc_fvg",
            symbol="EURUSD",
            timeframe="H1",
            data_window_end="2026-04-14",
            gross_return=1.4,
            total_trades=100,
            avg_position_size=1.0,
            max_concurrent_positions=3,
            regime_metrics={
                "ALL": {
                    "sharpe": 2.3,
                    "win_rate": 0.60,
                    "profit_factor": 1.7,
                    "trades": 100,
                    "max_drawdown_pct": 9.0,
                    "t_statistic": 3.0,
                    "is_reliable": True,
                }
            },
        )
        register_evidence_store_factory(lambda: ev_store)

    from monika.application.validation.data_validator import validate_data_freshness

    register_data_freshness_validator(validate_data_freshness)
    register_llm_client_factory(lambda task_role, cfg=None: _ReplayExternalAdversarialLLM())
    register_notifier(lambda: _NoopNotifier())

    broker = SimulatedBrokerAdapter(initial_balance=10000.0, leverage=100.0, atr_slippage_pips=0.5, settings=settings)
    broker.set_tick("EURUSD", bid=1.08494, ask=1.08506, timestamp=BASE_TS)
    risk_repo = SqlAlchemyRiskRepository(settings=settings)
    register_risk_data_provider_factory(lambda session=None, settings=None: risk_repo)

    fc_det = FlashCrashDetector(settings=settings, mt5_client=broker)
    sizer = PositionSizer(settings=settings, mt5_client=broker)
    gate = RiskGate(
        settings=settings,
        mt5_client=broker,
        flash_crash_detector=fc_det,
        data_provider=risk_repo,
        position_sizer=sizer,
        collaborators=RiskCollaborators(data_provider=risk_repo, broker_client=broker, audit_ledger=audit_ledger),
    )
    exec_svc = ExecutionService(
        settings=settings,
        mt5_client=broker,
        broker_adapter=broker,
        risk_gate=gate,
        position_sizer=sizer,
        dry_run=dry_run,
    )
    guardian = PositionGuardian(settings=settings, execution_service=exec_svc)

    container.register_instance("settings", settings)
    container.register_instance("mt5_client", broker)
    container.register_instance("broker_adapter", broker)
    container.register_instance("position_sizer", sizer)
    container.register_instance("risk_gate", gate)
    container.register_instance("execution_service", exec_svc)
    container.register_instance("position_guardian", guardian)
    app.state.container = container
    set_dashboard_dependencies(
        execution_service=exec_svc,
        mt5_client=broker,
        risk_gate=gate,
        position_guardian=guardian,
        settings=settings,
    )

    try:
        with clock.simulated_clock(BASE_TS):
            yield {
                "db_path": db_path,
                "rt_dir": rt_dir,
                "broker": broker,
                "gate": gate,
                "sizer": sizer,
                "exec_svc": exec_svc,
                "audit_ledger": audit_ledger,
            }
    finally:
        await exec_svc.aclose()
        disarm_estop()
        order_executor._EXECUTED_ANALYSIS_IDS.clear()
        IdempotencyGuard.reset()
        await db_mod.close_db()
        ensure_infra_ports_registered()
        ServiceContainer._instance = orig_container
        app.state.container = orig_app_container


async def _seed_eurusd_baseline(settings: dict[str, Any]) -> AssetAnalysis:
    """Seed valid fresh EURUSD DB market/macro state and return an actionable AssetAnalysis."""
    async with db_mod.get_write_session() as s:
        s.add(VIXData(date=BASE_TS - timedelta(hours=12), close=16.0))
        s.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.1, date=BASE_TS - timedelta(days=1)))
        s.add(TreasuryYield(tenor="10Y", yield_percent=3.8, date=BASE_TS - timedelta(days=1)))
        for idx in range(5):
            s.add(DXYData(date=BASE_TS - timedelta(days=4 - idx), close=103.5 - idx * 0.2))
        s.add(
            NewsItem(
                source="reuters",
                title="FX market baseline",
                summary="Calm liquidity",
                url="https://example.local/fx",
                published_at=BASE_TS - timedelta(minutes=20),
                fetched_at=BASE_TS - timedelta(minutes=20),
                currency_tags="USD,EUR",
                impact="LOW",
                sentiment="neutral",
            )
        )
        s.add(
            EconomicCalendar(
                event_name="Minor Speech",
                country="US",
                currency="USD",
                impact="low",
                event_time=BASE_TS + timedelta(hours=8),
                fetched_at=BASE_TS - timedelta(minutes=15),
            )
        )
        brief = FundamentalBrief(
            generated_at=BASE_TS - timedelta(minutes=10),
            valid_until=BASE_TS + timedelta(hours=4),
            content_markdown="Bullish EURUSD macro alignment",
            structured_json=json.dumps(
                {"macro_regime": "trending", "currency_bias": {"EUR": "bullish", "USD": "bearish"}}
            ),
            confidence=0.82,
            risk_sentiment="risk_on",
        )
        s.add(brief)
        s.add(
            RiskState(
                date=BASE_TS,
                starting_equity=10000.0,
                daily_pnl=0.0,
                current_drawdown=0.0,
                trading_paused=False,
            )
        )

        # Deterministic OHLCV bars + indicators across required timeframes, ending consistently at 1.08506
        rng = np.random.default_rng(42)
        target_close = 1.08506
        for tf, tf_min, count in (("M15", 15, 30), ("H1", 60, 40), ("H4", 240, 40), ("D1", 1440, 25)):
            prices: list[float] = []
            px = 1.0780
            for _ in range(count):
                px = round(px + 0.00018 + float(rng.normal(0.0, 0.00003)), 5)
                prices.append(px)
            shift = round(target_close - prices[-1], 5)
            wick = 0.0045 if tf == "D1" else 0.0003
            for i, raw_px in enumerate(prices):
                ts = BASE_TS - timedelta(minutes=tf_min * (count - i))
                adj_px = round(raw_px + shift, 5)
                s.add(
                    PriceOHLCV(
                        symbol="EURUSD",
                        timeframe=tf,
                        timestamp=ts,
                        canonical_timestamp=ts,
                        open=round(adj_px - 0.0002, 5),
                        high=round(adj_px + wick, 5),
                        low=round(adj_px - wick, 5),
                        close=adj_px,
                        volume=2000.0,
                    )
                )
            if tf in ("H1", "H4", "D1"):
                atr_str = "0.0018" if tf == "H4" else ("0.0085" if tf == "D1" else "0.0012")
                for name, val in (
                    ("ATR_14", atr_str),
                    ("EMA_20", "1.0840"),
                    ("EMA_50", "1.0810"),
                    ("RSI_14", "58.0"),
                ):
                    s.add(
                        TechnicalIndicator(
                            symbol="EURUSD",
                            timeframe=tf,
                            timestamp=BASE_TS,
                            indicator_name=name,
                            value_json=val,
                        )
                    )

        s.add(
            StructureBreak(
                symbol="EURUSD",
                timeframe="D1",
                type="BOS",
                direction="bullish",
                price=1.0850,
                formed_at=BASE_TS - timedelta(hours=4),
            )
        )
        s.add(
            StructureBreak(
                symbol="EURUSD",
                timeframe="H4",
                type="BOS",
                direction="bullish",
                price=1.0850,
                formed_at=BASE_TS - timedelta(hours=4),
            )
        )
        s.add(
            FVGZone(
                symbol="EURUSD",
                timeframe="H1",
                gap_high=1.0852,
                gap_low=1.0844,
                direction="bullish",
                formed_at=BASE_TS - timedelta(hours=2),
            )
        )
        s.add(
            OrderBlock(
                symbol="EURUSD",
                timeframe="H4",
                direction="bullish",
                price_high=1.0848,
                price_low=1.0838,
                formed_at=BASE_TS - timedelta(hours=5),
            )
        )
        s.add(
            SRZone(
                symbol="EURUSD",
                timeframe="H4",
                price_high=1.0852,
                price_low=1.0842,
                strength=3,
                last_touched=BASE_TS - timedelta(hours=1),
            )
        )
        s.add(
            SwingPoint(
                symbol="EURUSD", timeframe="H4", timestamp=BASE_TS - timedelta(hours=4), type="low", price=1.0810
            )
        )
        await s.flush()

        calc = await calculate_confluence(
            session=s,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08506,
            sl=1.08200,
            tp=1.09200,
            settings=settings,
            as_of=BASE_TS,
        )
        ana = AssetAnalysis(
            symbol="EURUSD",
            generated_at=BASE_TS,
            brief_id=brief.id,
            decision="buy",
            confidence=0.84,
            entry_zone=json.dumps({"type": "market", "price": 1.08506}),
            stop_loss=1.08200,
            take_profit=1.09200,
            invalidation="H4 close below 1.08150 invalidates bullish structure",
            invalidation_price=1.08150,
            invalidation_direction="below",
            rationale=(
                "Bullish D1 and H4 BOS structural alignment verified with active H1 FVG demand zone. "
                "VIX volatility regime and USD calendar window clear with R:R 2.27 inside ADR band."
            ),
            priced_in_score=2,
            confluence_score=max(10, min(20, int(calc.get("computed_score", 0)) + 2)),
            confluence_factors_json=json.dumps(calc.get("factors", ["smc_fvg", "d1_bos"])),
            market_regime_at_analysis="trending",
            risk_multiplier=1.0,
            decision_source="concordant",
            source_strategy_id="smc_fvg",
            price_at_analysis=1.08506,
        )
        s.add(ana)
        await s.flush()
        return ana


@pytest.mark.asyncio
async def test_parallel_double_submit_race_on_wal_sqlite_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two concurrent execution requests for the same symbol/analysis on real WAL SQLite yield strictly 1 order."""
    settings = _chaos_settings(dry_run=False)
    async with _crash_env(tmp_path, monkeypatch, settings, dry_run=False) as env:
        broker: SimulatedBrokerAdapter = env["broker"]
        gate: RiskGate = env["gate"]
        sizer: PositionSizer = env["sizer"]
        ana = await _seed_eurusd_baseline(settings)

        # Two separate ExecutionService instances competing over shared WAL SQLite DB & IdempotencyGuard
        exec_a = env["exec_svc"]
        exec_b = ExecutionService(
            settings=settings,
            mt5_client=broker,
            broker_adapter=broker,
            risk_gate=gate,
            position_sizer=sizer,
            dry_run=False,
        )
        try:

            async def _submit_via_service(svc: ExecutionService) -> Any:
                async with db_mod.get_write_session() as sess:
                    return await svc.execute_analysis(sess, ana)

            res_a, res_b = await asyncio.gather(_submit_via_service(exec_a), _submit_via_service(exec_b))
            executed_count = int(bool(res_a.executed)) + int(bool(res_b.executed))
            assert executed_count == 1
            assert len(broker.positions) == 1

            # Also verify parallel TradeProposal race through IdempotencyGuard + WAL IdempotencyInFlight
            guard = IdempotencyGuard.get_instance()
            prop = TradeProposal(
                proposal_id="race-prop-eurusd-1",
                symbol="EURUSD",
                direction="BUY",
                entry_price=1.08506,
                stop_loss=1.08200,
                take_profit=1.09200,
                lot_size=0.10,
                confluence_score=14.0,
                timestamp=BASE_TS,
                metadata={"analysis_id": ana.id, "source_strategy_id": "smc_fvg", "priced_in_score": 2},
            )
            key = guard.generate_key(prop.symbol, prop.direction, prop.entry_price, proposal_id=prop.proposal_id)
            l1, l2 = await asyncio.gather(
                guard.acquire_lock(key, prop.symbol, prop.direction),
                guard.acquire_lock(key, prop.symbol, prop.direction),
            )
            assert int(l1[0]) + int(l2[0]) == 1

            async with db_mod.get_read_session() as s:
                filled_orders = (
                    (await s.execute(select(Order).where(Order.status == OrderStatus.FILLED))).scalars().all()
                )
                open_positions = (await s.execute(select(Position).where(Position.status == "open"))).scalars().all()
                idem_rows = (await s.execute(select(IdempotencyInFlight))).scalars().all()
                assert len(filled_orders) == 1
                assert len(open_positions) == 1
                assert len(idem_rows) == 1
        finally:
            await exec_b.aclose()


@pytest.mark.asyncio
async def test_midflight_crash_recovery_reconciler_idempotency_effectgate_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Broker filled before DB commit -> EffectGate blocks new submits until OrderReconciler recovers cleanly."""
    settings = _chaos_settings(dry_run=False)
    async with _crash_env(tmp_path, monkeypatch, settings, dry_run=False) as env:
        broker: SimulatedBrokerAdapter = env["broker"]
        exec_svc: ExecutionService = env["exec_svc"]
        ana = await _seed_eurusd_baseline(settings)

        # Simulate mid-flight crash: Order placed at broker & filled (ticket 100001),
        # while DB still shows Order=SUBMITTED with 0 Position rows and EffectGate requires reconciliation.
        in_flight_order = Order(
            symbol="EURUSD",
            order_type="MARKET",
            direction="buy",
            requested_price=1.08506,
            requested_volume=0.10,
            analysis_id=ana.id,
            is_paper=False,
            source_strategy_id="smc_fvg",
            decision_source="concordant",
            status=OrderStatus.SUBMITTED,
            mt5_ticket=None,
        )
        cid_prefix = in_flight_order.client_order_id[:8]
        fill_res = await broker.submit_order(in_flight_order, comment=f"ORD#{cid_prefix}", sl=1.08200, tp=1.09200)
        assert fill_res["success"] is True
        filled_ticket = int(fill_res["ticket"])

        guard = IdempotencyGuard.get_instance()
        idem_key = guard.generate_key("EURUSD", "BUY", 1.08506, analysis_id=ana.id)
        ok_lock, _ = await guard.acquire_lock(idem_key, "EURUSD", "BUY")
        assert ok_lock is True

        async with db_mod.get_write_session() as s:
            in_flight_order.mt5_ticket = filled_ticket
            s.add(in_flight_order)
            await s.flush()
            order_id = in_flight_order.id
            assert (await s.execute(select(Position))).scalars().all() == []

        # Simulate process restart: fresh IdempotencyGuard instance + armed EffectGate
        IdempotencyGuard.reset()
        restarted_guard = IdempotencyGuard.get_instance()
        ok_reacq, reason_reacq = await restarted_guard.acquire_lock(idem_key, "EURUSD", "BUY")
        assert ok_reacq is False and reason_reacq is not None

        exec_svc.effect_gate.require_reconciliation("Process crashed between broker fill and DB commit")
        async with db_mod.get_write_session() as s:
            blocked_res = await exec_svc.execute_analysis(s, ana)
        assert blocked_res.executed is False

        # Restart OrderReconciler against real broker & WAL SQLite DB
        reconciler = OrderReconciler(
            settings=settings, broker_adapter=broker, execution_service=exec_svc, dry_run=False
        )
        stats_1 = await reconciler.reconcile_once()
        assert stats_1["orders_filled"] == 1

        # Second reconcile pass must be strictly idempotent (0 duplicates / 0 phantom fills)
        stats_2 = await reconciler.reconcile_once()
        assert stats_2["orders_filled"] == 0

        exec_svc.effect_gate.mark_reconciled()

        async with db_mod.get_read_session() as s:
            db_ord = await s.get(Order, order_id)
            assert db_ord is not None and db_ord.status == OrderStatus.FILLED
            db_events = (await s.execute(select(OrderEvent).where(OrderEvent.order_id == order_id))).scalars().all()
            assert any(e.to_status == OrderStatus.FILLED.value for e in db_events)
            db_positions = (await s.execute(select(Position))).scalars().all()
            assert len(db_positions) == 1
            assert db_positions[0].mt5_ticket == filled_ticket
            assert db_positions[0].status == "open"
            assert len(broker.positions) == 1


@pytest.mark.asyncio
async def test_kill_switch_under_real_sqlite_write_lock_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a real second connection holding BEGIN IMMEDIATE write lock, POST /api/v1/kill latches ESTOP <100ms."""
    settings = _chaos_settings(dry_run=False)
    async with _crash_env(tmp_path, monkeypatch, settings, dry_run=False) as env:
        db_path: Path = env["db_path"]
        rt_dir: Path = env["rt_dir"]
        broker: SimulatedBrokerAdapter = env["broker"]
        exec_svc: ExecutionService = env["exec_svc"]

        ana = await _seed_eurusd_baseline(settings)
        async with db_mod.get_write_session() as s:
            open_res = await exec_svc.execute_analysis(s, ana)
        assert open_res.executed is True
        assert len(broker.positions) == 1

        transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            # Verify dashboard API sees live open position cleanly before DB write lock occurs
            pre_pos = await client.get("/api/v1/positions", headers={"X-API-Key": "sk-e2e-admin"})
            assert pre_pos.status_code == 200 and len(pre_pos.json()) == 1

            # Hold a REAL SQLite write lock via a separate raw sqlite3 connection
            lock_conn = sqlite3.connect(str(db_path), timeout=0.5, isolation_level=None)
            try:
                lock_conn.execute("BEGIN IMMEDIATE")
                lock_conn.execute(
                    "INSERT INTO activity_log (timestamp, category, description, actor) VALUES (?, ?, ?, ?)",
                    (BASE_TS.isoformat(), "chaos", "Simulated long writer lock", "chaos_test"),
                )

                t0 = time.perf_counter()
                resp = await client.post("/api/v1/kill", headers={"X-API-Key": "sk-e2e-admin"})
                elapsed_ms = (time.perf_counter() - t0) * 1000.0

                assert is_estop_active() is True
                assert (rt_dir / "kill_switch.flag").exists()
                assert resp.status_code == 200
                assert len(broker.positions) == 0
                assert elapsed_ms < 100.0, (
                    f"POST /api/v1/kill took {elapsed_ms:.1f}ms under SQLite write lock (SLA <100ms)"
                )
            finally:
                lock_conn.execute("ROLLBACK")
                lock_conn.close()


@pytest.mark.asyncio
async def test_chaos_fault_injection_fail_closed_zero_orders_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inject NaN tick, crossed quote, future VIX/calendar timestamps, and LLM timeout -> 0 capital orders."""
    settings = _chaos_settings(dry_run=False)
    async with _crash_env(tmp_path, monkeypatch, settings, dry_run=False) as env:
        broker: SimulatedBrokerAdapter = env["broker"]
        gate: RiskGate = env["gate"]
        sizer: PositionSizer = env["sizer"]
        exec_svc: ExecutionService = env["exec_svc"]
        ana = await _seed_eurusd_baseline(settings)

        async with db_mod.get_read_session() as s:
            sizing = await sizer.calculate_with_session(
                session=s,
                symbol="EURUSD",
                direction="buy",
                entry_price=1.08506,
                stop_loss=1.08200,
                take_profit=1.09200,
                account_equity=10000.0,
            )

            # 1. NaN tick
            broker.current_prices["EURUSD"] = {
                "symbol": "EURUSD",
                "bid": float("nan"),
                "ask": 1.08506,
                "last": float("nan"),
                "spread": float("nan"),
                "time": BASE_TS,
            }
            v_nan_tick = await gate.evaluate(s, "EURUSD", "buy", sizing, account_equity=10000.0, analysis=ana)
            assert v_nan_tick.approved is False
            assert "max_spread" in v_nan_tick.checks_failed

            # 2. Crossed quote (ask < bid)
            broker.set_tick("EURUSD", bid=1.08600, ask=1.08400, timestamp=BASE_TS)
            v_crossed = await gate.evaluate(s, "EURUSD", "buy", sizing, account_equity=10000.0, analysis=ana)
            assert v_crossed.approved is False
            assert "max_spread" in v_crossed.checks_failed
            broker.set_tick("EURUSD", bid=1.08494, ask=1.08506, timestamp=BASE_TS)

        # 3. Future-dated VIX (point-in-time <= BASE_TS excluded -> fail-closed)
        #    + future-dated calendar fetch timestamp (>60s skew -> fail-closed)
        async with db_mod.get_write_session() as s:
            await s.execute(delete(VIXData))
            s.add(VIXData(date=BASE_TS + timedelta(hours=2), close=14.0))
            s.add(
                SystemConfig(
                    key="last_calendar_fetch_at",
                    value=(BASE_TS + timedelta(minutes=30)).isoformat(),
                )
            )
            await s.flush()

        async with db_mod.get_write_session() as s:
            v_future = await gate.evaluate(s, "EURUSD", "buy", sizing, account_equity=10000.0, analysis=ana)
            assert v_future.approved is False
            assert "vix_threshold" in v_future.checks_failed
            assert "news_window" in v_future.checks_failed

            # Full ExecutionService pipeline under skewed state must also send 0 orders
            exec_res = await exec_svc.execute_analysis(s, ana)
            assert exec_res.executed is False
            assert exec_res.risk_approved is False

        # 4. External LLM timeout -> SignalArbitrator fails closed -> AVOID (0 orders)
        llm_res = await evaluate_debate(
            client=_TimeoutExternalLLM(),
            symbol="EURUSD",
            original_context={"symbol": "EURUSD", "decision": "buy", "market_regime": "trending", "settings": settings},
            bull_claim={"thesis": "Test", "strength": 8},
            bear_dissent={"dissent": "Test", "risk_severity": 2},
        )
        assert llm_res is not None
        assert llm_res["final_decision"] in ("avoid", "wait")

        async with db_mod.get_read_session() as s:
            arb = SignalArbitrator(settings=settings)
            arb_res = await arb.arbitrate(
                session=s,
                symbol="EURUSD",
                quant_signal=None,
                llm_decision={"decision": "error", "confidence": 0.0, "risk_multiplier": 0.0},
                vix_level=16.0,
                regime_info={"regime": "trending"},
            )
            assert arb_res.decision == "avoid"
            assert arb_res.risk_multiplier == 0.0
            assert (await s.execute(select(Order))).scalars().all() == []
            assert (await s.execute(select(Position))).scalars().all() == []

        assert len(broker.positions) == 0
