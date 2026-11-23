"""Wave 2 Regression & Hypothesis Property Tests for Backtest Accounting, Friction, and Look-Ahead Parity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st

import monika.core.primitives.clock as clock
from monika.application.backtest.benchmark_tracker import BenchmarkTracker
from monika.application.backtest.isolated_strategy_harness import ZeroLookaheadSliceSession
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.performance_metrics import compute_trade_statistics
from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine
from monika.application.backtest.report_generator import ReportGenerator
from monika.core.telemetry.run_card import BacktestRunCard, CostAssumptions, QuantitativeMetrics
from monika.domain.execution.market_friction import (
    CryptoFriction,
    EquityFriction,
    FuturesFriction,
    MarketFrictionModel,
)


@given(
    net_usd=st.floats(min_value=-5000.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    entry_equity=st.floats(min_value=100.0, max_value=1_000_000.0, allow_nan=False, allow_infinity=False),
    entry_price=st.floats(min_value=0.1, max_value=100_000.0, allow_nan=False, allow_infinity=False),
    lots=st.floats(min_value=0.01, max_value=50.0, allow_nan=False, allow_infinity=False),
)
@hyp_settings(max_examples=50)
def test_pnl_equity_pct_matches_usd_over_equity_property(net_usd, entry_equity, entry_price, lots):
    breakdown = MarketFrictionModel.compute_pnl_breakdown(
        net_usd=net_usd,
        entry_price=entry_price,
        lots=lots,
        contract_size=100_000.0,
        entry_equity=entry_equity,
    )
    expected_eq_pct = round((net_usd / entry_equity) * 100.0, 4)
    assert breakdown["pnl_equity_pct"] == pytest.approx(expected_eq_pct, abs=1e-4)


def test_market_friction_dynamic_jpy_pip_value():
    pip_val_140 = MarketFrictionModel.pip_value_per_lot("USDJPY", 0.01, 100_000.0, exit_price=140.0)
    pip_val_160 = MarketFrictionModel.pip_value_per_lot("USDJPY", 0.01, 100_000.0, exit_price=160.0)
    assert pip_val_140 == pytest.approx(1000.0 / 140.0, rel=1e-6)
    assert pip_val_160 == pytest.approx(1000.0 / 160.0, rel=1e-6)
    assert pip_val_140 != pip_val_160


def test_futures_friction_unknown_symbol_fails_closed():
    with pytest.raises(KeyError):
        FuturesFriction.get_spec("UNKNOWN_FUT_XYZ")


def test_crypto_and_equity_friction_guards():
    with pytest.raises(ValueError):
        CryptoFriction.check_liquidation(entry_price=0.0, current_price=100.0, action="buy")
    assert EquityFriction.quantize_shares(250.0, allow_odd_lots=False) == 200


def test_outcome_evaluator_fails_closed_on_zero_lots_and_uses_cur_sl_for_gap():
    ev = OutcomeEvaluator(apply_costs=False)
    bad_trade = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1150,
        executed_lots=0.0,
    )
    with pytest.raises(ValueError):
        ev._calculate_outcome(bad_trade, datetime(2026, 1, 5, 12, 0, tzinfo=UTC), 1.0950, "sl_hit")

    # Weekend gap check must compare bar.open against active cur_sl (e.g. trailed BE SL 1.1020)
    trailed_trade = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1200,
        executed_lots=1.0,
        entry_equity=10_000.0,
    )
    gap_bar = SimpleNamespace(open=1.1010, high=1.1030, low=1.1005, close=1.1015)
    out = ev._calculate_outcome(
        trailed_trade,
        datetime(2026, 1, 5, 0, 0, tzinfo=UTC),
        1.1020,
        "be_sl_hit",
        bar=gap_bar,
        apply_costs=False,
        current_sl=1.1020,
    )
    assert out["exit_price"] == 1.1010


def test_report_generator_never_inflates_per_trade_sharpe_when_dates_missing():
    run = SimpleNamespace(
        mode="quant",
        initial_equity=10_000.0,
        final_equity=10_000.0,
        start_date=None,
        end_date=None,
    )
    trades = [
        SimpleNamespace(symbol="EURUSD", pnl_usd=100.0, pnl_pct=1.0),
        SimpleNamespace(symbol="EURUSD", pnl_usd=120.0, pnl_pct=1.2),
        SimpleNamespace(symbol="EURUSD", pnl_usd=-50.0, pnl_pct=-0.5),
    ]
    curve = [
        {"timestamp": None, "equity": 10_000.0},
        {"timestamp": None, "equity": 10_100.0},
        {"timestamp": None, "equity": 10_220.0},
        {"timestamp": None, "equity": 10_170.0},
    ]
    rep = ReportGenerator(run=run, trades=trades, equity_curve=curve)
    rep.calculate_metrics()
    assert run.sharpe_ratio == 0.0


def test_zero_lookahead_slice_session_fails_closed_on_unparseable_filter():
    sess = ZeroLookaheadSliceSession({}, as_of_time=datetime(2026, 1, 5, tzinfo=UTC), symbol="EURUSD")

    class _BadTimeStmt:
        selected_columns = []

        def compile(self, **kwargs):
            return "SELECT * FROM price_ohlcv WHERE price_ohlcv.timestamp <= 'not-a-valid-iso-timestamp'"

    with pytest.raises(RuntimeError, match="fail-closed"):
        import asyncio

        asyncio.run(sess.execute(_BadTimeStmt()))


def test_pit_engine_fails_closed_when_risk_gate_init_fails():
    with patch("monika.domain.risk.risk_gate.RiskGate", side_effect=RuntimeError("gate_broken")):
        with pytest.raises(RuntimeError, match="fail-closed"):
            PointInTimeBacktestEngine(
                start_date=datetime(2026, 1, 1, tzinfo=UTC),
                end_date=datetime(2026, 1, 10, tzinfo=UTC),
                settings={"backtest": {"enforce_risk_gate": True}},
            )


def test_benchmark_tracker_and_run_card_and_simulated_clock():
    tracker = BenchmarkTracker(benchmark_symbol="XAUUSD")
    m = tracker.compute_metrics([0.01, -0.005, 0.02], [0.0, 0.0, 0.0])
    assert m.beta == 0.0
    assert m.up_capture_pct == 0.0
    assert m.down_capture_pct == 0.0

    card = BacktestRunCard(
        run_id="bt_1",
        strategy_name="asia_brk_metals",
        git_commit="abc123",
        created_at="2026-11-21T00:00:00Z",
        symbols=["XAUUSD"],
        timeframe="M15",
        start_date="2026-01-01",
        end_date="2026-06-01",
        data_fingerprint="deadbeef",
        cost_assumptions=CostAssumptions(),
        metrics=QuantitativeMetrics(sharpe_ratio=1.8, total_trades=45),
    ).finalize()
    assert card.verify() is True

    t1 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    t2 = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
    with clock.simulated_clock(t1):
        assert clock.now() == t1
        with clock.simulated_clock(t2):
            assert clock.now() == t2
        assert clock.now() == t1
    assert clock.is_simulated() is False


def test_performance_metrics_enforces_min_t_stat_for_reliability():
    # 35 tiny-mean high-variance trades -> t_stat < 2.0 -> is_reliable must be False
    returns = [0.001 if i % 2 == 0 else -0.0009 for i in range(35)]
    stats = compute_trade_statistics(returns, window_days=120.0)
    assert abs(stats["t_statistic"]) < 2.0
    assert stats["is_reliable"] is False


def test_resample_candles_python_fallback_when_rust_unavailable():
    from unittest.mock import patch

    from monika.application.analysis.strategies.base_strategy import CandleDict
    from monika.application.backtest.isolated_strategy_harness import resample_candles

    base = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)
    h1 = [
        CandleDict(
            {
                "timestamp": int((base + timedelta(hours=k)).timestamp()),
                "time": base + timedelta(hours=k),
                "open": 1.1000 + k * 0.0001,
                "high": 1.1010 + k * 0.0001,
                "low": 1.0990 + k * 0.0001,
                "close": 1.1005 + k * 0.0001,
                "volume": 100.0,
            }
        )
        for k in range(8)
    ]
    with patch("monika.core.native.rust_bridge.resample_candles_f64", side_effect=RuntimeError("rust_disabled")):
        h4 = resample_candles(h1, factor=4)
    assert len(h4) == 2
    assert h4[0]["open"] == pytest.approx(1.1000)
    assert h4[0]["close"] == pytest.approx(1.1008)


def test_report_generator_auto_computes_benchmark_comparison_and_gap_counter():
    from types import SimpleNamespace

    from monika.application.backtest.price_series import CanonicalPriceLoader
    from monika.application.backtest.report_generator import ReportGenerator

    start = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
    trades = [
        SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_time=start + timedelta(days=k),
            exit_time=start + timedelta(days=k, hours=4),
            pnl_pct=0.8 if k % 2 == 0 else -0.3,
            pnl_usd=80.0 if k % 2 == 0 else -30.0,
            pnl_equity_pct=0.8 if k % 2 == 0 else -0.3,
        )
        for k in range(10)
    ]
    run = SimpleNamespace(initial_equity=10000.0, max_drawdown_pct=0.0)
    rg = ReportGenerator(
        run=run,
        trades=trades,
        start_date=start,
        end_date=start + timedelta(days=11),
        benchmark_returns=[0.002] * 11,
        benchmark_symbol="US500",
    )
    rg.calculate_metrics()
    assert rg.benchmark_metrics is not None
    assert "beta" in rg.benchmark_metrics

    loader = CanonicalPriceLoader()
    # Two H1 bars 3 hours apart -> 1 gap
    gaps, ratio = loader.count_gaps([start, start + timedelta(hours=3)], symbol="EURUSD", timeframe="H1")
    assert gaps == 1
    assert ratio == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_isolated_harness_parity_mode_routes_through_sizing_and_risk_gate():
    from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
    from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness

    class _FailClosedStrat(EdgeStrategy):
        strategy_id = "unexempt_test_strat"
        execution_timeframe = "H1"
        applicable_symbols = {"EURUSD"}

        async def evaluate(self, session, symbol, settings, **kwargs):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction="buy",
                valid=True,
                confidence=0.82,
                entry_price=1.1000,
                stop_loss=1.0950,
                take_profit=1.1100,
            )

    class _DummyStrat(EdgeStrategy):
        strategy_id = "asia_brk_metals"
        execution_timeframe = "H1"
        applicable_symbols = {"EURUSD"}

        async def evaluate(self, session, symbol, settings, **kwargs):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction="buy",
                valid=True,
                confidence=0.82,
                entry_price=1.1000,
                stop_loss=1.0950,
                take_profit=1.1100,
                meta={"macro_gate_exempt": True},
            )

    base = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)
    candles = [
        CandleDict(
            {
                "timestamp": int((base + timedelta(hours=k)).timestamp()),
                "time": base + timedelta(hours=k),
                "open": 1.1000,
                "high": 1.1150 if k >= 22 else 1.1020,
                "low": 1.0980,
                "close": 1.1010,
                "volume": 100.0,
            }
        )
        for k in range(35)
    ]
    # 1. With no macro context in session=None and non-exempt strategy, RiskGate fails closed (0 trades)
    harness_fc = IsolatedStrategyBacktestHarness(
        strategy=_FailClosedStrat,
        symbol="EURUSD",
        settings={"trading": {"paper_trading": {"enabled": True}}},
        parity_mode=True,
        initial_equity=10000.0,
    )
    fc_metrics = await harness_fc._run_simulation_on_candles(candles)
    assert fc_metrics.total_trades == 0

    # 2. Orthogonal macro-exempt strategy passes RiskGate -> parity_mode sizes & executes
    harness = IsolatedStrategyBacktestHarness(
        strategy=_DummyStrat,
        symbol="EURUSD",
        settings={"trading": {"paper_trading": {"enabled": True}}},
        parity_mode=True,
        initial_equity=10000.0,
    )
    metrics = await harness._run_simulation_on_candles(candles)
    assert metrics.total_trades >= 1
