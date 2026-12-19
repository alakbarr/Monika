from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import warnings
from typing import Any, Collection, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd
import polars as pl
import pytest

from monika.application.backtest.alpha_validation import _calculate_sortino, validate_alpha
from monika.application.backtest.benchmark_tracker import BenchmarkTracker
from monika.application.backtest.matrix_alignment import AlignedMarketMatrix, MatrixAlignmentEngine
from monika.application.backtest.monte_carlo_engine import MonteCarloStressTester
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.performance_metrics import compute_trade_statistics, window_days_from_trades
from monika.application.backtest.price_series import CanonicalPriceLoader
from monika.application.backtest.statistical_tests import (
    TimesFMResidualValidator,
    basel_traffic_light,
    benjamini_hochberg,
    benjamini_hochberg_adjusted_p,
    christoffersen_test,
    combinatorial_purged_splits,
    compute_factor_ic,
    compute_forward_returns,
    compute_rolling_factor_ic,
    compute_sample_moments,
    deflated_sharpe_ratio,
    detect_boundary_leakage,
    evaluate_factor_predictive_power,
    expected_max_sharpe,
    kupiec_pof_test,
    probability_of_backtest_overfitting,
    probabilistic_sharpe_ratio,
    summarize_factor_ic,
    _binom_cdf,
    _chi2_1df_pvalue,
    calculate_spearman_rank_ic,
)
from monika.application.backtest.walk_forward_engine import WalkForwardEngine
import monika.application.backtest.walk_forward_engine as wfe_mod
from monika.core.exceptions import DataQualityError
import monika.domain.ports.backtest_port as backtest_port_mod
from monika.domain.ports.backtest_port import BacktestRunRecord, BacktestTradeRecord
import monika.domain.ports.runtime_ports as runtime_ports_mod


class _DummySession:
    pass


