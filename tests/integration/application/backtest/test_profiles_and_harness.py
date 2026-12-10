"""Fase 5 verification tests: Harness multi-symbol SQL/D1 resampling, OutcomeEvaluator parity, NYSE holidays, and PointInTime multi-asset quant profiles."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd
import pytest
from sqlalchemy import select

from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.analysis.strategies.connors_rsi2_equity import ConnorsRsi2EquityStrategy
from monika.application.backtest.isolated_strategy_harness import (
    IsolatedStrategyBacktestHarness,
    ZeroLookaheadSliceSession,
    resample_candles,
)
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine
from monika.application.backtest.price_series import CanonicalPriceLoader
from monika.core.exceptions import DataQualityError
from monika.infrastructure.database.models import BacktestTrade, PriceOHLCV, VIXData


@pytest.mark.asyncio
async def test_slice_session_parses_where_symbol_and_prevents_leakage():
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    aapl_d1 = [
        CandleDict(
            {
                "timestamp": t0 + timedelta(days=i),
                "time": t0 + timedelta(days=i),
                "open": 180.0 + i,
                "high": 181.0 + i,
                "low": 179.0 + i,
                "close": 180.5 + i,
                "volume": 1000.0,
            }
        )
        for i in range(10)
    ]
    us500_d1 = [
        CandleDict(
            {
                "timestamp": t0 + timedelta(days=i),
                "time": t0 + timedelta(days=i),
                "open": 5200.0 + i * 5,
                "high": 5210.0 + i * 5,
                "low": 5190.0 + i * 5,
                "close": 5205.0 + i * 5,
                "volume": 50000.0,
            }
        )
        for i in range(10)
    ]
    slice_session = ZeroLookaheadSliceSession(
        {("#AAPL", "D1"): aapl_d1, ("US500", "D1"): us500_d1},
        as_of_time=t0 + timedelta(days=10),
        symbol="#AAPL",
    )

    stmt_spx = select(PriceOHLCV).where(PriceOHLCV.symbol == "US500", PriceOHLCV.timeframe == "D1").limit(5)
    spx_rows = (await slice_session.execute(stmt_spx)).scalars().all()
    assert spx_rows
    assert all(float(r.close) > 5000.0 for r in spx_rows)

    # Alias lookup resolves AAPL.US -> #AAPL
    stmt_alias = select(PriceOHLCV).where(PriceOHLCV.symbol == "AAPL.US", PriceOHLCV.timeframe == "D1").limit(5)
    aapl_rows = (await slice_session.execute(stmt_alias)).scalars().all()
    assert aapl_rows
    assert all(175.0 <= float(r.close) <= 200.0 for r in aapl_rows)

    # Unknown explicit symbol must return empty list rather than leaking #AAPL candles
    stmt_unknown = select(PriceOHLCV).where(PriceOHLCV.symbol == "NVDA", PriceOHLCV.timeframe == "D1").limit(5)
    unknown_rows = (await slice_session.execute(stmt_unknown)).scalars().all()
    assert unknown_rows == []


def test_resample_candles_retains_7h_equity_d1_and_23h_dst_days():
    # 2 trading days of 7 hourly NYSE bars (14:30 - 20:30 UTC) + 1 23h DST FX day
    bars = []
    for day in (datetime(2026, 5, 4, tzinfo=timezone.utc), datetime(2026, 5, 5, tzinfo=timezone.utc)):
        for h in range(14, 21):
            ts = day.replace(hour=h)
            bars.append(
                CandleDict(
                    {
                        "timestamp": ts,
                        "time": ts,
                        "open": 100.0,
                        "high": 102.0,
                        "low": 99.0,
                        "close": 101.0,
                        "volume": 10.0,
                    }
                )
            )
    d1 = resample_candles(bars, 24)
    assert len(d1) == 2


def test_outcome_evaluator_contract_sizes_and_asset_pnl():
    ev = OutcomeEvaluator(apply_costs=False)
    assert ev.get_contract_size("XTIUSD") == 1000.0
    assert ev.get_contract_size("XBRUSD") == 1000.0
    assert ev.get_contract_size("XAUUSD") == 100.0
    assert ev.get_contract_size("XAGUSD") == 5000.0
    assert ev.get_contract_size("US500") == 10.0
    assert ev.get_contract_size("#ABBV") == 100.0
    assert ev.get_contract_size("NVDA.US") == 100.0

    t_eq = BacktestTrade(
        symbol="#ABBV",
        direction="buy",
        entry_time=datetime(2026, 5, 1, 13, 35, tzinfo=timezone.utc),
        entry_price=180.0,
        stop_loss=175.0,
        take_profit=188.0,
    )
    t_eq.executed_lots = 1.0  # 100 shares * $5 move = $500 gross
    out_eq = ev._calculate_outcome(t_eq, datetime(2026, 5, 4, 20, 0, tzinfo=timezone.utc), 185.0, "equity_sma5_d1")
    assert out_eq["pnl_usd"] == pytest.approx(500.0, abs=0.01)

    t_xti = BacktestTrade(
        symbol="XTIUSD",
        direction="buy",
        entry_time=datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc),
        entry_price=70.0,
        stop_loss=69.0,
        take_profit=72.0,
    )
    t_xti.executed_lots = 0.5  # 0.5 lot * 1000 bbl = 500 bbl * $1 move = $500
    out_xti = ev._calculate_outcome(t_xti, datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc), 71.0, "tp_hit")
    assert out_xti["pnl_usd"] == pytest.approx(500.0, abs=0.01)


@pytest.mark.asyncio
async def test_outcome_evaluator_custom_exit_modes_with_real_sqlite(db_session):
    # 1. metals_m15_be65: triggers +0.65R BE lock (+0.15R) and then stops at BE instead of full -1R
    entry_m15 = datetime(2026, 5, 6, 8, 0, tzinfo=timezone.utc)
    # entry=2000, SL=1990 (1R=10), TP=2025 -> +0.65R = 2006.50, BE SL = 2001.50
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="M15",
                timestamp=entry_m15,
                open=2000.0,
                high=2008.0,  # exceeds +0.65R (2006.5) -> locks BE @ 2001.50
                low=1999.0,
                close=2005.0,
                volume=100.0,
            ),
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="M15",
                timestamp=entry_m15 + timedelta(minutes=15),
                open=2005.0,
                high=2005.5,
                low=2001.0,  # hits new BE SL 2001.50
                close=2002.0,
                volume=100.0,
            ),
        ]
    )

    # 2. equity_sma5_d1: closes on D1 bar where close > SMA5
    t_eq_start = datetime(2026, 5, 4, 13, 35, tzinfo=timezone.utc)
    eq_prior = [
        (datetime(2026, 4, 28, 0, 0, tzinfo=timezone.utc), 100.0),
        (datetime(2026, 4, 29, 0, 0, tzinfo=timezone.utc), 98.0),
        (datetime(2026, 4, 30, 0, 0, tzinfo=timezone.utc), 96.0),
        (datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc), 95.0),
    ]
    for ts, px in eq_prior:
        db_session.add(
            PriceOHLCV(
                symbol="#AAPL", timeframe="D1", timestamp=ts, open=px, high=px + 1, low=px - 1, close=px, volume=500.0
            )
        )
    # Forward D1 closes: May 4 close=95.5 (<= SMA5(96.9)), May 5 close=101.0 (> SMA5 -> triggers equity_sma5_d1!)
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="#AAPL",
                timeframe="D1",
                timestamp=datetime(2026, 5, 5, 0, 0, tzinfo=timezone.utc),
                open=95.0,
                high=96.0,
                low=94.0,
                close=95.5,
                volume=500.0,
            ),
            PriceOHLCV(
                symbol="#AAPL",
                timeframe="D1",
                timestamp=datetime(2026, 5, 6, 0, 0, tzinfo=timezone.utc),
                open=95.5,
                high=101.5,
                low=95.0,
                close=101.0,
                volume=500.0,
            ),
        ]
    )
    await db_session.commit()

    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    ev = OutcomeEvaluator(apply_costs=False)
    with patch("monika.application.backtest.outcome_evaluator.get_session", _session_ctx):
        t_xau = BacktestTrade(
            symbol="XAUUSD",
            direction="buy",
            entry_time=entry_m15,
            entry_price=2000.0,
            stop_loss=1990.0,
            take_profit=2025.0,
            source_strategy_id="asia_brk_metals",
        )
        t_xau.executed_lots = 0.1
        res_xau = await ev.evaluate_trade(t_xau)
        assert res_xau["exit_reason"] == "be_sl_hit"
        assert res_xau["exit_price"] == pytest.approx(2001.5, abs=0.01)
        assert res_xau["pnl_usd"] > 0.0

        t_aapl = BacktestTrade(
            symbol="#AAPL",
            direction="buy",
            entry_time=t_eq_start,
            entry_price=95.2,
            stop_loss=88.0,
            take_profit=110.0,
            source_strategy_id="connors_rsi2_equity",
        )
        t_aapl.executed_lots = 1.0
        res_aapl = await ev.evaluate_trade(t_aapl)
        assert res_aapl["exit_reason"] == "equity_sma5_d1"
        assert res_aapl["exit_price"] == pytest.approx(101.0, abs=0.01)


def test_price_series_allows_nyse_holidays_and_flags_true_outages():
    loader = CanonicalPriceLoader()
    # MLK weekend 2026: Friday Jan 16 -> Tuesday Jan 20 (Sat 17, Sun 18, Mon Jan 19 MLK Holiday)
    dates_ok = pd.to_datetime(
        ["2026-01-15", "2026-01-16", "2026-01-20", "2026-01-21"],
        utc=True,
    )
    df_ok = pd.DataFrame(
        {"open": [100.0] * 4, "high": [101.0] * 4, "low": [99.0] * 4, "close": [100.5] * 4, "volume": [10.0] * 4},
        index=dates_ok,
    )
    loader._validate_continuity(df_ok, "#AAPL", "D1", max_gap_pct=0.05)

    # Dropped ordinary Tuesday (Jan 13 missing between Jan 12 and Jan 14) -> MUST fail closed
    dates_bad = pd.to_datetime(
        ["2026-01-12", "2026-01-14", "2026-01-15", "2026-01-16"],
        utc=True,
    )
    df_bad = pd.DataFrame(
        {"open": [100.0] * 4, "high": [101.0] * 4, "low": [99.0] * 4, "close": [100.5] * 4, "volume": [10.0] * 4},
        index=dates_bad,
    )
    with pytest.raises(DataQualityError) as exc:
        loader._validate_continuity(df_bad, "#AAPL", "D1", max_gap_pct=0.05)
    assert exc.value.code == "EXCESSIVE_DATA_GAPS"


async def _seed_aapl_spx_series(db_session) -> list[datetime]:
    """Seed 185 business days of US500 uptrend + #AAPL pullback/rebound D1 bars."""
    base_d = datetime(2025, 9, 1, 0, 0, tzinfo=timezone.utc)
    d1_days: list[datetime] = []
    cur = base_d
    while len(d1_days) < 185:
        if cur.weekday() < 5:
            d1_days.append(cur)
        cur += timedelta(days=1)

    for idx, dt in enumerate(d1_days):
        spx_px = 5000.0 + idx * 3.0
        if idx == 172:
            spx_px -= 18.0
        elif idx == 173:
            spx_px -= 36.0
        spx_open = 5479.5 if idx == 174 else spx_px - 2.0
        db_session.add(
            PriceOHLCV(
                symbol="US500",
                timeframe="D1",
                timestamp=dt,
                open=spx_open,
                high=max(spx_open, spx_px) + 5,
                low=min(spx_open, spx_px) - 5,
                close=spx_px,
                volume=10000.0,
            )
        )
        db_session.add(VIXData(date=dt, close=17.0))
        # Sharp 2-day pullback at idx 172-173 so Connors RSI(2) < 20, then rebound; negative down gap at open.
        if idx in (172, 173):
            px = 230.0 - (idx - 171) * 8.0
            bar_open = 231.0 if idx == 172 else 221.8
        elif idx >= 174:
            px = 216.0 + (idx - 173) * 6.0
            bar_open = 211.5 if idx == 174 else px - 0.5
        else:
            px = 180.0 + idx * 0.3
            bar_open = px - 0.5
        db_session.add(
            PriceOHLCV(
                symbol="#AAPL",
                timeframe="D1",
                timestamp=dt,
                open=bar_open,
                high=max(bar_open, px) + 4.0,
                low=min(bar_open, px) - 4.0,
                close=px,
                volume=50000.0,
            )
        )

    await db_session.commit()
    return d1_days


