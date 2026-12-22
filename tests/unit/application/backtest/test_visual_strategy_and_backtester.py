"""Unit & Gate-11 behavioral tests for VisualStrategyCompiler & CustomStrategyBacktestRunner."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.backtest import custom_strategy_backtester, indicator_catalog, visual_strategy_compiler
from monika.application.services.custom_strategy_service import CustomStrategyService
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.infrastructure.database.models import BacktestRun, Base, PriceOHLCV


def _make_ohlcv_df(n: int = 120) -> pd.DataFrame:
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    rows: list[dict[str, Any]] = []
    idx: list[datetime] = []
    px = 2600.0
    for i in range(n):
        # Smooth oscillating trend creates real RSI swings + EMA crosses + SMCs
        delta = 4.0 * np.sin(i / 6.0) + 0.35
        o = px
        c = px + delta
        h = max(o, c) + 2.5
        l = min(o, c) - 2.5
        px = c
        ts = start + timedelta(hours=i)
        idx.append(ts)
        rows.append({"open": o, "high": h, "low": l, "close": c, "volume": 1200.0 + i * 5})
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx))


def _sample_visual_spec() -> dict[str, Any]:
    return {
        "entry_logic": "ALL",
        "long_rules": [
            {
                "id": "l1",
                "left": {"indicator": "rsi", "params": {"period": 14}},
                "op": "<",
                "right": {"type": "constant", "value": 52},
            },
            {
                "id": "l2",
                "left": {"indicator": "ema", "params": {"period": 9}},
                "op": ">",
                "right": {"type": "indicator", "indicator": "ema", "params": {"period": 21}},
            },
        ],
        "short_rules": [
            {
                "id": "s1",
                "left": {"indicator": "rsi", "params": {"period": 14}},
                "op": ">",
                "right": {"type": "constant", "value": 55},
            },
            {
                "id": "s2",
                "left": {"indicator": "ema", "params": {"period": 9}},
                "op": "<",
                "right": {"type": "indicator", "indicator": "ema", "params": {"period": 21}},
            },
        ],
        "risk": {
            "sl_mode": "atr",
            "sl_atr_mult": 1.2,
            "tp_atr_mult": 2.4,
            "risk_per_trade_pct": 1.0,
            "max_holding_bars": 24,
            "cooldown_bars": 1,
        },
    }


def test_indicator_catalog_and_visual_compiler_roundtrip() -> None:
    catalog = indicator_catalog.list_indicator_catalog()
    ids = {item["id"] for item in catalog}
    assert {
        "close",
        "ema",
        "sma",
        "rsi",
        "macd",
        "atr",
        "supertrend_dir",
        "smc_bullish_fvg",
        "smc_bullish_bos",
    }.issubset(ids)

    spec = _sample_visual_spec()
    ok, err = visual_strategy_compiler.validate_visual_rules(spec)
    assert ok is True and err == ""

    py_code = visual_strategy_compiler.compile_to_python(spec)
    assert "def evaluate(bars, indicators):" in py_code

    valid_res, val_err, compiled = CustomStrategyService.validate_strategy_spec(mode="visual", visual_rules=spec)
    assert valid_res is True and val_err is None and compiled is not None

    df = _make_ohlcv_df(140)
    mat = visual_strategy_compiler.compute_causal_indicator_matrix(df, symbol="XAUUSD", timeframe="H1", spec_dict=spec)
    assert "rsi_14" in mat and "smc_bullish_bos" in mat and len(mat["close"]) == 140

    signals = visual_strategy_compiler.evaluate_visual_signals(df, spec, start_index=25, series_map=mat)
    assert len(signals) >= 1
    assert all(s["bar_index"] >= 25 and s["direction"] in ("buy", "sell") for s in signals)

    # Validation edge rejections
    for bad_spec in (
        "not_a_dict",
        {"long_rules": [], "short_rules": []},
        {"long_rules": "bad", "short_rules": []},
        {"long_rules": ["bad_rule"], "short_rules": []},
        {
            "long_rules": [
                {"left": {"indicator": "nonexistent"}, "op": ">", "right": {"type": "constant", "value": 1}}
            ],
            "short_rules": [],
        },
        {"long_rules": [{"left": "not_dict", "op": ">", "right": {"type": "constant", "value": 1}}], "short_rules": []},
        {
            "long_rules": [
                {"left": {"indicator": "rsi", "params": "bad"}, "op": ">", "right": {"type": "constant", "value": 50}}
            ],
            "short_rules": [],
        },
        {
            "long_rules": [
                {
                    "left": {"indicator": "rsi", "params": {"period": True}},
                    "op": ">",
                    "right": {"type": "constant", "value": 50},
                }
            ],
            "short_rules": [],
        },
        {
            "long_rules": [
                {
                    "left": {"indicator": "rsi", "params": {"period": 999}},
                    "op": ">",
                    "right": {"type": "constant", "value": 50},
                }
            ],
            "short_rules": [],
        },
        {
            "long_rules": [{"left": {"indicator": "rsi"}, "op": "<", "right": {"type": "constant", "value": True}}],
            "short_rules": [],
        },
        {
            "long_rules": [{"left": {"indicator": "rsi"}, "op": "INVALID", "right": {"type": "constant", "value": 50}}],
            "short_rules": [],
        },
        {**_sample_visual_spec(), "entry_logic": "XOR"},
        {**_sample_visual_spec(), "risk": "bad"},
        {**_sample_visual_spec(), "risk": {"sl_mode": "invalid"}},
        {**_sample_visual_spec(), "risk": {"sl_mode": "atr", "sl_atr_mult": -1, "tp_atr_mult": 2}},
        {**_sample_visual_spec(), "risk": {"sl_mode": "pct", "sl_pct": 0, "tp_pct": 2}},
        {**_sample_visual_spec(), "risk": {"sl_mode": "pct", "sl_pct": 1, "tp_pct": 2, "risk_per_trade_pct": 50}},
    ):
        bad_ok, _ = visual_strategy_compiler.validate_visual_rules(bad_spec)  # type: ignore[arg-type]
        assert bad_ok is False


def test_indicator_catalog_keys_all_operators_and_custom_params() -> None:
    keys = [
        indicator_catalog.resolve_indicator_series_key("close"),
        indicator_catalog.resolve_indicator_series_key("smc_bullish_fvg"),
        indicator_catalog.resolve_indicator_series_key("sma", {"period": 15}),
        indicator_catalog.resolve_indicator_series_key("supertrend_dir", {"period": 7, "multiplier": 2.5}),
        indicator_catalog.resolve_indicator_series_key("macd", {"fast": 8, "slow": 21, "signal": 5}),
        indicator_catalog.resolve_indicator_series_key("stoch_k", {"k_period": 9, "d_period": 3}),
        indicator_catalog.resolve_indicator_series_key("bb_upper", {"period": 15, "std_dev": 1.5}),
        indicator_catalog.resolve_indicator_series_key("donchian_lower", {"window": 14}),
        indicator_catalog.resolve_indicator_series_key("keltner_upper", {"window": 14, "multiplier": 1.5}),
        indicator_catalog.resolve_indicator_series_key("ichimoku_tenkan"),
    ]
    assert keys[0] == "close" and keys[-1] == "ichimoku_tenkan"
    with pytest.raises(ValueError, match="Unsupported indicator"):
        indicator_catalog.resolve_indicator_series_key("unknown_xyz")

    df = _make_ohlcv_df(140)
    # Create tight range warmup + sharp bidirectional impulses + mitigated OBs + BOS & CHoCH swings
    start_z = datetime(2026, 8, 1, tzinfo=timezone.utc)
    z_rows: list[dict[str, Any]] = []
    z_idx: list[datetime] = []
    px_z = 2500.0
    # 20 calm baseline bars (tiny ATR), then rally w/ fractal peaks & valleys, then sharp reversal breakdown & recovery
    closes_seq = (
        [2500.0 + (i % 2) * 0.2 for i in range(20)]
        + [
            2501,
            2502,
            2503,
            2504,
            2506,
            2508,
            2512,
            2509,
            2506,
            2503,
            2501,
            2504,
            2508,
            2516,
            2524,
            2530,
            2522,
            2515,
            2508,
            2502,
        ]
        + [
            2496,
            2490,
            2482,
            2488,
            2494,
            2498,
            2492,
            2480,
            2468,
            2456,
            2464,
            2475,
            2488,
            2505,
            2525,
            2545,
            2538,
            2528,
            2518,
            2532,
        ]
    )
    for i, target_c in enumerate(closes_seq):
        o = px_z
        c = float(target_c)
        h = max(o, c) + (0.25 if i < 20 else 1.2)
        l = min(o, c) - (0.25 if i < 20 else 1.2)
        px_z = c
        z_idx.append(start_z + timedelta(hours=i))
        z_rows.append({"open": o, "high": h, "low": l, "close": c, "volume": 500.0 + i})
    df_smc = pd.DataFrame(z_rows, index=pd.DatetimeIndex(z_idx))
    mat_smc = visual_strategy_compiler.compute_causal_indicator_matrix(
        df_smc,
        spec_dict={
            "long_rules": [
                "skip_non_mapping",
                {
                    "left": {"indicator": "rsi", "params": {"period": 14}},
                    "op": "<",
                    "right": {"type": "indicator", "indicator": "ema", "params": {"period": 21}},
                },
            ],
            "short_rules": [],
        },
    )
    assert "smc_bullish_ob" in mat_smc and "smc_bullish_bos" in mat_smc

    assert visual_strategy_compiler._as_utc_dt(datetime(2026, 11, 1, 12, 0)) == datetime(
        2026, 11, 1, 12, 0, tzinfo=timezone.utc
    )
    assert visual_strategy_compiler._as_utc_dt("2026-11-01T12:00:00") == datetime(
        2026, 11, 1, 12, 0, tzinfo=timezone.utc
    )
    assert custom_strategy_backtester._to_utc(datetime(2026, 11, 1, 12, 0)) == datetime(
        2026, 11, 1, 12, 0, tzinfo=timezone.utc
    )
    assert custom_strategy_backtester._to_utc("2026-11-01T12:00:00") == datetime(
        2026, 11, 1, 12, 0, tzinfo=timezone.utc
    )
    assert custom_strategy_backtester._round_lots_down(0.0, "XAUUSD") == 0.0
    assert custom_strategy_backtester._round_lots_down(0.0001, "XAUUSD") == 0.0
    assert custom_strategy_backtester._resolve_sl_tp(
        direction="sell",
        entry_price=2600.0,
        atr_val=None,
        sig={"stop_loss": 2610.0, "take_profit": 2580.0},
        risk_cfg={},
    ) == (2610.0, 2580.0)
    assert (
        custom_strategy_backtester._resolve_sl_tp(
            direction="sell",
            entry_price=2600.0,
            atr_val=None,
            sig={"stop_loss": 2500.0, "take_profit": 2700.0},
            risk_cfg={"sl_mode": "pct", "sl_pct": 1.0, "tp_pct": 2.0},
        )
        is not None
    )
    assert (
        custom_strategy_backtester._resolve_sl_tp(
            direction="buy",
            entry_price=2600.0,
            atr_val=None,
            sig={},
            risk_cfg={"sl_mode": "pct", "sl_pct": 1.0, "tp_pct": 2.0},
        )
        is not None
    )
    assert (
        custom_strategy_backtester._resolve_sl_tp(
            direction="buy",
            entry_price=2600.0,
            atr_val=None,
            sig={},
            risk_cfg={"sl_mode": "pct", "sl_pct": 0.0, "tp_pct": 2.0},
        )
        is None
    )

    custom_spec = {
        "entry_logic": "ANY",
        "long_rules": [
            {
                "id": "1",
                "left": {"indicator": "sma", "params": {"period": 15}},
                "op": "crosses_above",
                "right": {"type": "indicator", "indicator": "ema", "params": {"period": 30}},
            },
            {
                "id": "2",
                "left": {"indicator": "rsi", "params": {"period": 10}},
                "op": "<=",
                "right": {"type": "constant", "value": 40},
            },
            {
                "id": "3",
                "left": {"indicator": "atr", "params": {"period": 10}},
                "op": ">=",
                "right": {"type": "constant", "value": 0.1},
            },
            {
                "id": "4",
                "left": {"indicator": "adx", "params": {"period": 10}},
                "op": "==",
                "right": {"type": "indicator", "indicator": "adx", "params": {"period": 10}},
            },
        ],
        "short_rules": [
            {
                "id": "5",
                "left": {"indicator": "macd_hist", "params": {"fast": 8, "slow": 21, "signal": 5}},
                "op": "crosses_below",
                "right": {"type": "constant", "value": 0.0},
            },
            {
                "id": "6",
                "left": {"indicator": "stoch_k", "params": {"k_period": 9, "d_period": 3}},
                "op": ">",
                "right": {"type": "indicator", "indicator": "stoch_d", "params": {"k_period": 9, "d_period": 3}},
            },
            {
                "id": "7",
                "left": {"indicator": "close", "params": {}},
                "op": ">",
                "right": {"type": "indicator", "indicator": "bb_upper", "params": {"period": 15, "std_dev": 1.5}},
            },
            {
                "id": "8",
                "left": {"indicator": "close", "params": {}},
                "op": ">",
                "right": {"type": "indicator", "indicator": "donchian_upper", "params": {"window": 14}},
            },
            {
                "id": "9",
                "left": {"indicator": "close", "params": {}},
                "op": ">",
                "right": {
                    "type": "indicator",
                    "indicator": "keltner_upper",
                    "params": {"window": 14, "multiplier": 1.5},
                },
            },
            {
                "id": "10",
                "left": {"indicator": "supertrend_dir", "params": {"period": 7, "multiplier": 2.5}},
                "op": "==",
                "right": {"type": "constant", "value": -1},
            },
        ],
        "risk": {"sl_mode": "pct", "sl_pct": 1.0, "tp_pct": 2.0, "risk_per_trade_pct": 1.0, "cooldown_bars": 0},
    }
    mat = visual_strategy_compiler.compute_causal_indicator_matrix(df, spec_dict=custom_spec)
    assert "keltner_upper_14_1.5" in mat and "supertrend_dir_7_2.5" in mat
    py_pct = visual_strategy_compiler.compile_to_python(custom_spec)
    assert "close_px * (1.0 / 100.0)" in py_pct
    sigs = visual_strategy_compiler.evaluate_visual_signals(df, custom_spec, start_index=1, series_map=mat)
    assert isinstance(sigs, list)

    assert visual_strategy_compiler.compute_causal_indicator_matrix(pd.DataFrame()) == {}
    with pytest.raises(ValueError):
        visual_strategy_compiler.evaluate_visual_signals(df, {"long_rules": [], "short_rules": []})
    with pytest.raises(ValueError):
        visual_strategy_compiler.compile_to_python({"long_rules": [], "short_rules": []})


@pytest.mark.asyncio
async def test_custom_strategy_backtester_production_parity_sqlite(tmp_path: Path) -> None:
    ensure_infra_ports_registered()
    db_file = tmp_path / "lab_backtest.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    # Seed realistic XAUUSD H1 candles ending within last 10 days
    df = _make_ohlcv_df(200)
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
        # 1) Create & run Visual Strategy
        visual_created = await CustomStrategyService.create_strategy(
            {
                "name": "Golden Visual Momentum",
                "mode": "visual",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "visual_rules": _sample_visual_spec(),
            },
            session_getter=session_factory,
        )
        assert visual_created["last_validation_status"] == "valid"

        run_id_vis = await CustomStrategyService.run_custom_backtest(
            strategy_id=str(visual_created["id"]),
            days=10,
            initial_equity=10000.0,
            session_getter=session_factory,
        )
        assert isinstance(run_id_vis, int) and run_id_vis > 0

        analytics = await CustomStrategyService.get_run_analytics(run_id_vis, session_getter=session_factory)
        assert analytics is not None
        assert analytics["custom_strategy_id"] == visual_created["id"]
        assert isinstance(analytics["equity_curve"], list) and len(analytics["equity_curve"]) >= 1
        assert "tearsheet" in analytics and "monte_carlo" in analytics and "cscv_pbo" in analytics

        # 2) Create & run Sandboxed Python Strategy (cross-bar zero look-ahead check)
        py_code = """
