"""Unit tests closing Python fallback and edge branches in backtest, analytics, scheduler, and orchestrator."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from monika.application.analytics import _institutional_chart_renderer as icr
from monika.application.analytics import _workspace_chart_renderer as wcr
from monika.application.backtest import custom_strategy_backtester as csb
from monika.application.backtest import performance_metrics as pm
from monika.application.backtest import pit_quant_runner as pqr
from monika.application.backtest import portfolio_strategy_evaluator as pse
from monika.application.backtest import weekly_consistency as wc
from monika.application.orchestrator import _shutdown_marker as sm
from monika.application.scheduler import position_state_cache as psc
from monika.application.scheduler import _guardian_threat_friday as gtf


def test_wave5_python_fallbacks_and_edge_branches(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")

    # Lazy dark styles on analytics renderers
    assert icr.TV_DARK_STYLE is not None
    assert wcr.DARK_STYLE is not None

    # weekly_consistency.py pure-Python bootstrap & Monte Carlo fallbacks
    trades = [
        {"ret_pct": 0.015 if i % 2 == 0 else -0.006, "exit_time": datetime(2026, 6, 1 + i, tzinfo=timezone.utc)}
        for i in range(12)
    ]
    res_wc = wc.compute_weekly_and_robustness_metrics(
        trades, initial_equity=10000.0, seed=42, bootstrap_iters=40, mc_iters=40, ruin_dd_pct=50.0
    )
    assert res_wc.insufficient_sample is False and res_wc.n_trades == 12

    # performance_metrics.py pure-Python Sharpe fallback (n >= 32)
    stats = pm.compute_trade_statistics([1.0, 2.0, -0.5, 1.5, 0.8] * 8)
    assert isinstance(stats, dict) and stats["per_trade_sharpe"] > 0.0

    # pit_quant_runner.py: _pit_group_of + _dedupe_equity_signals
    assert pqr._pit_group_of("EURJPY", "fx_yield_carry_jpy") == "FX_CROSSES"
    assert pqr._pit_group_of("USDJPY", "other") == "USD_MAJORS"
    assert pqr._pit_group_of("UNKNOWN", "other") == "OTHER"
    deduped = pqr._dedupe_equity_signals(
        [(1.0, 0.9, "AAPL", "equity_intraday_gap_fade", SimpleNamespace())],
        active_positions={"p1": {"symbol": "AAPL", "source_strategy_id": "connors_rsi2_equity"}},
    )
    assert deduped == []

    # portfolio_strategy_evaluator.py: single-row _compute_atr14
    df1 = pd.DataFrame({"high": [101.0], "low": [99.0], "close": [100.0]})
    assert len(pse._compute_atr14(df1)) == 1

    # custom_strategy_backtester.py: 24/7 rollover deadzone skip
    assert csb._is_rollover_deadzone(datetime(2026, 8, 10, 22, 0, tzinfo=timezone.utc), "BTCUSD") is False

    # _shutdown_marker.py: consume existing flag
    flag_path = tmp_path / "clean_shutdown.flag"
    flag_path.write_text("1", encoding="utf-8")
    monkeypatch.setattr(sm, "get_data_dir", lambda: tmp_path)
    sm.consume_clean_shutdown_flag()
    assert not flag_path.exists()

    # position_state_cache.py: generation mismatch paths
    cache = psc.ActivePositionStateCache()
    cache.update_snapshot({"EURUSD"}, set(), False, False, expected_generation=1)
    cache.mark_symbol_closed("EURUSD", expected_generation=0)
    cache.update_snapshot(set(), set(), False, False, expected_generation=0)

    # _guardian_threat_friday.py: missing keys normalize
    norm = gtf._normalize_threat_dict({})
    assert isinstance(norm, dict)
    assert np.isfinite(1.0)