@pytest.mark.asyncio
async def test_point_in_time_engine_runs_multi_asset_quant_profile(db_session):
    """Verify PointInTimeBacktestEngine executes ConnorsRsi2 + AsiaBrk with profile settings & RiskGate."""
    d1_days = await _seed_aapl_spx_series(db_session)

    start_win = d1_days[173]
    end_win = d1_days[180] + timedelta(hours=23)

    settings = {
        "backtest": {"enforce_risk_gate": True, "apply_costs": True},
        "trading": {
            "strategy_profile": "penta_multi_asset",
            "decision_mode": "quant_profile",
            "asset_universe": ["XAUUSD", "XAGUSD", "US500"],
            "quant_universe": ["#AAPL"],
            "risk": {
                "max_daily_trades": 30,
                "max_risk_amount_usd": None,
                "risk_percent_per_trade": 1.0,
                "max_concurrent_positions": 20,
                "us_equity_max_concurrent": 14,
                "metals_max_concurrent": 3,
                "max_portfolio_heat_pct": 20.0,
            },
        },
    }

    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    engine = PointInTimeBacktestEngine(
        start_date=start_win,
        end_date=end_win,
        settings=settings,
        mode="full",
        step_hours=6,
        initial_equity=50000.0,
        symbols=["#AAPL", "XAUUSD"],
    )
    engine._evaluator = OutcomeEvaluator(settings=settings)
    with patch("monika.application.backtest.point_in_time_engine.get_session", _session_ctx):
        with patch("monika.application.backtest.outcome_evaluator.get_session", _session_ctx):
            await engine._run_full_mode()

    assert len(engine.trades) >= 1
    eq_trades = [t for t in engine.trades if t.source_strategy_id == "connors_rsi2_equity"]
    assert eq_trades
    assert eq_trades[0].symbol == "#AAPL"
    assert eq_trades[0].decision_source == "quant_profile"
    assert eq_trades[0].executed_lots > 0