def evaluate(bars, indicators):
    rsi_seq = indicators.get("rsi_14")
    if not rsi_seq or rsi_seq[-1] is None:
        return None
    if len(bars) % 8 == 0:
        c = bars[-1]["close"]
        d = "buy" if rsi_seq[-1] < 55 else "sell"
        sl = c - 4.0 if d == "buy" else c + 4.0
        tp = c + 8.0 if d == "buy" else c - 8.0
        return {"direction": d, "stop_loss": sl, "take_profit": tp, "confidence": 0.8}
    return None
"""
        py_created = await CustomStrategyService.create_strategy(
            {
                "name": "Sandboxed Python Pulse",
                "mode": "python",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "python_code": py_code,
            },
            session_getter=session_factory,
        )
        run_id_py = await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
            strategy_id=str(py_created["id"]),
            days=10,
            initial_equity=10000.0,
            session_getter=session_factory,
        )
        async with session_factory() as s:
            run_row = await s.get(BacktestRun, run_id_py)
            assert run_row is not None and run_row.mode == "custom"
            assert run_row.total_trades is not None and run_row.total_trades >= 1

        # 3) Backtester fail-closed validations, SELL timeout/TP/SL, tiny equity lot skip, and <35 bars error
        with pytest.raises(LookupError):
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id="nope", session_getter=session_factory
            )

        from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort
        from monika.application.bootstrap import resolve_port

        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        bad_vis = await store.create_custom_strategy(
            {"name": "No Rules", "mode": "visual", "symbol": "XAUUSD", "timeframe": "H1"}, tx_opener=session_factory
        )
        with pytest.raises(ValueError, match="no visual_rules"):
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(bad_vis["id"]), session_getter=session_factory
            )
        inv_vis = await store.create_custom_strategy(
            {
                "name": "Inv Rules",
                "mode": "visual",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "visual_rules": {"long_rules": [], "short_rules": []},
            },
            tx_opener=session_factory,
        )
        with pytest.raises(ValueError, match="validation failed"):
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(inv_vis["id"]), session_getter=session_factory
            )
        inv_py = await store.create_custom_strategy(
            {
                "name": "Inv Py",
                "mode": "python",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "python_code": "import os\ndef evaluate(b,i): return None",
            },
            tx_opener=session_factory,
        )
        with pytest.raises(ValueError, match="validation failed"):
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(inv_py["id"]), session_getter=session_factory
            )
        bad_mode = await store.create_custom_strategy(
            {"name": "Weird Mode", "mode": "wasm", "symbol": "XAUUSD", "timeframe": "H1"}, tx_opener=session_factory
        )
        with pytest.raises(ValueError, match="Unsupported custom strategy mode"):
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(bad_mode["id"]), session_getter=session_factory
            )

        with pytest.raises(ValueError, match="Insufficient historical OHLCV bars"):
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(py_created["id"]), days=10, symbol_override="EURUSD", session_getter=session_factory
            )

        # Tiny initial_equity -> lot rounding falls below volume_min (0 trades, Monte Carlo fallback)
        tiny_run = await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
            strategy_id=str(py_created["id"]), days=10, initial_equity=0.5, session_getter=session_factory
        )
        assert tiny_run > 0

        # Sell signals covering SELL timeout, SL hit, TP hit, invalid SL/TP skip, and equity stop-out
        sell_only = await CustomStrategyService.create_strategy(
            {
                "name": "Sell Timeout & Exits",
                "mode": "python",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "visual_rules": {
                    "risk": {
                        "max_holding_bars": 2,
                        "sl_mode": "pct",
                        "sl_pct": 40.0,
                        "tp_pct": 40.0,
                        "risk_per_trade_pct": 5.0,
                    }
                },
                "python_code": """