class _StubBacktestPort:
    def __init__(
        self,
        ohlcv_by_tf: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        prior_by_tf: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        closed_trades: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.ohlcv_by_tf = ohlcv_by_tf or {}
        self.prior_by_tf = prior_by_tf or {}
        self.closed_trades = closed_trades or []

    async def get_ohlcv_bars(
        self,
        symbols: Collection[str],
        timeframe: str,
        *,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = None,
        ascending: bool = True,
        use_canonical_ts: bool = False,
    ) -> List[Dict[str, Any]]:
        if any(str(s).upper() == "EMPTY_SYM" for s in symbols):
            return []
        tf_up = timeframe.upper()
        if start_date is None and end_date is not None and not ascending:
            if tf_up in self.prior_by_tf:
                return list(self.prior_by_tf[tf_up])
        return list(self.ohlcv_by_tf.get(tf_up, []))

    async def get_closed_paper_trades(self, since: datetime, as_of: datetime) -> List[Dict[str, Any]]:
        return list(self.closed_trades)

    async def get_replay_analyses(
        self,
        start_date: datetime,
        end_date: datetime,
        *,
        symbols: Optional[Sequence[str]] = None,
        strategies: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        return []

    async def create_backtest_run(self, run_record: BacktestRunRecord) -> int:
        return 1

    async def save_backtest_run_and_trades(
        self, run_record: BacktestRunRecord, trades: Sequence[BacktestTradeRecord]
    ) -> None:
        return None

    async def query_point_in_time_records(
        self,
        model_cls: Any,
        start_win: datetime,
        effective_cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> List[Any]:
        return []


@pytest.fixture()
def port_env():
    def _install(port: Optional[_StubBacktestPort]):
        prev_bt = backtest_port_mod._BACKTEST_DATA_PORT_FACTORY
        prev_sess = runtime_ports_mod._SESSION_SCOPE_FACTORY
        backtest_port_mod.register_backtest_data_port_factory((lambda _s=None: port) if port is not None else None)

        @asynccontextmanager
        async def _scope():
            yield _DummySession()

        runtime_ports_mod.register_db_session_scope_factory(_scope)
        return prev_bt, prev_sess

    return _install


def test_benchmark_tracker_non_finite_filtering_under_min_obs() -> None:
    tracker = BenchmarkTracker("SPY")
    res = tracker.compute_metrics(
        [0.01, float("nan"), 0.02, float("inf")],
        [0.01, 0.02, float("nan"), 0.03],
    )
    assert res.benchmark_symbol == "SPY"
    assert res.beta == 0.0
    assert res.up_capture_pct == 0.0
    assert res.down_capture_pct == 0.0

    flat = tracker.compute_metrics([0.01, 0.01, 0.01], [0.0, 0.0, 0.0])
    assert flat.beta == 0.0
    assert flat.up_capture_pct == 0.0
    assert flat.down_capture_pct == 0.0


def test_performance_metrics_edge_cases() -> None:
    empty_stats = compute_trade_statistics([])
    assert empty_stats["trades"] == 0

    single_stats = compute_trade_statistics([0.02])
    assert single_stats["trades"] == 1
    assert single_stats["per_trade_sharpe"] == 0.0

    no_window_stats = compute_trade_statistics([0.02, -0.01, 0.03], window_days=None)
    assert no_window_stats["annualized_sharpe"] is None

    pos_window_stats = compute_trade_statistics([0.02, -0.01, 0.03], window_days=10.0)
    assert pos_window_stats["annualized_sharpe"] is not None

    # IEEE-754 underflow: 1e-323 > 0 yet 1e-323 / 365.25 == 0.0
    underflow_stats = compute_trade_statistics([0.02, -0.01, 0.03], window_days=1e-323)
    assert underflow_stats["annualized_sharpe"] is None

    t0 = datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2025, 1, 11, 10, 0, tzinfo=timezone.utc)
    assert window_days_from_trades([{"entry_time": None, "exit_time": None}]) is None
    assert window_days_from_trades([SimpleNamespace(entry_time=t0, exit_time=None)]) is None
    assert (
        window_days_from_trades(
            [
                {"entry_time": "2025-01-01T10:00:00+00:00", "exit_time": "2025-01-01T10:00:00+00:00"},
                {"entry_time": "invalid-date", "exit_time": 123},
            ]
        )
        is None
    )
    days = window_days_from_trades(
        [
            {"entry_time": t0, "exit_time": t1},
            SimpleNamespace(entry_time=t0 + timedelta(days=1), exit_time=None),
        ]
    )
    assert days == pytest.approx(10.0)


def test_monte_carlo_engine_modes_validation_fallback_and_shock(monkeypatch: pytest.MonkeyPatch) -> None:
    tester = MonteCarloStressTester(seed=None)
    empty = tester.simulate_trade_sequence([])
    assert empty["is_valid"] is False

    with pytest.raises(ValueError, match="non-finite"):
        tester.simulate_trade_sequence([0.01, float("nan"), 0.02, 0.01, 0.01])

    with pytest.raises(ValueError, match="fractional equity returns"):
        tester.simulate_trade_sequence([1.5, 0.01, -0.01, 0.01, 0.01])

    with pytest.raises(ValueError, match="ruin_drawdown_pct"):
        tester.simulate_trade_sequence([0.01, -0.02, 0.015, -0.005, 0.01], ruin_drawdown_pct=-0.1)

    boot = tester.simulate_trade_sequence([0.01, -0.02, 0.015, -0.005, 0.01], num_simulations=25, mode="bootstrap")
    assert boot["is_valid"] is True

    monkeypatch.setattr("monika.core.native.rust_bridge.eval_equity_paths_f64", lambda *a: None)
    monkeypatch.setattr("monika.core.native.rust_bridge.monte_carlo_simulate_f64", lambda *a, **kw: None)
    fb = MonteCarloStressTester(seed=7).simulate_trade_sequence(
        [-0.35, -0.35, 0.05, -0.35, -0.10],
        num_simulations=40,
        ruin_drawdown_pct=40.0,
        mode="permutation",
    )
    assert fb["is_valid"] is True
    assert fb["ruin_probability_pct"] > 0.0
    assert (
        MonteCarloStressTester(seed=7).simulate_trade_sequence(
            [0.01, -0.02, 0.015, -0.005, 0.01],
            num_simulations=25,
            mode="bootstrap",
        )["is_valid"]
        is True
    )
    assert (
        MonteCarloStressTester(seed=7).simulate_trade_sequence(
            [0.01, -0.02, 0.015, -0.005, 0.01],
            num_simulations=25,
            mode="block_bootstrap",
        )["is_valid"]
        is True
    )

    with pytest.raises(ValueError, match="non-finite"):
        tester.run_slippage_spread_shock_test([0.01, float("inf"), 0.01, 0.01, 0.01])

    with pytest.raises(ValueError, match="fractional equity returns"):
        tester.run_slippage_spread_shock_test([1.2, 0.01, 0.01, 0.01, 0.01])

    shock_custom = tester.run_slippage_spread_shock_test(
        [0.01, -0.005, 0.02, 0.005, 0.01],
        base_friction_pct=0.002,
        slippage_multipliers=[1.0, 2.0],
        num_simulations=25,
    )
    assert "shock_1x_slippage" in shock_custom and "shock_2x_slippage" in shock_custom

    shock_default = tester.run_slippage_spread_shock_test([0.01, 0.02, -0.005, 0.015, 0.01], num_simulations=25)
    assert len(shock_default) == 4


@pytest.mark.asyncio
async def test_matrix_alignment_edge_cases_and_db_loader(port_env) -> None:
    nan_matrix = AlignedMarketMatrix(
        timestamps=np.array([np.datetime64("2025-01-01T00:00:00")]),
        instruments=["EURUSD"],
        instrument_to_idx={"EURUSD": 0},
        open=np.array([[1.1]]),
        high=np.array([[1.2]]),
        low=np.array([[1.0]]),
        close=np.array([[np.nan]]),
        volume=np.array([[10.0]]),
    )
    assert nan_matrix.get_bar_dict(0, "EURUSD") is None
    assert nan_matrix.get_bar_dict(0, "MISSING") is None

    ts = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    pl_upper = pl.DataFrame(
        {
            "TIMESTAMP": [ts],
            "OPEN": [1.1],
            "HIGH": [1.12],
            "LOW": [1.09],
            "CLOSE": [1.11],
            "VOLUME": [100.0],
        }
    )
    pl_no_ts = pl.DataFrame({"OPEN": [1.1], "CLOSE": [1.11]})
    pd_valid = pd.DataFrame(
        {
            "timestamp": [ts + timedelta(hours=1)],
            "open": [1.2],
            "high": [1.25],
            "low": [1.18],
            "close": [1.22],
            "volume": [10.0],
        }
    )
    aligned = MatrixAlignmentEngine.align_dataframes(
        {
            "NONE_DF": None,
            "EMPTY_DF": pd.DataFrame(),
            "EMPTY_PL": pl.DataFrame(),
            "PL_NO_TS": pl_no_ts,
            "PD_SYM": pd_valid,
            "EURUSD": pl_upper,
        }
    )
    assert aligned.instruments == ("EURUSD", "PD_SYM")
    bar = aligned.get_bar_dict(0, "EURUSD")
    assert bar is not None and bar["close"] == pytest.approx(1.11)

    with pytest.raises(ValueError, match="No valid timestamps found"):
        MatrixAlignmentEngine.align_dataframes({"BAD": pl_no_ts, "EMPTY": pd.DataFrame()})

    rows_desc = [
        {"timestamp": ts + timedelta(hours=1), "open": 1.2, "high": 1.25, "low": 1.18, "close": 1.22, "volume": 50.0},
        {"timestamp": ts, "open": 1.1, "high": 1.15, "low": 1.08, "close": 1.12, "volume": None},
    ]
    prev_bt, prev_sess = port_env(_StubBacktestPort(ohlcv_by_tf={"H1": rows_desc}))
    try:
        db_mat = await MatrixAlignmentEngine.load_and_align_from_db(
            session=None,
            symbols=["EUR/USD", "EMPTY_SYM"],
            timeframe="H1",
            as_of=ts + timedelta(hours=2),
        )
        assert db_mat.instruments == ("EURUSD",)

        backtest_port_mod.register_backtest_data_port_factory(lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H1": []}))
        with pytest.raises(ValueError, match="No OHLCV records found"):
            await MatrixAlignmentEngine.load_and_align_from_db(session=None, symbols=["EURUSD"])

        backtest_port_mod.register_backtest_data_port_factory(None)
        with pytest.raises(ValueError, match="No OHLCV records found"):
            await MatrixAlignmentEngine.load_and_align_from_db(session=None, symbols=["EURUSD"])
    finally:
        backtest_port_mod.register_backtest_data_port_factory(prev_bt)
        runtime_ports_mod.register_db_session_scope_factory(prev_sess)


@pytest.mark.asyncio
async def test_canonical_price_loader_full_edges(port_env) -> None:
    loader = CanonicalPriceLoader()

    # Empty & unknown timeframe count_gaps
    assert loader.count_gaps([], "EURUSD", "H1") == (0, 0.0)
    assert loader.count_gaps([datetime(2025, 1, 1), datetime(2025, 1, 2)], "EURUSD", "M2") == (0, 0.0)

    # Overnight <=18h skip + weekend Fri->Sun skip + equity holiday skip (Good Friday 2025-04-18 + Sat + Sun)
    t_fri = datetime(2025, 1, 3, 21, 0, tzinfo=timezone.utc)
    t_sun = datetime(2025, 1, 5, 22, 0, tzinfo=timezone.utc)
    t_tue = datetime(2025, 1, 7, 16, 0, tzinfo=timezone.utc)
    t_wed = datetime(2025, 1, 8, 9, 0, tzinfo=timezone.utc)  # 17h overnight (<18h)
    gaps, _ = loader.count_gaps([t_fri, t_sun, t_tue, t_wed], "EURUSD", "H1")
    assert gaps == 1  # Sun->Tue > 18h counted; Fri->Sun and Tue->Wed overnight skipped

    # Equity CFD across Good Friday (Thu 2025-04-17 -> Mon 2025-04-21: Fri is NYSE holiday, Sat/Sun weekend)
    eq_thu = datetime(2025, 4, 17, 19, 0, tzinfo=timezone.utc)
    eq_mon = datetime(2025, 4, 21, 13, 0, tzinfo=timezone.utc)
    eq_gaps, _ = loader.count_gaps([eq_thu, eq_mon], "AAPL.NAS", "H1")
    assert eq_gaps == 0

    # Equity CFD with non-holiday open weekday skipped break path (Mon -> Thu)
    eq_open_mon = datetime(2025, 1, 6, 15, 0, tzinfo=timezone.utc)
    eq_open_thu = datetime(2025, 1, 9, 15, 0, tzinfo=timezone.utc)
    eq_open_gaps, _ = loader.count_gaps([eq_open_mon, eq_open_thu], "AAPL.NAS", "H1")
    assert eq_open_gaps == 1

    # Equity CFD with gap > 5 days (> upper bound at line 165)
    eq_gaps_far, _ = loader.count_gaps([eq_open_mon, eq_open_mon + timedelta(days=7)], "AAPL.NAS", "H1")
    assert eq_gaps_far == 1

    # Fail-closed checks: null OHLCV & missing timestamp raise DataQualityError; valid rows normalize/sort
    base = datetime(2025, 1, 6, 10, 0)  # naive intentionally
    valid_rows = [
        # reversed() puts this last; out of chronological order vs third item to trigger is_monotonic check
        {"timestamp": base + timedelta(hours=2), "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15, "volume": 10},
        {"timestamp": base + timedelta(hours=5), "open": 1.2, "high": 1.3, "low": 1.1, "close": 1.25, "volume": 10},
        {"timestamp": base + timedelta(hours=1), "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15, "volume": 10},
        {"timestamp": base, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15, "volume": 10},
    ]
    prev_bt, prev_sess = port_env(_StubBacktestPort(ohlcv_by_tf={"H1": valid_rows}))
    try:
        pdf = await loader.load_series(None, "EURUSD", "H1", min_bars=3, max_gap_pct=1.0)
        assert pdf.index.is_monotonic_increasing
        pl_df = await loader.load_series_polars(None, "EURUSD", "H1", min_bars=3, max_gap_pct=1.0)
        assert len(pl_df) == 4
        with pytest.raises(DataQualityError, match="Data gap ratio"):
            await loader.load_series(None, "EURUSD", "H1", min_bars=3, max_gap_pct=0.0)

        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H1": valid_rows[:1]})
        )
        single_pdf = await loader.load_series(None, "EURUSD", "H1", min_bars=1)
        assert len(single_pdf) == 1

        null_ohlcv_rows = [{"timestamp": base, "open": None, "high": 1.2, "low": 1.0, "close": 1.15, "volume": 10}]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H1": null_ohlcv_rows})
        )
        with pytest.raises(DataQualityError, match="None values"):
            await loader.load_series(None, "EURUSD", "H1", min_bars=1)

        missing_ts_rows = [
            {
                "timestamp": None,
                "canonical_timestamp": None,
                "open": 1.1,
                "high": 1.2,
                "low": 1.0,
                "close": 1.15,
                "volume": 10,
            }
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H1": missing_ts_rows})
        )
        with pytest.raises(DataQualityError, match="missing timestamp"):
            await loader.load_series(None, "EURUSD", "H1", min_bars=1)
    finally:
        backtest_port_mod.register_backtest_data_port_factory(prev_bt)
        runtime_ports_mod.register_db_session_scope_factory(prev_sess)


def test_alpha_validation_edge_cases() -> None:
    assert _calculate_sortino([]) == 0.0
    assert _calculate_sortino([-1e-20, 0.01]) == 10.0

    empty = validate_alpha([])
    assert empty.passed is False and empty.details == "No trades to evaluate."

    # Trade objects missing direction, covering realized_pnl / pnl_equity_pct / symbol=None default friction / lots <= 0
    tr_no_dir_1 = {"realized_pnl": 120.0}
    tr_no_dir_2 = SimpleNamespace(pnl_usd=None, realized_pnl=110.0, symbol=None, executed_lots=None)
    tr_eq_pct = SimpleNamespace(
        direction=None,
        pnl_usd=None,
        pnl_equity_pct=1.5,
        pnl_pct=None,
        commission=None,
        friction_usd=None,
        symbol=None,
        executed_lots=0.2,
    )
    tr_raw_pnl = {"pnl": 80.0, "direction": None}
    curve = [10000.0, {"equity": 10100.0}, {"value": 10200.0}, 10300.0, 10400.0, 10500.0]
    res = validate_alpha([tr_no_dir_1, tr_no_dir_2, tr_eq_pct, tr_raw_pnl], equity_curve=curve)
    assert res.directional_ok is True
    assert res.half_consistent is True
    assert res.cost_stress_ok is True

    res_exempt = validate_alpha([tr_no_dir_1], directional_bias_exempt=True)
    assert res_exempt.directional_ok is True

    with pytest.raises(ValueError, match="Invalid executed_lots"):
        validate_alpha([{"pnl_usd": 50.0, "executed_lots": 0.0}])


@pytest.mark.asyncio
async def test_walk_forward_engine_folds_and_run_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    s0 = datetime(2025, 1, 1, tzinfo=timezone.utc)

    # Short horizon fallback with large purge_days -> is_end <= start_date resets to oos_start
    short_wf = WalkForwardEngine(s0, s0 + timedelta(days=20), is_window_days=90, oos_window_days=30, purge_days=30)
    short_folds = short_wf.generate_folds()
    assert len(short_folds) == 1
    assert short_folds[0][1] == short_folds[0][2]

    # Short horizon fallback with small purge_days -> is_end > start_date
    short_wf_purged = WalkForwardEngine(
        s0, s0 + timedelta(days=20), is_window_days=90, oos_window_days=30, purge_days=2
    )
    short_purged_folds = short_wf_purged.generate_folds()
    assert len(short_purged_folds) == 1
    assert short_purged_folds[0][1] < short_purged_folds[0][2]

    # purge_days >= is_window_days -> line 121 resets is_end; tail < 7d -> line 129->131; exact end_date -> line 126
    exact_wf = WalkForwardEngine(
        s0,
        s0 + timedelta(days=25),
        is_window_days=10,
        oos_window_days=10,
        step_days=5,
        purge_days=15,
        embargo_pct=0.0,
    )
    assert len(exact_wf.generate_folds()) == 2

    short_tail_wf = WalkForwardEngine(
        s0,
        s0 + timedelta(days=24),
        is_window_days=10,
        oos_window_days=10,
        step_days=10,
        purge_days=2,
        embargo_pct=0.0,
    )
    assert len(short_tail_wf.generate_folds()) == 1

    # Mock PointInTimeBacktestEngine with `.run()` returning either BacktestRunRecord (with/without curve) or list
    class _StubEngineList:
        def __init__(self, start_date, end_date, **kwargs):
            self.start_date = start_date
            self.end_date = end_date
            self.trades: List[BacktestTradeRecord] = []

        async def run(self):
            # Fold 1 vs Fold 2 via start_date
            if self.start_date == s0:
                return [BacktestTradeRecord(symbol="EURUSD", direction="buy", pnl_usd=-500.0, pnl_pct=-5.0)]
            return [BacktestTradeRecord(symbol="EURUSD", direction="buy", pnl_usd=-600.0, pnl_pct=-6.0)]

    monkeypatch.setattr(wfe_mod, "PointInTimeBacktestEngine", _StubEngineList)
    wf_neg = WalkForwardEngine(
        s0, s0 + timedelta(days=20), is_window_days=10, oos_window_days=10, step_days=5, purge_days=0
    )
    res_neg = await wf_neg.run()
    assert res_neg.overall_wfe == 0.0

    # Zero IS return and positive OOS return + BacktestRunRecord with explicit equity_curve on record
    curve = [{"timestamp": (s0 + timedelta(days=i)).isoformat(), "equity": 10000.0 + i * 10.0} for i in range(5)]

    class _StubEngineRunRec:
        def __init__(self, start_date, end_date, **kwargs):
            self.start_date = start_date
            self.end_date = end_date
            is_is = (end_date - start_date).days >= 12
            self.trades = (
                [] if is_is else [BacktestTradeRecord(symbol="EURUSD", direction="buy", pnl_usd=500.0, pnl_pct=5.0)]
            )

        async def run(self):
            return BacktestRunRecord(
                start_date=self.start_date,
                end_date=self.end_date,
                initial_equity=10000.0,
                equity_curve=curve,
            )

    monkeypatch.setattr(wfe_mod, "PointInTimeBacktestEngine", _StubEngineRunRec)
    wf_zero = WalkForwardEngine(
        s0, s0 + timedelta(days=20), is_window_days=15, oos_window_days=5, step_days=5, purge_days=0
    )
    res_zero = await wf_zero.run()
    assert res_zero.overall_wfe == 1.0

    # Engine with non-list equity_curve falling back to None & positive IS return (is_ann_ret > 0)
    class _StubEnginePos:
        def __init__(self, start_date, end_date, **kwargs):
            self.start_date = start_date
            self.end_date = end_date
            self.equity_curve = "invalid-curve" if (end_date - start_date).days >= 12 else list(curve)
            is_is = (end_date - start_date).days >= 12
            self.trades = [
                BacktestTradeRecord(symbol="EURUSD", direction="buy", pnl_usd=(500.0 if is_is else 250.0), pnl_pct=2.5)
            ]

        async def run(self):
            return BacktestRunRecord(
                start_date=self.start_date,
                end_date=self.end_date,
                initial_equity=10000.0,
                equity_curve=None,
            )

    monkeypatch.setattr(wfe_mod, "PointInTimeBacktestEngine", _StubEnginePos)
    wf_pos = WalkForwardEngine(
        s0, s0 + timedelta(days=20), is_window_days=15, oos_window_days=5, step_days=5, purge_days=0
    )
    res_pos = await wf_pos.run()
    assert res_pos.overall_wfe > 0.0

    # Also test engine with list equity_curve directly on is_engine (198->200)
    class _StubEngineDirectCurve(_StubEnginePos):
        def __init__(self, start_date, end_date, **kwargs):
            super().__init__(start_date, end_date, **kwargs)
            self.equity_curve = list(curve)

    monkeypatch.setattr(wfe_mod, "PointInTimeBacktestEngine", _StubEngineDirectCurve)
    res_dc = await wf_pos.run()
    assert res_dc.overall_wfe > 0.0


def test_statistical_tests_comprehensive(monkeypatch: pytest.MonkeyPatch) -> None:
    # PSR / DSR / sample moments
    assert probabilistic_sharpe_ratio(observed_sr=5.0, benchmark_sr=0.0, n_obs=50, skew=10.0, excess_kurt=-10.0) == 1.0
    assert (
        probabilistic_sharpe_ratio(observed_sr=1.0, benchmark_sr=2.0, n_obs=10**40, skew=10.0, excess_kurt=-10.0) >= 0.0
    )
    # Direct se < 1e-12 branch via huge n_obs and tiny var_term
    assert (
        probabilistic_sharpe_ratio(observed_sr=0.5, benchmark_sr=1.0, n_obs=10**30, skew=100.0, excess_kurt=-10.0)
        == 0.0
    )
    assert expected_max_sharpe(5, sr_std=0.0) == 0.0
    assert deflated_sharpe_ratio(1.0, n_trials=1, n_obs=50) > 0.0
    assert compute_sample_moments([0.01, 0.02]) == (0.0, 0.0, 0.0, 0.0)
    assert benjamini_hochberg([]) == []
    assert benjamini_hochberg_adjusted_p([]) == []

    # PBO validation & pure NumPy fallback
    with pytest.raises(ValueError, match="2-dimensional"):
        probability_of_backtest_overfitting(np.array([1.0, 2.0]))
    assert probability_of_backtest_overfitting(np.ones((20, 1)))["n_combinations"] == 0
    assert probability_of_backtest_overfitting(np.ones((3, 3)), n_partitions=5)["status"] == "insufficient_partitions"

    monkeypatch.setattr("monika.core.native.rust_bridge.cscv_pbo_from_chunks_f64", lambda *a: None)
    rng = np.random.default_rng(11)
    mat_sub = rng.normal(0.0, 0.01, size=(40, 3))
    res_sub = probability_of_backtest_overfitting(mat_sub, n_partitions=8, max_combinations=5)
    assert res_sub["n_combinations"] == 5

    # Constant matrix triggers valid_oos empty branch (line 301)
    const_mat = np.zeros((20, 3))
    res_const = probability_of_backtest_overfitting(const_mat, n_partitions=4, max_combinations=10)
    assert res_const["median_oos_rank"] == pytest.approx(0.5)

    # Factor IC + Newey-West
    idx = pd.date_range("2025-01-01", periods=40, freq="h")
    prices = pd.Series(np.linspace(100.0, 120.0, 40), index=idx)
    factor = pd.Series(np.linspace(1.0, 40.0, 40), index=idx)
    with pytest.raises(ValueError, match="horizon must be > 0"):
        compute_forward_returns(prices, horizon=0)
    fwd = compute_forward_returns(prices, horizon=1)
    assert compute_factor_ic(factor.iloc[:3], fwd.iloc[:3]) == 0.0
    assert compute_factor_ic(factor, fwd, method="pearson") != 0.0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        assert compute_factor_ic(pd.Series([1.0] * 10), pd.Series([1.0] * 10), method="pearson") == 0.0
    assert calculate_spearman_rank_ic(factor, fwd) != 0.0
    roll = compute_rolling_factor_ic(factor, fwd, window=15, method="pearson")
    roll_nan = compute_rolling_factor_ic(pd.Series([1.0, np.nan] * 20), pd.Series([1.0, 2.0] * 20), window=15)
    assert roll_nan.isna().all()
    summary_short = summarize_factor_ic(pd.Series([0.1, 0.2]))
    assert summary_short["p_value"] == 1.0
    summary_full = evaluate_factor_predictive_power(factor, prices, forward_bars=1)
    assert "ic_mean" in summary_full
    _ = summarize_factor_ic(roll.dropna(), horizon=3)

    # CPCV & boundary leakage
    splits = list(combinatorial_purged_splits(30, n_splits=5, n_test_splits=2, embargo_pct=0.05, purge_bars=1))
    assert len(splits) > 0
    assert detect_boundary_leakage(np.array([]), np.array([1, 2])) is False
    assert detect_boundary_leakage(np.array([0, 1]), np.array([2]), max_horizon=2) is True
    assert detect_boundary_leakage(np.array([0]), np.array([10]), max_horizon=2) is False

    # Kupiec, Christoffersen, binomial CDF & Basel
    assert _chi2_1df_pvalue(0.0) == 1.0
    with pytest.raises(ValueError, match="total_observations"):
        kupiec_pof_test(0, 0)
    with pytest.raises(ValueError, match="target_alpha"):
        kupiec_pof_test(0, 10, target_alpha=1.0)
    with pytest.raises(ValueError, match="exceptions"):
        kupiec_pof_test(11, 10)
    assert kupiec_pof_test(0, 100).lr_stat > 0.0
    assert kupiec_pof_test(10, 10).lr_stat > 0.0
    assert kupiec_pof_test(3, 100).n_exceptions == 3

    assert christoffersen_test(np.array([0])).p_value == 1.0
    assert christoffersen_test(np.zeros(10, dtype=int)).p_value == 1.0
    ch = christoffersen_test(np.array([0, 1, 1, 0, 1, 0, 0, 1, 0, 0]))
    assert ch.lr_ind_stat >= 0.0

    assert _binom_cdf(-1, 10, 0.1) == 0.0
    assert _binom_cdf(10, 10, 0.1) == 1.0
    assert _binom_cdf(2, 10, 0.0) == 1.0
    assert _binom_cdf(2, 10, 1.0) == 0.0
    assert basel_traffic_light(2, 250, 0.01) == "GREEN"
    assert basel_traffic_light(6, 250, 0.01) == "YELLOW"
    assert basel_traffic_light(12, 250, 0.01) == "RED"
    assert basel_traffic_light(0, 100, 0.01) == "GREEN"
    assert basel_traffic_light(4, 100, 0.01) == "YELLOW"
    assert basel_traffic_light(10, 100, 0.01) == "RED"

    # TimesFMResidualValidator
    assert TimesFMResidualValidator.validate_residuals([1.0], [1.0, 2.0]).status == "ERROR"
    assert TimesFMResidualValidator.validate_residuals([1.0] * 10, [0.5] * 10).status == "ERROR"

    # Zero residuals -> Durbin-Watson NaN; constant non-zero error -> Ljung-Box NaN
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        assert TimesFMResidualValidator.validate_residuals([1.0] * 20, [1.0] * 20).status == "ERROR"
        assert TimesFMResidualValidator.validate_residuals(np.full(20, 2.0), np.ones(20)).status == "ERROR"

    # Positive autocorrelation & small n triggering valid_lags fallback ([10, 12] all >= n//2)
    trend_res = np.linspace(1.0, 20.0, 20)
    pos = TimesFMResidualValidator.validate_residuals(trend_res, np.zeros(20), lags=[15, 20])
    assert pos.dw_verdict == "POSITIVE_AUTOCORRELATION"
    assert pos.exploitable_alpha_remaining is True

    # Negative autocorrelation (alternating +1, -1)
    alt = np.array([1.0 if i % 2 == 0 else -1.0 for i in range(30)])
    neg = TimesFMResidualValidator.validate_residuals(alt, np.zeros(30))
    assert neg.dw_verdict == "NEGATIVE_AUTOCORRELATION"

    # White noise residual passing both DW (1.4 <= DW <= 2.6) and Ljung-Box (p >= 0.05)
    wn = np.random.default_rng(1).normal(0.0, 1.0, size=60)
    ok_wn = TimesFMResidualValidator.validate_residuals(wn, np.zeros(len(wn)))
    assert ok_wn.status == "SUCCESS"
    assert ok_wn.is_white_noise is True
    assert "PASS" in ok_wn.recommendation

    import statsmodels.stats.diagnostic as sm_diag

    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    monkeypatch.setattr(sm_diag, "acorr_ljungbox", lambda *a, **kw: pd.DataFrame())
    empty_lb = TimesFMResidualValidator.validate_residuals(wn, np.zeros(60))
    assert empty_lb.status == "ERROR"

    def _boom(*a, **kw):
        raise RuntimeError("diag failed")

    monkeypatch.setattr(sm_diag, "acorr_ljungbox", _boom)
    err_lb = TimesFMResidualValidator.validate_residuals(wn, np.zeros(60))
    assert err_lb.status == "ERROR"


@pytest.mark.asyncio
async def test_outcome_evaluator_full_branches(port_env, monkeypatch: pytest.MonkeyPatch) -> None:
    ev = OutcomeEvaluator(
        settings={"backtest": {"friction_profiles": {"CUSTOMUSD": {"spread_pips": 2.0, "slippage_pips": 0.4}}}}
    )
    assert ev.friction_profile["CUSTOMUSD"]["spread_pips"] == 2.0

    # get_contract_size all asset branches + unknown error + affixes spec branch
    assert OutcomeEvaluator.get_contract_size("XBRUSD") == 1000.0
    assert OutcomeEvaluator.get_contract_size("XAGUSD") == 5000.0
    assert OutcomeEvaluator.get_contract_size("ETHUSD") == 10.0
    assert OutcomeEvaluator.get_contract_size("US30") == 1.0
    assert OutcomeEvaluator.get_contract_size("US500") == 10.0
    assert OutcomeEvaluator.get_contract_size("AAPL.NAS") == 100.0
    assert OutcomeEvaluator.get_contract_size("EURUSD.m") > 0.0
    with pytest.raises(ValueError, match="Unknown instrument spec"):
        OutcomeEvaluator.get_contract_size("UNKNOWN_INSTR_XYZ")

    # _get_volatility helpers guard paths & _calculate_outcome fail-closed invalid executed_lots
    assert ev._get_volatility_slippage(None, 0.5, 0.0001) == 0.5
    assert ev._get_volatility_spread_multiplier(None, 0.0) == 1.0
    with pytest.raises(ValueError, match="Invalid executed_lots"):
        ev._calculate_outcome(
            SimpleNamespace(symbol="EURUSD", direction="buy", entry_price=1.1, stop_loss=1.09, executed_lots=0.0),
            datetime(2025, 1, 6, 12, 0, tzinfo=timezone.utc),
            1.1,
            "timeout",
        )

    port = _StubBacktestPort(
        closed_trades=[
            {"symbol": None, "slippage_applied": 1.0},
            {"symbol": "EURUSD", "slippage_applied": None},
            {"symbol": "EURUSD", "slippage_applied": 0.8},
            {"symbol": "GBPUSD", "slippage_applied": 0.9},
            {"symbol": "GBPUSD", "slippage_applied": 0.9},
            {"symbol": "GBPUSD", "slippage_applied": 0.9},
            {"symbol": "GBPUSD", "slippage_applied": 0.9},
            {"symbol": "GBPUSD", "slippage_applied": 0.9},
        ]
    )
    prev_bt, prev_sess = port_env(port)
    try:
        prof = await ev.calibrate_from_db(_DummySession())
        assert prof["GBPUSD"]["slippage_pips"] == pytest.approx(0.9)

        # simulate_risk_gate branches
        base_trade = SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_time=datetime(2025, 1, 6, 10, 0),  # naive
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            executed_lots=0.1,
        )
        assert (await ev.simulate_risk_gate(base_trade, risk_gate=None))[0] is True

        class _FakeGate:
            def __init__(self, approved=True, min_rr=1.5, max_spread=60.0, explode=False):
                self.approved = approved
                self.min_rr_ratio = min_rr
                self.max_spread_pips = max_spread
                self.explode = explode

            async def evaluate(self, **kwargs):
                if self.explode:
                    raise RuntimeError("gate crash")
                return SimpleNamespace(approved=self.approved, rejection_reasons=["denied by risk gate"])

        bad_lots = SimpleNamespace(**{**base_trade.__dict__, "executed_lots": 0.0})
        ok_bad_lots, _ = await ev.simulate_risk_gate(bad_lots, _FakeGate())
        assert ok_bad_lots is False

        ok_approved, _ = await ev.simulate_risk_gate(base_trade, _FakeGate(approved=True, min_rr=1.0))
        assert ok_approved is True

        ok_plain_gate, _ = await ev.simulate_risk_gate(
            base_trade, SimpleNamespace(min_rr_ratio=1.0, max_spread_pips=60.0)
        )
        assert ok_plain_gate is True

        ok_denied, msg_denied = await ev.simulate_risk_gate(base_trade, _FakeGate(approved=False))
        assert ok_denied is False and "denied by risk gate" in msg_denied

        # Gate exception -> falls through to R:R / zero-dist / spread checks
        zero_sl = SimpleNamespace(**{**base_trade.__dict__, "stop_loss": 1.1000})
        assert (await ev.simulate_risk_gate(zero_sl, _FakeGate(explode=True)))[0] is False
        low_rr = SimpleNamespace(**{**base_trade.__dict__, "take_profit": 1.1010})
        assert (await ev.simulate_risk_gate(low_rr, _FakeGate(explode=True, min_rr=2.0)))[0] is False
        assert (await ev.simulate_risk_gate(base_trade, _FakeGate(explode=True, max_spread=0.1)))[0] is False
        assert (await ev.simulate_risk_gate(base_trade, _FakeGate(explode=True, min_rr=1.0)))[0] is True

        # evaluate_trade: risk_gate rejection & approval + explicit overrides + H4->H1 fallback + swap error
        rej_out = await ev.evaluate_trade(base_trade, risk_gate=_FakeGate(approved=False))
        assert rej_out["exit_reason"] == "risk_gate_rejected"

        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(
                ohlcv_by_tf={
                    "M15": [
                        {
                            "timestamp": datetime(2025, 1, 6, 11, 0, tzinfo=timezone.utc),
                            "open": 1.10,
                            "high": 1.101,
                            "low": 1.099,
                            "close": 1.1005,
                            "volume": 10,
                        },
                        {
                            "timestamp": datetime(2025, 1, 6, 11, 15, tzinfo=timezone.utc),
                            "open": 1.1005,
                            "high": 1.101,
                            "low": 1.099,
                            "close": 1.1002,
                            "volume": 10,
                        },
                    ],
                    "H1": [
                        {
                            "timestamp": datetime(2025, 1, 6, 11, 0, tzinfo=timezone.utc),
                            "open": 1.10,
                            "high": 1.101,
                            "low": 1.099,
                            "close": 1.1005,
                            "volume": 10,
                        }
                    ],
                }
            )
        )
        ok_override = await ev.evaluate_trade(
            base_trade,
            risk_gate=SimpleNamespace(min_rr_ratio=1.0, max_spread_pips=60.0),
            exit_mode="custom_mode",
            timeframe="M15",
            max_holding_hours=10,
            apply_costs=False,
        )
        assert ok_override["exit_reason"] == "timeout"

        # Non-H1 request with empty H4 -> H1 fallback
        h4_fallback_out = await ev.evaluate_trade(base_trade, timeframe="H4", apply_costs=False)
        assert h4_fallback_out["exit_reason"] == "timeout"

        # R-trailing ratchet mode (ai_r_ratchet in R_TRAILING_MODES, != metals_m15_be65) loops across 2 M15 bars
        lbo_out = await ev.evaluate_trade(base_trade, exit_mode="ai_r_ratchet", apply_costs=False)
        assert lbo_out["exit_reason"] == "timeout"

        # evaluate_trade: equity fallback D1 + no_data
        backtest_port_mod.register_backtest_data_port_factory(lambda _s=None: _StubBacktestPort())
        eq_trade = SimpleNamespace(
            symbol="AAPL.NAS",
            direction="buy",
            entry_time=datetime(2025, 1, 6, 15, 0, tzinfo=timezone.utc),
            entry_price=200.0,
            stop_loss=195.0,
            take_profit=210.0,
            executed_lots=1.0,
        )
        no_data_out = await ev.evaluate_trade(eq_trade)
        assert no_data_out["exit_reason"] == "no_data"

        # evaluate_trade: invalid entry_equity fail-closed
        bad_eq_trade = SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_time=datetime(2025, 1, 6, 10, 0, tzinfo=timezone.utc),
            entry_price=1.1000,
            stop_loss=1.0900,
            take_profit=1.1200,
            executed_lots=0.1,
            entry_equity=-100.0,
        )
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(
                ohlcv_by_tf={
                    "H1": [
                        {
                            "timestamp": datetime(2025, 1, 6, 11, 0, tzinfo=timezone.utc),
                            "open": 1.10,
                            "high": 1.105,
                            "low": 1.089,
                            "close": 1.091,
                            "volume": 100.0,
                        }
                    ]
                }
            )
        )
        with pytest.raises(ValueError, match="invalid entry_equity"):
            await ev.evaluate_trade(bad_eq_trade, apply_costs=False)

        # evaluate_trade: weekend gap SL BUY & SELL + sl_hit&tp_hit + sl_hit + tp_hit + Guardian Friday close
        fri_dt = datetime(2025, 1, 10, 21, 0, tzinfo=timezone.utc)  # Friday >= 20:00
        # Guardian skip losing Friday bar then BUY SL+TP same bar with gap open < effective_sl
        bars_buy = [
            {"timestamp": fri_dt, "open": 1.1000, "high": 1.1020, "low": 1.0960, "close": 1.0990, "volume": 10},
            {
                "timestamp": fri_dt + timedelta(hours=49),
                "open": 1.0900,
                "high": 1.1200,
                "low": 1.0890,
                "close": 1.0920,
                "volume": 10,
            },
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H1": bars_buy})
        )
        buy_gap = SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_time=fri_dt - timedelta(hours=1),
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1150,
            executed_lots=0.1,
            entry_equity=10000.0,
        )
        out_buy_gap = await ev.evaluate_trade(buy_gap, simulate_guardian=True, apply_costs=True)
        assert out_buy_gap["exit_reason"] == "sl_hit"
        assert out_buy_gap["exit_price"] == pytest.approx(1.0900)
        assert out_buy_gap["pnl_equity_pct"] is not None

        # Guardian Friday profitable close
        bars_fri_profit = [
            {"timestamp": fri_dt, "open": 1.1000, "high": 1.1050, "low": 1.0990, "close": 1.1040, "volume": 10},
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H1": bars_fri_profit})
        )
        out_fri_win = await ev.evaluate_trade(buy_gap, simulate_guardian=True, apply_costs=False)
        assert out_fri_win["exit_reason"] == "friday_close"

        # SELL: SL+TP ambiguity, SL gap open > SL, TP hit, timeout
        sell_trade = SimpleNamespace(
            symbol="EURUSD",
            direction="sell",
            entry_time=datetime(2025, 1, 6, 10, 0, tzinfo=timezone.utc),
            entry_price=1.1000,
            stop_loss=1.1050,
            take_profit=1.0900,
            executed_lots=0.1,
        )
        for bar, exp_reason, exp_gap in [
            (
                {
                    "timestamp": datetime(2025, 1, 6, 11, 0, tzinfo=timezone.utc),
                    "open": 1.1080,
                    "high": 1.1090,
                    "low": 1.0890,
                    "close": 1.1000,
                    "volume": 10,
                },
                "sl_hit",
                1.1080,
            ),
            (
                {
                    "timestamp": datetime(2025, 1, 6, 11, 0, tzinfo=timezone.utc),
                    "open": 1.1020,
                    "high": 1.1060,
                    "low": 1.0990,
                    "close": 1.1030,
                    "volume": 10,
                },
                "sl_hit",
                1.1050,
            ),
            (
                {
                    "timestamp": datetime(2025, 1, 6, 11, 0, tzinfo=timezone.utc),
                    "open": 1.0980,
                    "high": 1.0990,
                    "low": 1.0880,
                    "close": 1.0890,
                    "volume": 10,
                },
                "tp_hit",
                1.0900,
            ),
            (
                {
                    "timestamp": datetime(2025, 1, 6, 11, 0, tzinfo=timezone.utc),
                    "open": 1.1000,
                    "high": 1.1010,
                    "low": 1.0990,
                    "close": 1.1005,
                    "volume": 10,
                },
                "timeout",
                1.1005,
            ),
        ]:
            backtest_port_mod.register_backtest_data_port_factory(
                lambda _s=None, b=bar: _StubBacktestPort(ohlcv_by_tf={"H1": [b]})
            )
            res_s = await ev.evaluate_trade(sell_trade, apply_costs=False)
            assert res_s["exit_reason"] == exp_reason
            assert res_s["exit_price"] == pytest.approx(exp_gap)

        # Custom strategies: asia_brk_metals (M15 R_TRAILING_MODES -> max_hold_12h + friday_close),
        # metals_h4_ema20_trail (H4 with prior bars warmup, BUY & SELL ratchet),
        # connors_rsi2_equity (D1 SMA5 exit & max_hold_d1),
        # hybrid AI discretionary decision_source -> H1 fallback when M15 missing
        m15_t0 = datetime(2025, 1, 6, 10, 0, tzinfo=timezone.utc)
        m15_bars = [
            {
                "timestamp": m15_t0 + timedelta(hours=1),
                "open": 2000.0,
                "high": 2015.0,
                "low": 1995.0,
                "close": 2010.0,
                "volume": 50,
            },
            {
                "timestamp": m15_t0 + timedelta(hours=13),
                "open": 2010.0,
                "high": 2012.0,
                "low": 2005.0,
                "close": 2008.0,
                "volume": 50,
            },
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"M15": m15_bars})
        )
        asia_trade = SimpleNamespace(
            symbol="XAUUSD",
            direction="buy",
            entry_time=m15_t0,
            entry_price=2000.0,
            stop_loss=1990.0,
            take_profit=2050.0,
            executed_lots=0.1,
            source_strategy_id="asia_brk_metals",
        )
        out_asia = await ev.evaluate_trade(asia_trade, apply_costs=True)
        assert out_asia["exit_reason"] == "max_hold_12h"

        # Hybrid AI source ("ai_confluence") + M15 missing -> falls back to H1
        ev_hybrid = OutcomeEvaluator(settings={"trading": {"decision_mode": "hybrid"}})
        hybrid_trade = SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_time=m15_t0,
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1040,
            executed_lots=0.1,
            decision_source="ai_confluence",
        )
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(
                ohlcv_by_tf={
                    "H1": [
                        {
                            "timestamp": m15_t0 + timedelta(hours=1),
                            "open": 1.10,
                            "high": 1.1045,
                            "low": 1.099,
                            "close": 1.104,
                            "volume": 10,
                        }
                    ]
                }
            )
        )
        out_hybrid = await ev_hybrid.evaluate_trade(hybrid_trade, apply_costs=False)
        assert out_hybrid["exit_reason"] == "tp_hit"

        # H4 EMA20 trail: <14 trs_window warmup skip + >=14 warmup BUY/SELL with cand updated vs skipped
        h4_fwd_warmup = [
            {
                "timestamp": m15_t0 + timedelta(hours=4),
                "open": 2000.0,
                "high": 2003.0,
                "low": 1995.0,
                "close": 2001.0,
                "volume": 50,
            },
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H4": h4_fwd_warmup}, prior_by_tf={"H4": []})
        )
        donch_buy = SimpleNamespace(
            symbol="XAUUSD",
            direction="buy",
            entry_time=m15_t0,
            entry_price=2000.0,
            stop_loss=1990.0,
            take_profit=2100.0,
            executed_lots=0.1,
            source_strategy_id="metals_donchian_trend",
        )
        await ev.evaluate_trade(donch_buy, apply_costs=False)

        h4_prior = [
            {
                "timestamp": m15_t0 - timedelta(hours=4 * (i + 1)),
                "open": 2000.0,
                "high": 2004.0,
                "low": 1996.0,
                "close": 2000.0 + i * 0.2,
                "volume": 50,
            }
            for i in range(25)
        ]
        h4_fwd_buy = [
            # Bar 1: small high (< 1.2 * init_sl_dist)
            {
                "timestamp": m15_t0 + timedelta(hours=4),
                "open": 2000.0,
                "high": 2005.0,
                "low": 1998.0,
                "close": 2002.0,
                "volume": 50,
            },
            # Bar 2: large high (>= 1.2 * 10 = 12), close=1995 so cand (~1998) < b_close is False
            {
                "timestamp": m15_t0 + timedelta(hours=8),
                "open": 2002.0,
                "high": 2020.0,
                "low": 1994.0,
                "close": 1995.0,
                "volume": 50,
            },
            # Bar 3: large high and high close=2025 so cur_sl ratchets up cleanly
            {
                "timestamp": m15_t0 + timedelta(hours=12),
                "open": 1995.0,
                "high": 2026.0,
                "low": 1994.0,
                "close": 2025.0,
                "volume": 50,
            },
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H4": h4_fwd_buy}, prior_by_tf={"H4": h4_prior})
        )
        await ev.evaluate_trade(donch_buy, apply_costs=False)

        h4_fwd_sell = [
            # Bar 1: small move down (< 1.2 * 12)
            {
                "timestamp": m15_t0 + timedelta(hours=4),
                "open": 2000.0,
                "high": 2004.0,
                "low": 1995.0,
                "close": 1998.0,
                "volume": 50,
            },
            # Bar 2: large move down, close=2010 > cand (~2004) so cand > b_close is False
            {
                "timestamp": m15_t0 + timedelta(hours=8),
                "open": 1998.0,
                "high": 2011.0,
                "low": 1980.0,
                "close": 2010.0,
                "volume": 50,
            },
            # Bar 3: large move down, low close=1982 -> ratchets SL down cleanly
            {
                "timestamp": m15_t0 + timedelta(hours=12),
                "open": 2005.0,
                "high": 2006.0,
                "low": 1978.0,
                "close": 1982.0,
                "volume": 50,
            },
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"H4": h4_fwd_sell}, prior_by_tf={"H4": h4_prior})
        )
        donch_sell = SimpleNamespace(
            **{**donch_buy.__dict__, "direction": "sell", "stop_loss": 2012.0, "take_profit": 1950.0}
        )
        await ev.evaluate_trade(donch_sell, apply_costs=False)

        # connors_rsi2_equity: first bar on entry_time/same NY date -> eq_days_held unchanged, second bar triggers SMA5
        d1_t0 = datetime(2025, 1, 6, 15, 0, tzinfo=timezone.utc)
        d1_prior = [
            {
                "timestamp": d1_t0 - timedelta(days=i + 1),
                "open": 200.0,
                "high": 202.0,
                "low": 198.0,
                "close": 200.0,
                "volume": 100,
            }
            for i in range(6)
        ]
        d1_fwd_sma = [
            {"timestamp": d1_t0, "open": 199.0, "high": 199.5, "low": 198.5, "close": 199.0, "volume": 100},
            {
                "timestamp": d1_t0 + timedelta(days=1),
                "open": 200.0,
                "high": 203.0,
                "low": 199.0,
                "close": 202.5,
                "volume": 100,
            },
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"D1": d1_fwd_sma}, prior_by_tf={"D1": d1_prior})
        )
        connors_buy = SimpleNamespace(
            symbol="AAPL.NAS",
            direction="buy",
            entry_time=d1_t0,
            entry_price=200.0,
            stop_loss=180.0,
            take_profit=230.0,
            executed_lots=1.0,
            source_strategy_id="connors_rsi2_equity",
        )
        out_sma = await ev.evaluate_trade(connors_buy, apply_costs=False)
        assert out_sma["exit_reason"] == "equity_sma5_d1"

        d1_fwd_hold = [
            {
                "timestamp": d1_t0 + timedelta(days=i),
                "open": 199.0,
                "high": 199.5,
                "low": 198.5,
                "close": 199.0,
                "volume": 100,
            }
            for i in range(1, 10)
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"D1": d1_fwd_hold}, prior_by_tf={"D1": d1_prior})
        )
        out_hold = await ev.evaluate_trade(connors_buy, apply_costs=False)
        assert out_hold["exit_reason"] == "max_hold_d1"

        # Swap estimation exception falls back cleanly to swap_cost_usd == 0.0
        async def _swap_boom(*args, **kwargs):
            raise RuntimeError("swap service unavailable")

        monkeypatch.setattr("monika.domain.market.swap_estimator.estimate_swap_cost", _swap_boom)
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _StubBacktestPort(ohlcv_by_tf={"D1": d1_fwd_sma}, prior_by_tf={"D1": d1_prior})
        )
        out_swap_err = await ev.evaluate_trade(connors_buy, apply_costs=True)
        assert out_swap_err["swap_cost_usd"] == 0.0
    finally:
        backtest_port_mod.register_backtest_data_port_factory(prev_bt)
        runtime_ports_mod.register_db_session_scope_factory(prev_sess)