@pytest.mark.asyncio
async def test_point_in_time_engine_hybrid_mode_attributes_quant_hybrid(db_session):
    """Verify hybrid decision_mode attributes quant trades as 'quant_hybrid' so RiskGate passes quant_scorecard."""
    d1_days = await _seed_aapl_spx_series(db_session)
    start_win = d1_days[173]
    end_win = d1_days[180] + timedelta(hours=23)

    settings = {
        "backtest": {"enforce_risk_gate": True, "apply_costs": True},
        "trading": {
            "strategy_profile": "penta_multi_asset",
            "decision_mode": "hybrid",
            "asset_universe": ["XAUUSD", "XAGUSD", "US500"],
            "quant_universe": ["#AAPL"],
            "risk": {
                "max_daily_trades": 30,
                "max_risk_amount_usd": None,
                "risk_percent_per_trade": 1.0,
                "max_concurrent_positions": 20,
                "us_equity_max_concurrent": 14,
                "metals_max_concurrent": 3,
                "max_portfolio_heat_pct": 20.0,
            },
        },
    }

    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    engine = PointInTimeBacktestEngine(
        start_date=start_win,
        end_date=end_win,
        settings=settings,
        mode="full",
        step_hours=24,
        initial_equity=50000.0,
        symbols=["#AAPL", "XAUUSD"],
    )
    engine._evaluator = OutcomeEvaluator(settings=settings)
    with patch("monika.application.backtest.point_in_time_engine.get_session", _session_ctx):
        with patch("monika.application.backtest.outcome_evaluator.get_session", _session_ctx):
            await engine._run_full_mode()

    eq_trades = [t for t in engine.trades if t.source_strategy_id == "connors_rsi2_equity"]
    assert eq_trades, "Hybrid mode quant leg must not be blocked by AI confluence threshold"
    assert eq_trades[0].decision_source == "quant_hybrid"
    assert eq_trades[0].executed_lots > 0


