# ==============================================================================
# File: tests/indicators/test_causality_no_lookahead.py
# Future-Bar Perturbation Gate: Zero Look-Ahead Leakage Across Domain Indicators
# ==============================================================================

"""
Proves causal invariance: perturbing future bars [split_idx : n] must never change
outputs on prefix [0 : split_idx] across Classic, SMC, and Alpha Zoo indicators.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
from monika.domain.indicators.classic import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_cvd_series,
    compute_donchian_channels,
    compute_ichimoku,
    compute_ichimoku_series,
    compute_keltner_channels,
    compute_macd,
    compute_moving_averages,
    compute_rsi,
    compute_stochastic,
    compute_supertrend,
    compute_vwap,
    compute_yang_zhang_volatility,
)
from monika.domain.indicators.smc import (
    find_fvg,
    find_order_blocks,
    find_swings,
)
from monika.domain.indicators.smc.models import _causal_atr_array


def _make_ohlcv(n: int = 160, seed: int = 11) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2026-01-01", periods=n, freq="1h", tz="UTC")
    close = 100.0 + np.cumsum(rng.normal(0.05, 0.8, n))
    close = np.maximum(close, 10.0)
    open_ = close + rng.normal(0.0, 0.3, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0.4, 0.2, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0.4, 0.2, n))
    vol = rng.uniform(200.0, 2000.0, n)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=dates,
    )


def _shock_future(df: pd.DataFrame, split: int) -> pd.DataFrame:
    mod = df.copy()
    mod.iloc[split:, mod.columns.get_loc("open")] *= 5.0
    mod.iloc[split:, mod.columns.get_loc("high")] *= 6.0
    mod.iloc[split:, mod.columns.get_loc("low")] *= 0.2
    mod.iloc[split:, mod.columns.get_loc("close")] *= 4.5
    mod.iloc[split:, mod.columns.get_loc("volume")] *= 12.0
    return mod


def test_classic_indicators_strict_causality():
    df = _make_ohlcv(160, seed=11)
    split = 120
    mod = _shock_future(df, split)

    np.testing.assert_allclose(
        compute_rsi(df["close"], 14).iloc[:split], compute_rsi(mod["close"], 14).iloc[:split], equal_nan=True
    )
    np.testing.assert_allclose(
        compute_atr(df["high"], df["low"], df["close"], 14).iloc[:split],
        compute_atr(mod["high"], mod["low"], mod["close"], 14).iloc[:split],
        equal_nan=True,
    )
    adx1, p1, m1 = compute_adx(df["high"], df["low"], df["close"], 14)
    adx2, p2, m2 = compute_adx(mod["high"], mod["low"], mod["close"], 14)
    np.testing.assert_allclose(adx1.iloc[:split], adx2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(p1.iloc[:split], p2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(m1.iloc[:split], m2.iloc[:split], equal_nan=True)

    mac1, sig1, h1 = compute_macd(df["close"])
    mac2, sig2, h2 = compute_macd(mod["close"])
    np.testing.assert_allclose(mac1.iloc[:split], mac2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(sig1.iloc[:split], sig2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(h1.iloc[:split], h2.iloc[:split], equal_nan=True)

    bb_u1, bb_m1, bb_l1, _, _ = compute_bollinger_bands(df["close"])
    bb_u2, bb_m2, bb_l2, _, _ = compute_bollinger_bands(mod["close"])
    np.testing.assert_allclose(bb_u1.iloc[:split], bb_u2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(bb_m1.iloc[:split], bb_m2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(bb_l1.iloc[:split], bb_l2.iloc[:split], equal_nan=True)

    np.testing.assert_allclose(
        compute_yang_zhang_volatility(df, 20).iloc[:split],
        compute_yang_zhang_volatility(mod, 20).iloc[:split],
        equal_nan=True,
    )

    ma1 = compute_moving_averages(df["close"], sma_periods=(20,), ema_periods=(20, 50))
    ma2 = compute_moving_averages(mod["close"], sma_periods=(20,), ema_periods=(20, 50))
    np.testing.assert_allclose(ma1["SMA_20"].iloc[:split], ma2["SMA_20"].iloc[:split], equal_nan=True)
    np.testing.assert_allclose(ma1["EMA_20"].iloc[:split], ma2["EMA_20"].iloc[:split], equal_nan=True)
    np.testing.assert_allclose(ma1["EMA_50"].iloc[:split], ma2["EMA_50"].iloc[:split], equal_nan=True)

    st1, sd1 = compute_supertrend(df["high"], df["low"], df["close"], 10, 3.0)
    st2, sd2 = compute_supertrend(mod["high"], mod["low"], mod["close"], 10, 3.0)
    np.testing.assert_allclose(st1.iloc[:split], st2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(sd1.iloc[:split], sd2.iloc[:split], equal_nan=True)

    kc1 = compute_keltner_channels(df["high"], df["low"], df["close"])
    kc2 = compute_keltner_channels(mod["high"], mod["low"], mod["close"])
    np.testing.assert_allclose(kc1[0].iloc[:split], kc2[0].iloc[:split], equal_nan=True)

    dc1 = compute_donchian_channels(df["high"], df["low"], df["close"])
    dc2 = compute_donchian_channels(mod["high"], mod["low"], mod["close"])
    np.testing.assert_allclose(dc1[0].iloc[:split], dc2[0].iloc[:split], equal_nan=True)

    np.testing.assert_allclose(
        compute_vwap(df["high"], df["low"], df["close"], df["volume"], window=20).iloc[:split],
        compute_vwap(mod["high"], mod["low"], mod["close"], mod["volume"], window=20).iloc[:split],
        equal_nan=True,
    )
    np.testing.assert_allclose(
        compute_cvd_series(df["open"], df["high"], df["low"], df["close"], df["volume"]).iloc[:split],
        compute_cvd_series(mod["open"], mod["high"], mod["low"], mod["close"], mod["volume"]).iloc[:split],
        equal_nan=True,
    )

    k1, d1 = compute_stochastic(df["high"], df["low"], df["close"])
    k2, d2 = compute_stochastic(mod["high"], mod["low"], mod["close"])
    np.testing.assert_allclose(k1.iloc[:split], k2.iloc[:split], equal_nan=True)
    np.testing.assert_allclose(d1.iloc[:split], d2.iloc[:split], equal_nan=True)

    ich1 = compute_ichimoku_series(df["high"], df["low"], df["close"])
    ich2 = compute_ichimoku_series(mod["high"], mod["low"], mod["close"])
    for key in ("tenkan_sen", "kijun_sen", "senkou_span_a", "senkou_span_b", "chikou_span"):
        np.testing.assert_allclose(ich1[key].iloc[:split], ich2[key].iloc[:split], equal_nan=True)
    snap1 = compute_ichimoku(df.iloc[:split])
    assert isinstance(snap1, dict) and snap1["status"] == "success"


def test_smc_detectors_prefix_invariance():
    df = _make_ohlcv(160, seed=29)
    split = 120
    split_ts = df.index[split]
    mod = _shock_future(df, split)

    lookback = 3
    sh1, sl1 = find_swings(df, swing_window=lookback)
    sh2, sl2 = find_swings(mod, swing_window=lookback)
    sh1_pre = sh1[sh1["confirmed_at"] < split_ts]
    sh2_pre = sh2[sh2["confirmed_at"] < split_ts]
    sl1_pre = sl1[sl1["confirmed_at"] < split_ts]
    sl2_pre = sl2[sl2["confirmed_at"] < split_ts]
    assert list(zip(sh1_pre["timestamp"], sh1_pre["price"])) == list(zip(sh2_pre["timestamp"], sh2_pre["price"]))
    assert list(zip(sl1_pre["timestamp"], sl1_pre["price"])) == list(zip(sl2_pre["timestamp"], sl2_pre["price"]))

    cutoff_fvg = df.index[split - 1]
    fvg1 = [f for f in find_fvg(df, "XAUUSD", "H1") if f.formed_at < cutoff_fvg]
    fvg2 = [f for f in find_fvg(mod, "XAUUSD", "H1") if f.formed_at < cutoff_fvg]
    assert [(f.formed_at, f.direction, f.gap_low, f.gap_high) for f in fvg1] == [
        (f.formed_at, f.direction, f.gap_low, f.gap_high) for f in fvg2
    ]

    from monika.core.native.rust_bridge import find_order_blocks_f64

    atr1 = _causal_atr_array(df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy(), period=14)
    atr2 = _causal_atr_array(mod["high"].to_numpy(), mod["low"].to_numpy(), mod["close"].to_numpy(), period=14)
    np.testing.assert_allclose(atr1[:split], atr2[:split], rtol=1e-12, atol=1e-12)

    raw1 = find_order_blocks_f64(
        df["open"].to_numpy(float),
        df["high"].to_numpy(float),
        df["low"].to_numpy(float),
        df["close"].to_numpy(float),
        atr1,
    )
    raw2 = find_order_blocks_f64(
        mod["open"].to_numpy(float),
        mod["high"].to_numpy(float),
        mod["low"].to_numpy(float),
        mod["close"].to_numpy(float),
        atr2,
    )
    assert raw1 is not None and raw2 is not None
    ob_pre_1 = [
        (int(raw1[0][k]), int(raw1[1][k]), float(raw1[2][k]), float(raw1[3][k]), int(raw1[4][k]))
        for k in range(len(raw1[0]))
        if int(raw1[0][k]) < split - 10
    ]
    ob_pre_2 = [
        (int(raw2[0][k]), int(raw2[1][k]), float(raw2[2][k]), float(raw2[3][k]), int(raw2[4][k]))
        for k in range(len(raw2[0]))
        if int(raw2[0][k]) < split - 10
    ]
    assert ob_pre_1 == ob_pre_2

    cutoff_ob_ts = df.index[split - 10]
    ob_prefix = find_order_blocks(df.iloc[:split], "XAUUSD", "H1")
    ob_mod_prefix = find_order_blocks(mod.iloc[:split], "XAUUSD", "H1")
    assert len(ob_prefix) > 0
    assert ob_prefix == ob_mod_prefix

    ob_full = find_order_blocks(df, "XAUUSD", "H1")
    ob_mod = find_order_blocks(mod, "XAUUSD", "H1")
    prefix_by_key = {(o.direction, o.formed_at): o for o in ob_prefix}

    shared_keys: list[tuple[str, object]] = []
    for label, ob_series in (("unmodified", ob_full), ("shocked_future", ob_mod)):
        for ob in ob_series:
            if ob.formed_at < cutoff_ob_ts:
                key = (ob.direction, ob.formed_at)
                if key in prefix_by_key:
                    ref = prefix_by_key[key]
                    assert (ob.price_high, ob.price_low, ob.confirmed_at) == (
                        ref.price_high,
                        ref.price_low,
                        ref.confirmed_at,
                    ), f"OrderBlock look-ahead mismatch ({label}) at {key}"
                    if ob.mitigated_at is not None and ob.mitigated_at < split_ts:
                        assert ob.mitigated_at == ref.mitigated_at
                    if label == "shocked_future":
                        shared_keys.append(key)
    assert len(shared_keys) >= 2


def test_all_1d_alpha_factors_strict_causality():
    df = _make_ohlcv(150, seed=7)
    split = 110
    mod = _shock_future(df, split)

    df_factors = FactorRegistry.list_factors(requires_cross_section=False)
    assert len(df_factors) >= 150

    for meta in df_factors:
        s1 = FactorRegistry.compute(meta.name, df, strict_masking=True).iloc[:split]
        s2 = FactorRegistry.compute(meta.name, mod, strict_masking=True).iloc[:split]
        np.testing.assert_allclose(
            s1.to_numpy(dtype=np.float64),
            s2.to_numpy(dtype=np.float64),
            rtol=1e-9,
            atol=1e-12,
            equal_nan=True,
            err_msg=f"Look-ahead leak detected in causal 1D factor '{meta.name}'",
        )
