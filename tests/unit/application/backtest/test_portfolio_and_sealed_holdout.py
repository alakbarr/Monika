"""Unit tests for Two-Stage Sealed Holdout, PortfolioStrategyEvaluator, and simulation fail-closed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.analysis.tools.handlers.trade_intel.simulation import handle_run_strategy_backtest
from monika.application.backtest import custom_strategy_backtester as csb
from monika.application.backtest import portfolio_strategy_evaluator as pse
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.services.custom_strategy_service import CustomStrategyService
from monika.infrastructure.database.models import Base, PriceOHLCV


def _make_bars_df(
    n: int = 160,
    *,
    start: datetime | None = None,
    base_price: float = 1.1000,
    step: float = 0.0005,
    spread_hl: float = 0.0015,
) -> pd.DataFrame:
    t0 = start or datetime(2026, 9, 7, 0, 0, tzinfo=timezone.utc)  # Monday
    rows: list[dict[str, float]] = []
    idx: list[datetime] = []
    px = base_price
    for i in range(n):
        delta = step * np.sin(i / 4.0) + (step * 0.2)
        o = px
        c = px + float(delta)
        h = max(o, c) + spread_hl
        l = min(o, c) - spread_hl
        px = c
        idx.append(t0 + timedelta(hours=i))
        rows.append({"open": o, "high": h, "low": l, "close": c, "volume": 1000.0 + i})
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx))


def test_portfolio_helpers_and_edge_cases() -> None:
    assert csb._to_utc(pd.Timestamp("2026-09-07T12:00:00")) == datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)
    assert csb._to_utc(datetime(2026, 9, 7, 12, 0)) == datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)
    assert csb._to_utc("2026-09-07T12:00:00+00:00") == datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)

    assert csb._round_lots_down(float("nan"), "EURUSD") == 0.0
    assert csb._round_lots_down(0.0, "EURUSD") == 0.0
    assert csb._round_lots_down(0.001, "EURUSD") == 0.0
    assert csb._round_lots_down(10000.0, "EURUSD") > 0.0

    assert pse._compute_atr14(pd.DataFrame()) == []
    assert pse._is_rollover_deadzone(datetime(2026, 9, 7, 21, 56, tzinfo=timezone.utc), True) is False
    assert pse._is_rollover_deadzone(datetime(2026, 9, 7, 21, 56, tzinfo=timezone.utc), False) is True
    assert pse._is_rollover_deadzone(datetime(2026, 9, 7, 22, 10, tzinfo=timezone.utc), False) is True
    assert pse._is_rollover_deadzone(datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc), False) is False

    assert pse._is_friday_close(datetime(2026, 9, 11, 21, 0, tzinfo=timezone.utc), False) is True
    assert pse._is_friday_close(datetime(2026, 9, 11, 21, 0, tzinfo=timezone.utc), True) is False

    assert pse._currency_legs("US500", "buy") == (("USD", "long"),)
    assert pse._currency_legs("US500", "sell") == (("USD", "short"),)
    assert pse._currency_legs("EURUSD", "buy") == (("EUR", "long"), ("USD", "short"))
    assert pse._currency_legs("EURUSD", "sell") == (("EUR", "short"), ("USD", "long"))

    assert pse._resolve_sl_tp(
        direction="buy",
        entry_price=1.10,
        atr_val=0.01,
        sig={"stop_loss": 1.09, "take_profit": 1.12},
        sl_atr_mult=1.5,
        tp_atr_mult=3.0,
    ) == (1.09, 1.12)
    assert pse._resolve_sl_tp(
        direction="sell",
        entry_price=1.10,
        atr_val=0.01,
        sig={"stop_loss": 1.11, "take_profit": 1.08},
        sl_atr_mult=1.5,
        tp_atr_mult=3.0,
    ) == (1.11, 1.08)
    assert (
        pse._resolve_sl_tp(
            direction="buy",
            entry_price=1.10,
            atr_val=0.0,
            sig={"stop_loss": 1.20, "take_profit": 1.05},
            sl_atr_mult=1.5,
            tp_atr_mult=3.0,
        )
        is None
    )
    assert pse._resolve_sl_tp(
        direction="sell", entry_price=1.10, atr_val=0.01, sig={}, sl_atr_mult=1.5, tp_atr_mult=3.0
    ) == (1.10 + 0.015, 1.10 - 0.03)


def test_portfolio_position_exits_and_sl_first() -> None:
    evaluator = OutcomeEvaluator(apply_costs=True, friction_multiplier=1.0)
    t0 = datetime(2026, 9, 11, 19, 0, tzinfo=timezone.utc)  # Friday 19:00 UTC

    # 1) Buy SL-first when both SL & TP touched on same bar
    bars_sl_first = [
        SimpleNamespace(timestamp=t0, open=1.1000, high=1.1200, low=1.0800, close=1.1000, volume=100.0),
    ]
    _, tr_sl = pse._simulate_position(
        evaluator=evaluator,
        bars=bars_sl_first,
        entry_idx=0,
        symbol="EURUSD",
        strategy_id="s1",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0900,
        take_profit=1.1150,
        executed_lots=0.1,
        entry_equity=10000.0,
        max_holding_bars=5,
        atr_val=0.005,
        enforce_friday_close=True,
    )
    assert tr_sl["exit_reason"] == "sl_hit"
    assert tr_sl["entry_equity"] == 10000.0
    assert abs(float(str(tr_sl["ret_pct"])) - float(str(tr_sl["pnl_usd"])) / 10000.0) < 1e-9

    # 2) Buy TP hit
    bars_tp = [
        SimpleNamespace(timestamp=t0, open=1.1000, high=1.1200, low=1.0990, close=1.1180, volume=100.0),
    ]
    _, tr_tp = pse._simulate_position(
        evaluator=evaluator,
        bars=bars_tp,
        entry_idx=0,
        symbol="EURUSD",
        strategy_id="s1",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0900,
        take_profit=1.1150,
        executed_lots=0.1,
        entry_equity=10000.0,
        max_holding_bars=5,
        atr_val=0.005,
        enforce_friday_close=True,
    )
    assert tr_tp["exit_reason"] == "tp_hit"
    assert float(str(tr_tp["ret_pct"])) > 0.0

    # 3) Sell SL hit, Sell TP hit, Friday close, Timeout
    bars_sell = [
        SimpleNamespace(timestamp=t0, open=1.1000, high=1.1005, low=1.0995, close=1.1000, volume=100.0),
        SimpleNamespace(
            timestamp=t0 + timedelta(hours=1), open=1.1000, high=1.1005, low=1.0995, close=1.1000, volume=100.0
        ),
        SimpleNamespace(
            timestamp=t0 + timedelta(hours=2), open=1.1000, high=1.1005, low=1.0995, close=1.1000, volume=100.0
        ),  # 21:00 UTC Friday
    ]
    _, tr_fri = pse._simulate_position(
        evaluator=evaluator,
        bars=bars_sell,
        entry_idx=0,
        symbol="EURUSD",
        strategy_id="s1",
        direction="sell",
        entry_price=1.1000,
        stop_loss=1.1500,
        take_profit=1.0500,
        executed_lots=0.1,
        entry_equity=10000.0,
        max_holding_bars=5,
        atr_val=0.005,
        enforce_friday_close=True,
    )
    assert tr_fri["exit_reason"] == "friday_close"

    _, tr_timeout = pse._simulate_position(
        evaluator=evaluator,
        bars=bars_sell,
        entry_idx=0,
        symbol="EURUSD",
        strategy_id="s1",
        direction="sell",
        entry_price=1.1000,
        stop_loss=1.1500,
        take_profit=1.0500,
        executed_lots=0.1,
        entry_equity=10000.0,
        max_holding_bars=2,
        atr_val=0.005,
        enforce_friday_close=False,
    )
    assert tr_timeout["exit_reason"] == "timeout"

    bars_sell_tp = [
        SimpleNamespace(timestamp=t0, open=1.1000, high=1.1002, low=1.0800, close=1.0850, volume=100.0),
    ]
    _, tr_stp = pse._simulate_position(
        evaluator=evaluator,
        bars=bars_sell_tp,
        entry_idx=0,
        symbol="EURUSD",
        strategy_id="s1",
        direction="sell",
        entry_price=1.1000,
        stop_loss=1.1500,
        take_profit=1.0850,
        executed_lots=0.1,
        entry_equity=10000.0,
        max_holding_bars=2,
        atr_val=0.005,
        enforce_friday_close=False,
    )
    assert tr_stp["exit_reason"] == "tp_hit"


def test_portfolio_risk_gates_and_currency_cap() -> None:
    # Build bars starting Monday 2026-09-07 00:00 UTC
    t0 = datetime(2026, 9, 7, 0, 0, tzinfo=timezone.utc)
    df_eur = _make_bars_df(130, start=t0, base_price=1.1000, step=0.0004, spread_hl=0.0012)
    df_gbp = _make_bars_df(130, start=t0, base_price=1.3000, step=0.0004, spread_hl=0.0012)
    df_aud = _make_bars_df(130, start=t0, base_price=0.6700, step=0.0004, spread_hl=0.0012)

    # Inject special bars on df_eur for specific rejection branches:
    # bar 21 -> entry at bar 22 (22:00 UTC) -> rollover_deadzone!
    # bar 116 -> entry at bar 117 (2026-09-11 21:00 UTC Friday) -> friday_close!
    # bar 30 -> entry at bar 31 has open=0.0 -> invalid_entry_price!
    df_eur.iloc[31, df_eur.columns.get_loc("open")] = 0.0

    # Empty df input + out-of-range signal
    empty_inp = pse.PortfolioStrategyInput(
        "s_empty", "USDJPY", "H1", pd.DataFrame(), [{"bar_index": 0, "direction": "buy"}]
    )

    eur_sigs = [
        {"bar_index": 999, "direction": "buy"},  # out of range
        {"bar_index": 21, "direction": "buy"},  # rollover_deadzone (entry 22:00 UTC)
        {"bar_index": 116, "direction": "buy"},  # friday_close (entry Fri 21:00 UTC)
        {"bar_index": 30, "direction": "buy"},  # invalid_entry_price (open=0)
        {"bar_index": 2, "direction": "buy", "stop_loss": 1.09, "take_profit": 1.1020},  # min_rr_ratio (<1.2)
        {"bar_index": 3, "direction": "buy", "stop_loss": 1.1001, "take_profit": 1.12},  # max_rt_cost_ratio
        {"bar_index": 5, "direction": "buy"},  # valid EURUSD buy
        {"bar_index": 6, "direction": "buy"},  # duplicate_open_slot
        {"bar_index": 10, "direction": "buy"},  # later valid/cooldown
    ]
    gbp_sigs = [{"bar_index": 5, "direction": "buy"}]  # 2nd short USD leg -> allowed
    aud_sigs = [{"bar_index": 5, "direction": "buy"}]  # 3rd short USD leg -> currency_exposure_cap!

    res = pse.simulate_portfolio(
        [
            empty_inp,
            pse.PortfolioStrategyInput("s1", "EURUSD", "H1", df_eur, eur_sigs, cooldown_bars=2, max_holding_bars=3),
            pse.PortfolioStrategyInput("s1", "GBPUSD", "H1", df_gbp, gbp_sigs, max_holding_bars=10),
            pse.PortfolioStrategyInput("s1", "AUDUSD", "H1", df_aud, aud_sigs, max_holding_bars=10),
        ],
        risk_cfg=pse.PortfolioRiskConfig(
            initial_equity=10000.0,
            currency_exposure_cap=2,
            max_concurrent_positions=4,
            enforce_rollover_deadzone=True,
            enforce_friday_close=True,
        ),
    )
    rej = res["rejected_counts"]
    assert isinstance(rej, dict)
    assert rej.get("rollover_deadzone", 0) >= 1
    assert rej.get("friday_close", 0) >= 1
    assert rej.get("invalid_entry_price", 0) >= 1
    assert rej.get("min_rr_ratio", 0) >= 1
    assert rej.get("max_rt_cost_ratio", 0) >= 1
    assert rej.get("duplicate_open_slot", 0) >= 1
    assert rej.get("currency_exposure_cap", 0) >= 1

    # Test cooldown, max_concurrent_positions, invalid_sl_tp (zero ATR), lot_below_min
    flat_df = pd.DataFrame(
        {
            "open": [1.10] * 10,
            "high": [1.10] * 10,
            "low": [1.10] * 10,
            "close": [1.10] * 10,
            "volume": [100.0] * 10,
        },
        index=pd.DatetimeIndex([t0 + timedelta(hours=i) for i in range(10)]),
    )
    res_flat = pse.simulate_portfolio(
        [pse.PortfolioStrategyInput("s_flat", "EURUSD", "H1", flat_df, [{"bar_index": 1, "direction": "buy"}])],
        risk_cfg=pse.PortfolioRiskConfig(initial_equity=10000.0),
    )
    assert res_flat["rejected_counts"]["invalid_sl_tp"] == 1

    res_zero_eq = pse.simulate_portfolio(
        [pse.PortfolioStrategyInput("s_flat", "EURUSD", "H1", flat_df, [{"bar_index": 1, "direction": "buy"}])],
        risk_cfg=pse.PortfolioRiskConfig(initial_equity=0.0),
    )
    assert res_zero_eq["net_return_pct"] == 0.0

    # Max concurrent positions = 1 & cooldown
    res_cap1 = pse.simulate_portfolio(
        [
            pse.PortfolioStrategyInput(
                "s1",
                "EURUSD",
                "H1",
                df_eur,
                [{"bar_index": 2, "direction": "buy"}, {"bar_index": 5, "direction": "buy"}],
                cooldown_bars=5,
                max_holding_bars=2,
            ),
            pse.PortfolioStrategyInput("s2", "GBPUSD", "H1", df_gbp, [{"bar_index": 2, "direction": "buy"}]),
        ],
        risk_cfg=pse.PortfolioRiskConfig(initial_equity=10000.0, max_concurrent_positions=1),
    )
    assert res_cap1["rejected_counts"].get("max_concurrent_positions", 0) >= 1
    assert res_cap1["rejected_counts"].get("cooldown", 0) >= 1

    # Tiny equity -> lot_below_min
    res_tiny = pse.simulate_portfolio(
        [pse.PortfolioStrategyInput("s1", "EURUSD", "H1", df_eur, [{"bar_index": 2, "direction": "buy"}])],
        risk_cfg=pse.PortfolioRiskConfig(initial_equity=1.0),
    )
    assert res_tiny["rejected_counts"].get("lot_below_min", 0) == 1


def test_portfolio_drawdown_breakers_and_stop_out() -> None:
    t0 = datetime(2026, 9, 7, 1, 0, tzinfo=timezone.utc)
    # Create crashing bars to trigger SL losses on day 1 and trip daily & weekly drawdown breakers
    df = _make_bars_df(30, start=t0, base_price=1.1000, step=0.0001, spread_hl=0.0050)
    # Force SL hit on entry bar 2 for signal at bar 1
    df.iloc[2, df.columns.get_loc("low")] = 1.0000
    sigs = [
        {"bar_index": 1, "direction": "buy", "stop_loss": 1.0900, "take_profit": 1.1200},
        {"bar_index": 4, "direction": "buy", "stop_loss": 1.0900, "take_profit": 1.1200},
    ]
    res_daily = pse.simulate_portfolio(
        [pse.PortfolioStrategyInput("s1", "EURUSD", "H1", df, sigs, max_holding_bars=1, risk_per_trade_pct=5.0)],
        risk_cfg=pse.PortfolioRiskConfig(
            initial_equity=10000.0,
            max_daily_drawdown_percent=2.0,
            max_weekly_drawdown_percent=50.0,
        ),
    )
    assert res_daily["rejected_counts"].get("daily_drawdown_breaker", 0) >= 1

    # Weekly breaker (higher daily limit, tight weekly limit, next day)
    sigs_next_day = [
        {"bar_index": 1, "direction": "buy", "stop_loss": 1.0900, "take_profit": 1.1200},
        {"bar_index": 26, "direction": "buy", "stop_loss": 1.0900, "take_profit": 1.1200},
    ]
    res_weekly = pse.simulate_portfolio(
        [
            pse.PortfolioStrategyInput(
                "s1", "EURUSD", "H1", df, sigs_next_day, max_holding_bars=1, risk_per_trade_pct=5.0
            )
        ],
        risk_cfg=pse.PortfolioRiskConfig(
            initial_equity=10000.0,
            max_daily_drawdown_percent=50.0,
            max_weekly_drawdown_percent=2.0,
        ),
    )
    assert res_weekly["rejected_counts"].get("weekly_drawdown_breaker", 0) >= 1

    # Equity wipeout <= 0 break (entry at bar 2 open ~1.10, bar 2 stays above SL, then bar 3 gaps open to 0.50 -> >100% loss)
    df_wipe = df.copy()
    df_wipe.iloc[2, df_wipe.columns.get_loc("low")] = 1.0990
    df_wipe.iloc[3, df_wipe.columns.get_loc("open")] = 0.5000
    df_wipe.iloc[3, df_wipe.columns.get_loc("low")] = 0.4900
    res_wipe = pse.simulate_portfolio(
        [pse.PortfolioStrategyInput("s1", "EURUSD", "H1", df_wipe, sigs, max_holding_bars=3, risk_per_trade_pct=50.0)],
        risk_cfg=pse.PortfolioRiskConfig(
            initial_equity=1000.0, max_daily_drawdown_percent=99.0, max_weekly_drawdown_percent=99.0
        ),
    )
    assert res_wipe["final_equity"] == 0.0


def test_portfolio_two_stage_explore_and_sealed_holdout() -> None:
    df1 = _make_bars_df(240, base_price=1.1000, step=0.0005, spread_hl=0.0015)
    df2 = _make_bars_df(240, base_price=1.3000, step=0.0005, spread_hl=0.0015)
    sigs1 = [{"bar_index": i, "direction": "buy" if i % 10 == 0 else "sell"} for i in range(10, 235, 5)]
    sigs2 = [{"bar_index": i, "direction": "buy"} for i in range(12, 235, 10)]
    inputs = [
        pse.PortfolioStrategyInput("strat_a", "EURUSD", "H1", df1, sigs1, max_holding_bars=3, cooldown_bars=0),
        pse.PortfolioStrategyInput("strat_b", "GBPUSD", "H1", df2, sigs2, max_holding_bars=3, cooldown_bars=0),
    ]

    with pytest.raises(ValueError, match="embargo_bars"):
        pse.evaluate_portfolio_stage1_explore(inputs, embargo_bars=-1)
    with pytest.raises(ValueError, match="embargo_bars"):
        pse.audit_portfolio_sealed_holdout(inputs, embargo_bars=-1)
    with pytest.raises(ValueError, match="Insufficient bars"):
        pse.evaluate_portfolio_stage1_explore(
            [pse.PortfolioStrategyInput("s", "EURUSD", "H1", df1.iloc[:30], [])], embargo_bars=24
        )

    stage1 = pse.evaluate_portfolio_stage1_explore(inputs, embargo_bars=12)
    assert stage1["stage"] == "explore"
    assert stage1["boundary_leakage"] is False
    assert "oos_result" not in stage1

    # embargo_bars=0 -> detect_boundary_leakage returns True
    stage1_leak = pse.evaluate_portfolio_stage1_explore(inputs, embargo_bars=0)
    assert stage1_leak["boundary_leakage"] is True

    # Stage 2 with plateau_variants=True (>= 8 OOS trades for CSCV PBO)
    audit = pse.audit_portfolio_sealed_holdout(inputs, embargo_bars=8, plateau_variants=True)
    assert audit["stage"] == "sealed_holdout"
    assert audit["boundary_leakage"] is False
    assert "oos_result" in audit and "oos_2x_stress_result" in audit and "weekly_metrics" in audit
    assert audit["cscv_pbo"]["n_combinations"] > 0

    # Stage 2 with plateau_variants=False and <8 trades branch
    audit_skip = pse.audit_portfolio_sealed_holdout(inputs, embargo_bars=8, plateau_variants=False)
    assert audit_skip["cscv_pbo"]["status"] == "skipped"

    few_inputs = [pse.PortfolioStrategyInput("s1", "EURUSD", "H1", df1, [{"bar_index": 200, "direction": "buy"}])]
    audit_few = pse.audit_portfolio_sealed_holdout(few_inputs, embargo_bars=8, plateau_variants=True)
    assert audit_few["cscv_pbo"]["status"] == "insufficient_trades"


@pytest.mark.asyncio
async def test_custom_backtester_two_stage_sealed_holdout_sqlite(tmp_path: Path) -> None:
    ensure_infra_ports_registered()
    db_file = tmp_path / "sealed_holdout.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    df = _make_bars_df(260, base_price=2600.0, step=2.0, spread_hl=3.0)
    now_end = datetime.now(timezone.utc)
    start_ts = now_end - timedelta(hours=len(df))
    async with session_factory() as s:
        for i, (_, row) in enumerate(df.iterrows()):
            s.add(
                PriceOHLCV(
                    symbol="XAUUSD",
                    timeframe="H1",
                    timestamp=start_ts + timedelta(hours=i),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row["volume"]),
                )
            )
        await s.commit()

    try:
        created = await CustomStrategyService.create_strategy(
            {
                "name": "WF Python Test",
                "mode": "python",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "visual_rules": {
                    "risk": {"sl_mode": "atr", "sl_atr_mult": 1.5, "tp_atr_mult": 3.0, "max_holding_bars": 8}
                },
                "python_code": "def evaluate(bars, indicators):\n    return {'direction': 'buy', 'confidence': 0.75} if len(bars) % 6 == 0 else None\n",
            },
            session_getter=session_factory,
        )
        sid = str(created["id"])

        with pytest.raises(ValueError, match="Unsupported walk-forward stage"):
            await csb.CustomStrategyBacktestRunner.run_walk_forward_oos(
                strategy_id=sid, stage="bad_stage", session_getter=session_factory
            )
        with pytest.raises(ValueError, match="embargo_bars"):
            await csb.CustomStrategyBacktestRunner.run_walk_forward_oos(
                strategy_id=sid, embargo_bars=-1, session_getter=session_factory
            )
        with pytest.raises(ValueError, match="Insufficient bars"):
            await csb.CustomStrategyBacktestRunner.run_walk_forward_oos(
                strategy_id=sid, days=20, embargo_bars=500, session_getter=session_factory
            )

        explore = await csb.CustomStrategyBacktestRunner.run_walk_forward_oos(
            strategy_id=sid, days=20, embargo_bars=24, stage="explore", session_getter=session_factory
        )
        assert explore["stage"] == "explore"
        assert explore["boundary_leakage"] is False
        assert "oos_metrics" not in explore and "oos_trades" not in explore

        holdout = await csb.CustomStrategyBacktestRunner.run_walk_forward_oos(
            strategy_id=sid, days=20, embargo_bars=24, stage="sealed_holdout", session_getter=session_factory
        )
        assert holdout["stage"] == "sealed_holdout"
        assert holdout["boundary_leakage"] is False
        assert "oos_metrics" in holdout and "oos_2x_stress_metrics" in holdout and "weekly_metrics" in holdout
        assert holdout["oos_metrics"]["total_trades"] >= 1
        assert all("entry_equity" in t and "ret_pct" in t for t in holdout["oos_trades"])

        # Direct _simulate_single_trade with swap_cost_usd & swap_estimator
        bars_ns = [
            SimpleNamespace(
                timestamp=start_ts + timedelta(hours=i),
                open=2600.0,
                high=2605.0,
                low=2595.0,
                close=2601.0,
                volume=100.0,
            )
            for i in range(3)
        ]
        ev = OutcomeEvaluator(apply_costs=True)
        _, tr_swap = csb._simulate_single_trade(
            evaluator=ev,
            bars=bars_ns,
            entry_idx=0,
            symbol="XAUUSD",
            direction="buy",
            entry_price=2600.0,
            stop_loss=2590.0,
            take_profit=2620.0,
            executed_lots=0.1,
            entry_equity=10000.0,
            max_holding_bars=2,
            atr_val=5.0,
            rationale="test",
            confidence=0.8,
            swap_cost_usd=-2.5,
        )
        assert tr_swap["swap_cost_usd"] == -2.5
        assert "entry_equity" in tr_swap and "ret_pct" in tr_swap

        _, tr_est = csb._simulate_single_trade(
            evaluator=ev,
            bars=bars_ns,
            entry_idx=0,
            symbol="XAUUSD",
            direction="buy",
            entry_price=2600.0,
            stop_loss=2590.0,
            take_profit=2620.0,
            executed_lots=0.1,
            entry_equity=10000.0,
            max_holding_bars=2,
            atr_val=5.0,
            rationale="test",
            confidence=0.8,
            swap_estimator=lambda sym, d, lots, hrs, ts: -1.25,
        )
        assert tr_est["swap_cost_usd"] == -1.25
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_simulation_handler_fail_closed_and_weekly_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.strategies.registry as sr_mod

    class _DummyStrat(sr_mod.EdgeStrategy):
        pass

    monkeypatch.setitem(sr_mod.STRATEGY_REGISTRY, "smc_fvg_test", _DummyStrat)
    session = MagicMock()

    # Unknown strategy must fail-closed with available_strategies (no silent fallback!)
    res_err = await handle_run_strategy_backtest(
        {"strategy": "nonexistent_strategy_xyz", "symbol": "EURUSD"},
        session=session,
    )
    assert "error" in res_err
    assert "nonexistent_strategy_xyz" in res_err["error"]
    assert "smc_fvg_test" in res_err["available_strategies"]

    # Valid strategy includes weekly_metrics when trades are present
    t0 = datetime(2026, 9, 7, 10, 0, tzinfo=timezone.utc)
    fake_trade = SimpleNamespace(
        direction="buy",
        entry_time=t0,
        exit_time=t0 + timedelta(hours=4),
        entry_price=1.10,
        exit_price=1.11,
        pnl_pct=1.0,
        pnl_usd=100.0,
        entry_equity=10000.0,
        symbol="EURUSD",
        exit_reason="tp_hit",
    )
    fake_metrics = SimpleNamespace(
        total_trades=1,
        win_rate_pct=100.0,
        profit_factor=2.0,
        sharpe_ratio=1.5,
        sortino_ratio=2.0,
        calmar_ratio=1.2,
        max_drawdown_pct=0.5,
        total_pnl_pct=1.0,
        trades=[fake_trade],
    )
    with patch(
        "monika.application.backtest.isolated_strategy_harness.IsolatedStrategyBacktestHarness"
    ) as mock_harness_cls:
        mock_harness_cls.return_value.run_simulation = AsyncMock(return_value=fake_metrics)
        res_ok = await handle_run_strategy_backtest(
            {"strategy": "smc_fvg_test", "symbol": "EURUSD", "days_back": 30},
            session=session,
        )
    assert res_ok["status"] == "success"
    assert "weekly_metrics" in res_ok
    assert res_ok["weekly_metrics"]["n_trades"] == 1