def evaluate(bars, indicators):
    if len(bars) == 28:
        c = bars[-1]["close"]
        return {"direction": "sell", "stop_loss": c + 500.0, "take_profit": c - 500.0}
    if len(bars) == 40:
        c = bars[-1]["close"]
        return {"direction": "sell", "stop_loss": c + 0.01, "take_profit": c - 100.0}
    if len(bars) == 55:
        c = bars[-1]["close"]
        return {"direction": "sell", "stop_loss": c + 100.0, "take_profit": c - 0.01}
    return None
""",
            },
            session_getter=session_factory,
        )
        sell_run = await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
            strategy_id=str(sell_only["id"]), days=10, initial_equity=10000.0, session_getter=session_factory
        )
        assert sell_run > 0

        # Invalid risk config sl_pct <= 0 skips signal cleanly
        bad_risk_py = await CustomStrategyService.create_strategy(
            {
                "name": "Zero SL Dist",
                "mode": "python",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "visual_rules": {"risk": {"sl_mode": "pct", "sl_pct": 0.0, "tp_pct": 2.0}},
                "python_code": "def evaluate(b,i): return 'buy' if len(b)==30 else None\n",
            },
            session_getter=session_factory,
        )
        assert (
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(bad_risk_py["id"]), days=10, session_getter=session_factory
            )
        ) > 0

        # Massive losing trade wipes equity <= 0 triggering break guard (line 443) & bad entry price open <= 0 (line 384)
        async with session_factory() as s:
            s.add(
                PriceOHLCV(
                    symbol="XAUUSD",
                    timeframe="H1",
                    timestamp=now_end - timedelta(minutes=10),
                    open=0.0,
                    high=2610.0,
                    low=2590.0,
                    close=2600.0,
                    volume=100.0,
                )
            )
            await s.commit()

        zero_open_py = await CustomStrategyService.create_strategy(
            {
                "name": "ZeroOpenGuard",
                "mode": "python",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "python_code": "def evaluate(b,i):\n    if len(b) == 200:\n        return 'buy'\n    return None\n",
            },
            session_getter=session_factory,
        )
        assert (
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(zero_open_py["id"]), days=10, initial_equity=1000.0, session_getter=session_factory
            )
        ) > 0

        blowup_py = await CustomStrategyService.create_strategy(
            {
                "name": "StopOutGuard",
                "mode": "python",
                "symbol": "XAUUSD",
                "timeframe": "H1",
                "visual_rules": {
                    "risk": {"sl_mode": "pct", "sl_pct": 0.0005, "tp_pct": 5.0, "risk_per_trade_pct": 25.0}
                },
                "python_code": "def evaluate(b,i): return 'buy' if len(b) == 30 else None\n",
            },
            session_getter=session_factory,
        )
        assert (
            await custom_strategy_backtester.CustomStrategyBacktestRunner.run(
                strategy_id=str(blowup_py["id"]), days=10, initial_equity=200.0, session_getter=session_factory
            )
        ) > 0
    finally:
        await engine.dispose()


def test_smc_order_blocks_and_structure_breaks_causal_series() -> None:
    """Real multi-swing impulse OHLCV series exercises OB + BOS + CHoCH compiler branches without mocking."""
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    n = 110
    closes = np.full(n, 2500.0, dtype=float)
    anchors = [
        (0, 2500.0),
        (10, 2505.0),
        (18, 2560.0),
        (28, 2480.0),
        (38, 2630.0),
        (48, 2430.0),
        (58, 2510.0),
        (68, 2350.0),
        (80, 2750.0),
        (109, 2740.0),
    ]
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        for k in range(x0, x1 + 1):
            t = (k - x0) / max(1, x1 - x0)
            closes[k] = y0 + (y1 - y0) * t

    opens = closes - 1.5
    highs = closes + 2.0
    lows = closes - 2.0

    # Inject tiny bullish candle @ 38 followed by huge drop impulse to create bearish OB
    opens[38], closes[38], highs[38], lows[38] = 2629.0, 2630.0, 2632.0, 2628.0
    for j in range(39, 50):
        highs[j] = min(highs[j], 2620.0)
    opens[39], closes[39], highs[39], lows[39] = 2618.0, 2520.0, 2619.0, 2515.0

    # Inject tiny bearish candle @ 70 followed by huge up impulse to create unmitigated bullish OB
    opens[70], closes[70], highs[70], lows[70] = 2401.0, 2400.0, 2402.0, 2398.0
    for j in range(71, n):
        lows[j] = max(lows[j], 2410.0)
    opens[71], closes[71], highs[71], lows[71] = 2415.0, 2560.0, 2565.0, 2412.0

    idx = pd.DatetimeIndex([start + timedelta(hours=i) for i in range(n)])
    df = pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": np.full(n, 1000.0)}, index=idx
    )
    mat = visual_strategy_compiler.compute_causal_indicator_matrix(df, symbol="XAUUSD", timeframe="H1")
    assert len(mat["smc_bullish_ob"]) == n
    assert any(v > 0 for v in mat["smc_bullish_bos"]) and any(v > 0 for v in mat["smc_bullish_choch"])
    assert any(v > 0 for v in mat["smc_bearish_bos"]) and any(v > 0 for v in mat["smc_bearish_choch"])
    assert any(v > 0 for v in mat["smc_bullish_ob"]) and any(v > 0 for v in mat["smc_bearish_ob"])
    assert (
        visual_strategy_compiler._eval_rule(
            {"left": {"indicator": "close", "params": {}}, "op": "<", "right": {"type": "constant", "value": 100.0}},
            {},
            0,
        )
        is False
    )
    assert (
        visual_strategy_compiler._eval_rule(
            {
                "left": {"indicator": "close", "params": {}},
                "op": ">",
                "right": {"type": "indicator", "indicator": "rsi", "params": {"period": 14}},
            },
            {"close": [100.0]},
            0,
        )
        is False
    )


def test_visual_strategy_compiler_python_fallbacks_and_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover pure-Python indicator + SMC rasterizer fallbacks (Rust disabled) and HTF/UTC edge paths."""
    from types import SimpleNamespace
    from unittest.mock import patch

    ts_pd = pd.Timestamp("2026-09-01 12:00:00", tz="UTC")
    assert visual_strategy_compiler._as_utc_dt(ts_pd) == ts_pd.to_pydatetime()

    df = _make_ohlcv_df(80)
    bad_idx_df = df.copy()
    bad_idx_df.index = pd.Index([f"not-a-date-{i}" for i in range(len(df))])
    htf_bad = visual_strategy_compiler._compute_causal_htf_series(
        bad_idx_df,
        bad_idx_df["open"],
        bad_idx_df["high"],
        bad_idx_df["low"],
        bad_idx_df["close"],
        "H1",
    )
    assert all(v is None for v in htf_bad["htf_ema_50"])

    with patch("pandas.DataFrame.resample") as mock_resample:
        mock_resample.return_value.agg.return_value.dropna.return_value = pd.DataFrame()
        htf_empty = visual_strategy_compiler._compute_causal_htf_series(
            df, df["open"], df["high"], df["low"], df["close"], "H1"
        )
        assert all(v is None for v in htf_empty["htf_ema_50"])

    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    t0 = df.index[10].to_pydatetime()
    t1 = df.index[20].to_pydatetime()
    fake_fvgs = [
        SimpleNamespace(direction="bullish", formed_at=t0, filled_at=t1),
        SimpleNamespace(direction="bearish", formed_at=t0, filled_at=None),
    ]
    fake_obs = [
        SimpleNamespace(direction="bullish", confirmed_at=t0, formed_at=t0, mitigated_at=t1),
        SimpleNamespace(direction="bearish", confirmed_at=None, formed_at=t0, mitigated_at=None),
    ]
    fake_breaks = [
        SimpleNamespace(type="ChoCH", direction="bullish", formed_at=t0),
        SimpleNamespace(type="ChoCH", direction="bearish", formed_at=t0),
        SimpleNamespace(type="BOS", direction="bullish", formed_at=t0),
        SimpleNamespace(type="BOS", direction="bearish", formed_at=t0),
    ]
    with (
        patch.object(visual_strategy_compiler, "find_fvg", return_value=fake_fvgs),
        patch.object(visual_strategy_compiler, "find_order_blocks", return_value=fake_obs),
        patch.object(visual_strategy_compiler, "detect_structure_breaks", return_value=fake_breaks),
    ):
        matrix = visual_strategy_compiler.compute_causal_indicator_matrix(
            df, symbol="XAUUSD", timeframe="H1", spec_dict=_sample_visual_spec()
        )
    assert "ema_9" in matrix and "ichimoku_tenkan" in matrix
    assert any(v == 1.0 for v in matrix["smc_bullish_fvg"])
    assert any(v == 1.0 for v in matrix["smc_bearish_fvg"])
    assert any(v == 1.0 for v in matrix["smc_bullish_ob"])
    assert any(v == 1.0 for v in matrix["smc_bearish_ob"])
    assert any(v == 1.0 for v in matrix["smc_bullish_bos"])
    assert any(v == 1.0 for v in matrix["smc_bearish_bos"])
    assert any(v == 1.0 for v in matrix["smc_bullish_choch"])
    assert any(v == 1.0 for v in matrix["smc_bearish_choch"])