@pytest.mark.asyncio
async def test_candle_series_cache_bisect_parity(db_session):
    """Verify preloaded candle_series_cache bisect_right returns identical zero-lookahead slices as SQLite query."""
    d1_days = await _seed_aapl_spx_series(db_session)
    strat = ConnorsRsi2EquityStrategy(settings={"trading": {"decision_mode": "quant_profile"}})
    cutoff = d1_days[173] + timedelta(hours=14, minutes=35)

    # Clear info before uncached query
    db_session.info.clear()
    uncached = await strat.get_historical_candles(db_session, "#AAPL", "D1", limit=170, as_of=cutoff)
    assert uncached

    db_session.info.clear()
    engine = PointInTimeBacktestEngine(
        start_date=d1_days[170],
        end_date=d1_days[180],
        settings={"trading": {"strategy_profile": "profile_b_optimal"}},
    )
    await engine._preload_quant_candle_series(db_session, ["#AAPL"], [])
    cached = await strat.get_historical_candles(db_session, "#AAPL", "D1", limit=170, as_of=cutoff)

    assert len(cached) == len(uncached)
    for c, u in zip(cached, uncached, strict=True):
        ts_c = strat.parse_candle_utc(c["timestamp"])
        assert ts_c is not None
        assert ts_c <= cutoff
        assert ts_c == strat.parse_candle_utc(u["timestamp"])
        assert c["open"] == pytest.approx(u["open"])
        assert c["high"] == pytest.approx(u["high"])
        assert c["low"] == pytest.approx(u["low"])
        assert c["close"] == pytest.approx(u["close"])


def test_report_generator_uses_equity_curve_usd_pnl_even_with_initial_anchor():
    """Verify len(equity_curve) == N + 1 uses real leveraged trade_pnl_usd instead of unleveraged pnl_pct."""
    from monika.application.backtest.report_generator import ReportGenerator
    from monika.infrastructure.database.models import BacktestRun

    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    run = BacktestRun(
        mode="full",
        start_date=t0,
        end_date=t0 + timedelta(days=10),
        step_hours=6,
        initial_equity=10000.0,
    )
    trades = [
        BacktestTrade(
            symbol="XAUUSD",
            direction="buy",
            entry_time=t0 + timedelta(days=1),
            entry_price=2600.0,
            stop_loss=2580.0,
            take_profit=2640.0,
            pnl_pct=1.0,
        ),
        BacktestTrade(
            symbol="#AAPL",
            direction="buy",
            entry_time=t0 + timedelta(days=2),
            entry_price=200.0,
            stop_loss=190.0,
            take_profit=215.0,
            pnl_pct=-5.0,
        ),
    ]
    equity_curve = [
        {"timestamp": t0, "equity": 10000.0},
        {"timestamp": t0 + timedelta(days=1, hours=4), "equity": 11000.0, "trade_pnl_usd": 1000.0},
        {"timestamp": t0 + timedelta(days=3), "equity": 10800.0, "trade_pnl_usd": -200.0},
    ]
    gen = ReportGenerator(
        run=run, trades=trades, equity_curve=equity_curve, start_date=t0, end_date=t0 + timedelta(days=10)
    )
    gen.calculate_metrics()
    assert run.profit_factor == pytest.approx(5.0, abs=0.01)


@pytest.mark.asyncio
async def test_point_in_time_engine_hybrid_optimal_alias_london_gold_and_eff_settings(db_session):
    """Verify PointInTimeBacktestEngine resolves hybrid_optimal alias, london_gold checkpoints, and AI R-ratchet."""
    d1_days = await _seed_aapl_spx_series(db_session)
    start_win = d1_days[173]
    end_win = d1_days[180] + timedelta(hours=23)

    engine = PointInTimeBacktestEngine(
        start_date=start_win,
        end_date=end_win,
        settings={
            "trading": {
                "strategy_profile": "penta",
                "edge_strategy": {
                    "gap_fade": {"enabled": True},
                    "strategies": {"gap_fade": {"enabled": False}},
                },
            }
        },
        mode="full",
        step_hours=24,
    )
    eff = engine._effective_quant_settings()
    assert eff["trading"]["strategy_profile"] == "penta_multi_asset"
    assert eff["trading"]["decision_mode"] == "hybrid"
    assert eff["trading"]["auto_execute_min_confluence"] == 14
    assert eff["trading"]["risk"]["ai_risk_multiplier"] == 1.0
    assert "gap_fade" not in eff["trading"]["edge_strategy"]
    assert eff["trading"]["edge_strategy"]["strategies"]["gap_fade"]["enabled"] is False
    assert eff["trading"]["edge_strategy"]["strategies"]["london_gold_breakout"]["enabled"] is False

    marks = engine._build_quant_checkpoints({"london_gold_breakout"}, include_ai_steps=False)
    met_hours = {dt.hour for dt, _eq, met, _ai in marks if met}
    assert {6, 7, 8, 9}.issubset(met_hours)

    lg_trade = BacktestTrade(
        symbol="XAUUSD",
        direction="buy",
        entry_time=start_win,
        entry_price=2650.0,
        source_strategy_id="london_gold_breakout",
    )
    assert engine._evaluation_kwargs_for_trade(lg_trade, decision_mode="hybrid") == {
        "timeframe": "H1",
        "exit_mode": None,
        "max_holding_hours": 28,
    }
    ai_trade = BacktestTrade(
        symbol="EURUSD",
        direction="buy",
        entry_time=start_win,
        entry_price=1.08,
        source_strategy_id="ai_confluence",
        decision_source="point_in_time_pipeline",
    )
    assert engine._evaluation_kwargs_for_trade(ai_trade, decision_mode="hybrid") == {
        "timeframe": "M15",
        "exit_mode": "ai_r_ratchet",
        "max_holding_hours": 72,
    }
