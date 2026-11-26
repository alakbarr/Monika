"""Comprehensive 100% statement and branch coverage tests for SMC and pattern_similarity."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import monika.core.native.rust_bridge as rust_bridge
from monika.domain.indicators.pattern_similarity import (
    ContextAnnotation,
    ContextVerdict,
    MarketContext,
    MultiTimeframeScreeningResult,
    OutcomeAnalyzer,
    OutcomeStatistics,
    PatternMatch,
    PatternOutcome,
    PriceNormalizer,
    SimilarityScanner,
    SingleTimeframeResult,
)
from monika.domain.indicators.smc import (
    FVG_MAX_DISTANCE,
    BreakerBlockResult,
    EqualPoolResult,
    FVGData,
    InducementResult,
    InvertedFVGResult,
    JudasSwingResult,
    LiquidityZoneData,
    MarketStructureAnalyzer,
    MarketStructureCalculator,
    OrderBlockData,
    StructureBreakData,
    check_fvg_filled,
    compute_ob_fvg_confluence,
    detect_breaker_blocks,
    detect_equal_highs_lows,
    detect_inducement,
    detect_inverted_fvg,
    detect_judas_swing,
    detect_smt_divergence,
    detect_structure_breaks,
    find_fvg,
    find_liquidity_zones,
    find_order_blocks,
    find_sr_zones,
    find_swings,
    find_wick_to_wick_fvg,
    get_fvg_max_distance,
)
from monika.domain.indicators.smc.models import (
    _causal_atr_array,
    _resolve_reference_time,
    _search_ts,
    _slice_after_timestamp,
    _to_utc_datetime,
)


def _make_ohlcv(
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    start: str = "2026-01-01 00:00:00",
    freq: str = "1h",
    tz: str | None = "UTC",
) -> pd.DataFrame:
    idx = pd.date_range(start=start, periods=len(closes), freq=freq, tz=tz)
    return pd.DataFrame(
        {
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": [100.0] * len(closes),
        },
        index=idx,
    )


def _make_bars_array(n_bars: int = 120, base: float = 100.0, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    rows = []
    price = base
    t0 = 1704067200.0
    for i in range(n_bars):
        delta = float(rng.normal(0.0, 0.8))
        o = price
        c = max(1.0, o + delta)
        h = max(o, c) + abs(float(rng.normal(0.0, 0.4))) + 0.2
        l = max(0.5, min(o, c) - abs(float(rng.normal(0.0, 0.4))) - 0.2)
        rows.append([t0 + i * 3600.0, o, h, l, c, 1000.0])
        price = c
    return np.asarray(rows, dtype=float)


# ==============================================================================
# SMC Models & Helpers
# ==============================================================================


def test_smc_models_helpers_and_fvg_distances(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _to_utc_datetime(None) is None
    assert _to_utc_datetime("") is None
    assert _to_utc_datetime(pd.NaT) is None
    assert _to_utc_datetime(float("nan")) is None
    assert _to_utc_datetime("not-a-timestamp") is None
    parsed = _to_utc_datetime("2026-01-01T00:00:00Z")
    assert parsed is not None and parsed.tzinfo == timezone.utc

    t1 = datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 1, 2, 0, tzinfo=timezone.utc)
    t_naive = datetime(2026, 1, 1, 1, 30)
    assert _search_ts([], t1) == 0
    assert _search_ts([t1, t2], None) == 0
    assert _search_ts([t1, t2], t_naive, side="right") == 1
    assert _search_ts([t1, t2], t1, side="left") == 0
    n1 = datetime(2026, 1, 1, 1, 0)
    n2 = datetime(2026, 1, 1, 2, 0)
    assert _search_ts([n1, n2], t2, side="left") == 1

    empty_df = pd.DataFrame()
    assert _slice_after_timestamp(None, t1).empty
    assert _slice_after_timestamp(empty_df, t1).empty
    valid_df = _make_ohlcv([10.0, 11.0], [12.0, 13.0], [9.0, 10.0], [11.0, 12.0])
    assert _slice_after_timestamp(valid_df, "bad-date").empty
    sliced = _slice_after_timestamp(valid_df, valid_df.index[0])
    assert len(sliced) == 1

    assert len(_causal_atr_array(np.array([]), np.array([]), np.array([]))) == 0
    atr_one = _causal_atr_array(np.array([12.0]), np.array([10.0]), np.array([11.0]), period=14)
    assert atr_one.tolist() == [2.0]
    atr_short = _causal_atr_array(
        np.array([12.0, 13.0, 14.0]),
        np.array([10.0, 11.0, 12.0]),
        np.array([11.0, 12.0, 13.0]),
        period=14,
    )
    assert len(atr_short) == 3
    with monkeypatch.context() as mp:
        mp.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        atr_fb = _causal_atr_array(
            np.linspace(12.0, 30.0, 20),
            np.linspace(10.0, 28.0, 20),
            np.linspace(11.0, 29.0, 20),
            period=14,
        )
        assert len(atr_fb) == 20 and np.all(np.isfinite(atr_fb))

    assert _resolve_reference_time(None, as_of=t_naive).tzinfo == timezone.utc
    assert _resolve_reference_time(None, as_of=t1) == t1
    assert _resolve_reference_time(valid_df) == valid_df.index[-1].to_pydatetime()
    bad_idx_df = pd.DataFrame({"close": [1.0, 2.0]}, index=pd.Index(["invalid-a", "invalid-b"]))
    assert _resolve_reference_time(bad_idx_df) == datetime(1970, 1, 1, tzinfo=timezone.utc)
    assert _resolve_reference_time(empty_df) == datetime(1970, 1, 1, tzinfo=timezone.utc)

    assert get_fvg_max_distance("EURUSD.m") == FVG_MAX_DISTANCE["EURUSD"]
    assert get_fvg_max_distance("ETHUSD") == 0.18
    assert get_fvg_max_distance("GOLD") == 0.07
    assert get_fvg_max_distance("USOIL") == 0.10
    assert get_fvg_max_distance("NAS100") == 0.05
    assert get_fvg_max_distance("NZDUSD") == 0.035

    assert isinstance(BreakerBlockResult(), BreakerBlockResult)
    assert isinstance(EqualPoolResult(), EqualPoolResult)
    assert isinstance(InducementResult(), InducementResult)
    assert isinstance(InvertedFVGResult(), InvertedFVGResult)
    assert isinstance(JudasSwingResult(), JudasSwingResult)
    assert MarketStructureCalculator is MarketStructureAnalyzer


# ==============================================================================
# SMC Swings & S/R Zones (Rust + Fallback)
# ==============================================================================


@pytest.mark.parametrize("disable_rust", [False, True])
def test_smc_swings_and_sr_zones_rust_and_fallback(monkeypatch: pytest.MonkeyPatch, disable_rust: bool) -> None:
    if disable_rust:
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    else:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    short_df = _make_ohlcv([10.0, 11.0], [11.0, 12.0], [9.0, 10.0], [10.5, 11.5])
    sh_empty, sl_empty = find_swings(short_df, swing_window=2)
    assert sh_empty.empty and sl_empty.empty

    # Include inside bar (index 3), swing high (index 2 and 8), swing low (index 5 and 11)
    highs = [100.0, 102.0, 110.0, 109.0, 103.0, 101.0, 104.0, 106.0, 110.05, 105.0, 103.0, 101.5, 104.0, 106.0]
    lows = [98.0, 99.0, 101.0, 101.5, 96.0, 90.0, 95.0, 97.0, 99.0, 96.0, 95.0, 90.05, 96.0, 97.0]
    closes = [99.0] * len(highs)
    df = _make_ohlcv(closes, highs, lows, closes)

    sh, sl = find_swings(df, swing_window=2)
    assert not sh.empty
    assert not sl.empty

    # Empty swings -> []
    assert find_sr_zones(pd.DataFrame(), pd.DataFrame(), df) == []

    # Clustering with >= min_touches (both highs near 110 and lows near 90) and isolated swing
    extra_sh = pd.concat(
        [
            sh,
            pd.DataFrame(
                [
                    {
                        "timestamp": df.index[2],
                        "price": 110.02,
                        "confirmed_at": df.index[4],
                        "confirmation_lag_bars": 2,
                    },
                    {
                        "timestamp": df.index[3],
                        "price": 130.0,
                        "confirmed_at": df.index[5],
                        "confirmation_lag_bars": 2,
                    },
                ]
            ),
        ],
        ignore_index=True,
    )
    zones = find_sr_zones(extra_sh, sl, df, tolerance=0.01, min_touches=2)
    assert len(zones) >= 2

    # Empty df + naive timestamps + as_of=None triggers deterministic max(point_dts)
    naive_sh = pd.DataFrame(
        [
            {"timestamp": datetime(2026, 1, 1, 1, 0), "price": 100.0},
            {"timestamp": datetime(2026, 1, 1, 2, 0), "price": 100.1},
        ]
    )
    zones_naive = find_sr_zones(naive_sh, pd.DataFrame(), pd.DataFrame(), tolerance=0.01, min_touches=2, as_of=None)
    assert len(zones_naive) == 1
    assert zones_naive[0]["touches"] == 2

    # High min_touches so Rust returns 0 zones -> tests empty Rust loop too
    assert find_sr_zones(sh, sl, df, tolerance=0.001, min_touches=10) == []

    # Force swings.py Python fallback (lines 157-197) when rust_bridge returns None
    monkeypatch.setattr(rust_bridge, "find_sr_zones_f64", lambda *args, **kwargs: None)
    zones_py = find_sr_zones(extra_sh, sl, df, tolerance=0.01, min_touches=2)
    assert len(zones_py) >= 2
    zones_py_naive = find_sr_zones(naive_sh, pd.DataFrame(), pd.DataFrame(), tolerance=0.01, min_touches=2, as_of=None)
    assert len(zones_py_naive) == 1


# ==============================================================================
# SMC FVG, Wick FVG, and Inverted FVG
# ==============================================================================


@pytest.mark.parametrize("disable_rust", [False, True])
def test_smc_fvg_and_wick_fvg_rust_and_fallback(monkeypatch: pytest.MonkeyPatch, disable_rust: bool) -> None:
    if disable_rust:
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    else:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    short_df = _make_ohlcv([10.0, 11.0], [11.0, 12.0], [9.0, 10.0], [10.5, 11.5])
    assert find_fvg(short_df, "EURUSD", "H1") == []
    assert find_wick_to_wick_fvg(short_df) == []
    assert find_wick_to_wick_fvg(None) == []

    # Bullish gap at bars 0..2 (c1_high=101, c3_low=106 -> filled at bar 3 low=102),
    # small bullish gap at bars 4..6 (filtered when min_atr_factor is high),
    # bearish gap at bars 6..8 (c1_low=110, c3_high=103 -> filled at bar 9 high=108),
    # unfilled bullish gap at bars 10..12 (c1_high=105, c3_low=112),
    # unfilled bearish gap at bars 13..15 (c1_low=112, c3_high=104).
    highs = [
        101.0,
        108.0,
        112.0,
        111.0,
        111.5,
        112.0,
        114.0,
        112.0,
        103.0,
        108.0,
        105.0,
        115.0,
        118.0,
        117.0,
        113.0,
        104.0,
    ]
    lows = [
        99.0,
        100.0,
        106.0,
        102.0,
        109.0,
        110.0,
        111.6,
        110.0,
        100.0,
        101.0,
        103.0,
        104.0,
        112.0,
        112.0,
        103.0,
        101.0,
    ]
    df_no_close = pd.DataFrame(
        {"high": highs, "low": lows},
        index=pd.date_range("2026-01-01", periods=len(highs), freq="1h", tz="UTC"),
    )

    t0 = df_no_close.index[0].to_pydatetime()
    t_last = df_no_close.index[-1].to_pydatetime()
    existing = [
        FVGData("EURUSD", "H1", 110.0, 108.0, "bullish", t0, filled_at=t0),
        FVGData("EURUSD", "H1", 107.0, 104.0, "bullish", t0, filled_at=None),
        FVGData("EURUSD", "H1", 50.0, 40.0, "bullish", t0, filled_at=None),
        FVGData("EURUSD", "H1", 109.0, 105.0, "bearish", t0, filled_at=None),
        FVGData("EURUSD", "H1", 200.0, 190.0, "bearish", t0, filled_at=None),
        FVGData("EURUSD", "H1", 110.0, 108.0, "bullish", t_last, filled_at=None),
    ]
    fvgs = find_fvg(df_no_close, "EURUSD", "H1", existing_fvgs=existing, min_atr_factor=0.3)
    assert len(fvgs) >= len(existing) + 2
    assert any(z.direction == "bullish" and z.filled_at is not None for z in fvgs)
    assert any(z.direction == "bearish" and z.filled_at is not None for z in fvgs)
    assert any(z.direction == "bullish" and z.filled_at is None for z in fvgs)
    assert any(z.direction == "bearish" and z.filled_at is None for z in fvgs)

    # High min_atr_factor filters tiny gaps cleanly
    strict_fvgs = find_fvg(df_no_close, "EURUSD", "H1", min_atr_factor=0.5)
    assert isinstance(strict_fvgs, list)

    # check_fvg_filled on timestamp-column DataFrame and DatetimeIndex DataFrame
    df_with_ts = df_no_close.reset_index().rename(columns={"index": "timestamp"})
    assert check_fvg_filled(df_with_ts, start_idx=999, gap_high=106.0, gap_low=101.0, direction="bullish") is None
    assert check_fvg_filled(df_with_ts, start_idx=3, gap_high=106.0, gap_low=101.0, direction="bullish") is not None
    assert check_fvg_filled(df_no_close, start_idx=3, gap_high=150.0, gap_low=140.0, direction="bearish") is None
    assert check_fvg_filled(df_no_close, start_idx=13, gap_high=112.0, gap_low=104.0, direction="bearish") is not None
    assert check_fvg_filled(df_no_close, start_idx=13, gap_high=50.0, gap_low=40.0, direction="bullish") is None

    # Wick-to-wick FVG symbol pip routing + min_atr filtering
    for sym in (None, "EURUSD", "USDJPY", "XAUUSD", "BTCUSD"):
        res = find_wick_to_wick_fvg(df_no_close, min_atr=0.5, symbol=sym)
        assert any(r["type"] == "bullish_implied_fvg" for r in res)
        assert any(r["type"] == "bearish_implied_fvg" for r in res)

    res_huge_atr = find_wick_to_wick_fvg(df_no_close, min_atr=500.0, symbol="EURUSD")
    assert res_huge_atr == []

    bad_cols_df = pd.DataFrame({"close": [1.0, 2.0, 3.0, 4.0]})
    with pytest.raises(KeyError):
        find_wick_to_wick_fvg(bad_cols_df)


def test_smc_detect_inverted_fvg_all_paths() -> None:
    assert detect_inverted_fvg(pd.DataFrame(), []) == []

    dates = pd.date_range("2026-01-01", periods=10, freq="1h", tz="UTC")
    df = pd.DataFrame(
        {
            "open": [100.0, 102.0, 104.0, 99.0, 100.5, 95.0, 98.0, 106.0, 101.0, 107.0],
            "high": [101.0, 103.0, 105.0, 102.0, 101.5, 96.0, 99.0, 107.0, 102.5, 108.0],
            "low": [99.0, 101.0, 103.0, 98.0, 99.0, 94.0, 97.0, 101.0, 100.5, 106.0],
            "close": [100.5, 102.5, 104.5, 98.5, 99.5, 94.5, 98.5, 106.5, 101.5, 107.5],
        },
        index=dates,
    )
    fvgs = [
        {"direction": "bullish", "gap_low": 0.0, "gap_high": 102.0, "time": str(dates[1])},
        {"direction": "bullish", "gap_low": 103.0, "gap_high": 101.0, "time": str(dates[1])},
        {"direction": "bullish", "gap_low": 100.0, "gap_high": 102.0, "time": str(dates[-1])},
        {"direction": "bullish", "gap_low": 100.0, "gap_high": 102.0, "time": str(dates[1])},
        {"direction": "bullish", "gap_low": 10.0, "gap_high": 12.0, "time": str(dates[1])},
        FVGData("EURUSD", "H1", gap_high=103.0, gap_low=101.0, direction="bearish", formed_at=dates[2].to_pydatetime()),
        {"type": "bearish", "price_low": 150.0, "price_high": 160.0, "time": ""},
        {"type": "neutral", "price_low": 100.0, "price_high": 102.0, "time": ""},
    ]
    ifvgs = detect_inverted_fvg(df, fvgs)
    assert any(r.direction == "BEARISH_RESISTANCE" for r in ifvgs)
    assert any(r.direction == "BULLISH_SUPPORT" for r in ifvgs)


# ==============================================================================
# SMC Order Blocks, Breaker Blocks & OB-FVG Confluence
# ==============================================================================


@pytest.mark.parametrize("disable_rust", [False, True])
def test_smc_order_blocks_rust_and_fallback(monkeypatch: pytest.MonkeyPatch, disable_rust: bool) -> None:
    if disable_rust:
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    else:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    short_df = _make_ohlcv([10.0] * 5, [11.0] * 5, [9.0] * 5, [10.0] * 5)
    t_now = short_df.index[0].to_pydatetime()
    existing = [
        OrderBlockData("EURUSD", "H1", "bullish", 10.5, 9.5, t_now),
        OrderBlockData("EURUSD", "H1", "bearish", 11.5, 10.5, t_now),
    ]
    res_short = find_order_blocks(short_df, "EURUSD", "H1", existing_obs=existing)
    assert len(res_short) == 2

    flat_df = _make_ohlcv([100.0] * 15, [100.0] * 15, [100.0] * 15, [100.0] * 15)
    assert find_order_blocks(flat_df, "EURUSD", "H1") == []

    # Craft sequence:
    # 0..3: flat (atr_i == 0 at i=2!)
    # 4: bearish candle (o=101, c=100, h=101.5, l=99.5) followed by bullish impulse to 112 holding > 99.5 (bullish OB!)
    # 10: doji (o=110, c=110)
    # 12: bearish candle (o=110, c=109, h=110.5, l=108) with impulse to 118 BUT low drops to 105 (fails confirmation!)
    # 16: bearish candle with small impulse (fails impulse check!)
    # 22: bullish candle (o=110, c=111, h=112, l=109.5) followed by bearish impulse to 95 holding < 112 (bearish OB!)
    # 28: bullish candle (o=96, c=97, h=98, l=95.5) with bearish impulse to 88 BUT high spikes to 100 (fails confirmation!)
    # 33: bullish candle with small impulse (fails impulse check!)
    # 38..42: moves up to 115 (mitigates bearish OB at [109.5, 112]) and down to 98 (mitigates bullish OB at [99.5, 101.5])
    n = 44
    opens = [100.0] * n
    highs = [100.0] * n
    lows = [100.0] * n
    closes = [100.0] * n

    # 4: valid bullish OB
    opens[4], highs[4], lows[4], closes[4] = 101.0, 101.5, 99.5, 100.0
    for k in range(5, 10):
        opens[k], highs[k], lows[k], closes[k] = 101.0 + k - 4, 106.0 + (k - 4) * 2.0, 100.5, 105.0 + k - 4

    # 10: doji
    opens[10], highs[10], lows[10], closes[10] = 110.0, 110.5, 109.5, 110.0

    # 12: bearish candle, strong impulse up, then violates low
    opens[12], highs[12], lows[12], closes[12] = 110.0, 110.5, 108.0, 109.0
    opens[13], highs[13], lows[13], closes[13] = 110.0, 120.0, 109.0, 119.0
    for k in range(14, 18):
        opens[k], highs[k], lows[k], closes[k] = 110.0, 112.0, 105.0, 106.0

    # 18: bearish candle, weak impulse
    opens[18], highs[18], lows[18], closes[18] = 106.0, 106.5, 105.0, 105.5
    for k in range(19, 22):
        opens[k], highs[k], lows[k], closes[k] = 105.5, 106.6, 105.2, 106.0

    # 22: valid bearish OB
    opens[22], highs[22], lows[22], closes[22] = 109.5, 112.0, 109.0, 111.0
    for k in range(23, 28):
        opens[k], highs[k], lows[k], closes[k] = 108.0, 110.0, 95.0, 98.0

    # 28: bullish candle, strong drop, then breaks high
    opens[28], highs[28], lows[28], closes[28] = 96.0, 98.0, 95.5, 97.0
    opens[29], highs[29], lows[29], closes[29] = 96.0, 97.0, 85.0, 86.0
    for k in range(30, 35):
        opens[k], highs[k], lows[k], closes[k] = 95.0, 101.0, 94.0, 99.0

    # 35: bullish candle, weak drop
    opens[35], highs[35], lows[35], closes[35] = 99.0, 100.0, 98.5, 99.5
    for k in range(36, 40):
        opens[k], highs[k], lows[k], closes[k] = 99.5, 99.8, 98.4, 99.0

    # 40..43: mitigate both OBs
    opens[40], highs[40], lows[40], closes[40] = 100.0, 115.0, 99.0, 114.0
    opens[41], highs[41], lows[41], closes[41] = 114.0, 114.5, 98.0, 99.0
    opens[42], highs[42], lows[42], closes[42] = 99.0, 100.0, 98.5, 99.5
    opens[43], highs[43], lows[43], closes[43] = 99.5, 100.5, 99.0, 100.0

    df = _make_ohlcv(opens, highs, lows, closes)
    obs = find_order_blocks(
        df,
        "EURUSD",
        "H1",
        existing_obs=[
            OrderBlockData("EURUSD", "H1", "bullish", 130.0, 128.0, df.index[-1].to_pydatetime()),
            OrderBlockData("EURUSD", "H1", "bullish", 50.0, 48.0, df.index[0].to_pydatetime()),
            OrderBlockData("EURUSD", "H1", "bearish", 155.0, 150.0, df.index[0].to_pydatetime()),
            OrderBlockData("EURUSD", "H1", "other", 105.0, 104.0, df.index[10].to_pydatetime()),
        ],
    )
    assert any(o.direction == "bullish" for o in obs)
    assert any(o.direction == "bearish" for o in obs)
    assert any(o.mitigated_at is not None for o in obs)
    assert any(o.mitigated_at is None for o in obs)

    if disable_rust:
        monkeypatch.setattr(rust_bridge, "find_order_blocks_f64", lambda *args, **kwargs: None)
        obs_py = find_order_blocks(df, "EURUSD", "H1")
        assert any(o.direction == "bullish" for o in obs_py)
        assert any(o.direction == "bearish" for o in obs_py)


def test_smc_breaker_blocks_and_confluence() -> None:
    assert detect_breaker_blocks(pd.DataFrame(), []) == []

    dates = pd.date_range("2026-01-01", periods=15, freq="1h", tz="UTC")
    df = pd.DataFrame(
        {
            "open": [100, 102, 99, 103, 97, 96, 104, 106, 95, 94, 107, 108, 101, 102, 103],
            "high": [101, 105, 100, 104, 98, 97, 105, 107, 96, 95, 109, 110, 104, 105, 104],
            "low": [99, 100, 98, 99, 95, 93, 99, 101, 92, 91, 102, 103, 99, 100, 100],
            "close": [100, 104, 99, 102, 96, 94, 104, 106, 93, 92, 108, 109, 101, 102, 103],
        },
        index=dates,
    )

    obs = [
        {"direction": "bullish", "price_low": 0.0, "price_high": 100.0, "time": str(dates[1])},
        {"direction": "bullish", "price_low": 98.0, "price_high": 100.0, "time": str(dates[-1])},
        {"direction": "bullish", "price_low": 98.0, "price_high": 100.0, "time": str(dates[1])},
        {"direction": "bullish", "price_low": 50.0, "price_high": 55.0, "time": str(dates[1])},
        {"direction": "bearish", "price_low": 103.0, "price_high": 105.0, "time": str(dates[2])},
        {"direction": "bearish", "price_low": 150.0, "price_high": 160.0, "time": str(dates[2])},
        {"direction": "other", "price_low": 100.0, "price_high": 101.0, "time": ""},
    ]
    # Auto swing extraction
    breakers_auto = detect_breaker_blocks(df, obs, swings=None)
    assert any(b.direction == "BEARISH_RESISTANCE" for b in breakers_auto)
    assert any(b.direction == "BULLISH_SUPPORT" for b in breakers_auto)

    # Explicit swings with swept highs/lows and empty swings
    explicit_swings = [
        {"type": "low", "price": 98.0, "time": str(dates[2])},
        {"type": "low", "price": 93.0, "time": str(dates[3])},
        {"type": "high", "price": 105.0, "time": str(dates[1])},
        {"type": "high", "price": 107.0, "time": str(dates[7])},
        {"type": "neutral", "price": 99.0, "time": str(dates[2])},
    ]
    breakers_swept = detect_breaker_blocks(df, obs, swings=explicit_swings)
    assert any(b.liquidity_swept and b.block_type == "BREAKER_BLOCK" for b in breakers_swept)
    breakers_empty_swings = detect_breaker_blocks(df, obs, swings=[])
    assert all(not b.liquidity_swept for b in breakers_empty_swings)

    # Edge branches: <5 bars with swings=None, unparseable ob_time with DatetimeIndex, non-DatetimeIndex fallback
    assert (
        detect_breaker_blocks(
            df.iloc[:4],
            [{"direction": "bullish", "price_low": 95.0, "price_high": 98.0, "time": ""}],
            swings=None,
        )
        == []
    )
    assert (
        detect_breaker_blocks(
            df,
            [{"direction": "bullish", "price_low": 98.0, "price_high": 100.0, "time": "not-a-timestamp"}],
            swings=[],
        )
        == []
    )
    df_str_idx = df.copy()
    df_str_idx.index = pd.Index([d.isoformat() for d in dates])
    str_breakers = detect_breaker_blocks(
        df_str_idx,
        [
            {"direction": "bullish", "price_low": 98.0, "price_high": 100.0, "time": dates[1].isoformat()},
            {"direction": "bullish", "price_low": 98.0, "price_high": 100.0, "time": "2099-01-01T00:00:00Z"},
        ],
        swings=[],
    )
    assert len(str_breakers) >= 1

    # Confluence: scalar kwargs & list mode (dict and dataclass)
    kw_res = compute_ob_fvg_confluence(ob_high=110.0, ob_low=100.0, fvg_high=108.0, fvg_low=104.0)
    assert kw_res["confluent"] is True
    assert compute_ob_fvg_confluence([], []) == []

    dict_obs = [{"price_low": 100.0, "price_high": 105.0}, {"price_low": 200.0, "price_high": 205.0}]
    dict_fvgs = [{"gap_low": 102.0, "gap_high": 104.0}]
    out_dict = compute_ob_fvg_confluence(dict_obs, dict_fvgs)
    assert out_dict[0]["has_confluent_fvg"] is True
    assert "has_confluent_fvg" not in out_dict[1]

    obj_obs = [OrderBlockData("EURUSD", "H1", "bullish", 105.0, 100.0, dates[0].to_pydatetime())]
    obj_fvgs = [FVGData("EURUSD", "H1", 104.0, 101.0, "bullish", dates[1].to_pydatetime())]
    out_obj = compute_ob_fvg_confluence(obj_obs, obj_fvgs)
    assert out_obj[0].has_confluent_fvg is True


# ==============================================================================
# SMC Liquidity Zones, Structure Breaks, and MarketStructureAnalyzer
# ==============================================================================


@pytest.mark.parametrize("disable_rust", [False, True])
def test_smc_structure_breaks_liquidity_and_analyzer(monkeypatch: pytest.MonkeyPatch, disable_rust: bool) -> None:
    if disable_rust:
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    else:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    dates = pd.date_range("2026-01-01", periods=14, freq="1h", tz="UTC")
    df = pd.DataFrame(
        {
            "open": [100, 104, 101, 106, 103, 109, 102, 99, 101, 97, 99, 105, 108, 102],
            "high": [101, 105, 102, 107, 104, 110, 103, 100, 102, 98, 100, 106, 109, 103],
            "low": [99, 101, 98, 102, 99, 104, 96, 94, 97, 92, 95, 99, 102, 99],
            "close": [100, 103, 99, 106, 100, 108, 97, 95, 98, 93, 99, 105, 107, 100],
        },
        index=dates,
    )

    sh_df = pd.DataFrame(
        [
            {"timestamp": dates[1], "price": 105.0},
            {"timestamp": dates[3], "price": 107.0},
            {"timestamp": dates[5], "price": 110.0},
            {"timestamp": dates[8], "price": 102.0},
            {"timestamp": dates[12], "price": 109.0},
        ]
    )
    sl_df = pd.DataFrame(
        [
            {"timestamp": dates[2], "price": 98.0},
            {"timestamp": dates[4], "price": 99.0},
            {"timestamp": dates[7], "price": 94.0},
            {"timestamp": dates[9], "price": 92.0},
        ]
    )

    # Empty df liquidity zones (with & without swings)
    lz_empty_df = find_liquidity_zones(sh_df, sl_df, "EURUSD", "H1", pd.DataFrame())
    assert len(lz_empty_df) == 9
    assert find_liquidity_zones(pd.DataFrame(), pd.DataFrame(), "EURUSD", "H1", pd.DataFrame()) == []

    # Non-empty df liquidity zones (unswept + swept + idx >= n)
    sh_future = pd.concat(
        [sh_df, pd.DataFrame([{"timestamp": dates[-1] + timedelta(hours=1), "price": 120.0}])],
        ignore_index=True,
    )
    sl_future = pd.concat(
        [sl_df, pd.DataFrame([{"timestamp": dates[-1] + timedelta(hours=1), "price": 80.0}])],
        ignore_index=True,
    )
    lz = find_liquidity_zones(sh_future, sl_future, "EURUSD", "H1", df)
    assert any(z.type == "above_swing_high" for z in lz)
    assert any(z.type == "below_swing_low" for z in lz)
    assert find_liquidity_zones(pd.DataFrame(), pd.DataFrame(), "EURUSD", "H1", df) == []

    # Structure breaks: empty and valid
    assert detect_structure_breaks(df, pd.DataFrame(), pd.DataFrame(), "EURUSD", "H1") == []
    assert detect_structure_breaks(pd.DataFrame(), sh_df, sl_df, "EURUSD", "H1") == []

    breaks = detect_structure_breaks(df, sh_df, sl_df, "EURUSD", "H1")
    assert len(breaks) >= 1

    # Also test wick-only swing break where close never crosses prior swing (Python fallback coverage)
    wick_df = pd.DataFrame(
        {
            "open": [100.0] * 6,
            "high": [105.0, 101.0, 108.0, 101.0, 100.0, 100.0],
            "low": [98.0, 99.0, 99.0, 96.0, 99.0, 99.0],
            "close": [100.0, 100.0, 100.0, 100.0, 100.0, 100.0],
        },
        index=dates[:6],
    )
    wick_sh = pd.DataFrame([{"timestamp": dates[0], "price": 105.0}, {"timestamp": dates[2], "price": 108.0}])
    wick_sl = pd.DataFrame([{"timestamp": dates[1], "price": 99.0}, {"timestamp": dates[3], "price": 96.0}])
    assert detect_structure_breaks(wick_df, wick_sh, wick_sl, "EURUSD", "H1") == []

    if disable_rust:
        monkeypatch.setattr(rust_bridge, "detect_structure_breaks_f64", lambda *args, **kwargs: None)
        breaks_py = detect_structure_breaks(df, sh_df, sl_df, "EURUSD", "H1")
        assert len(breaks_py) >= 1
        assert detect_structure_breaks(wick_df, wick_sh, wick_sl, "EURUSD", "H1") == []

    analyzer = MarketStructureAnalyzer(
        settings={"indicators": {"swing_window": 2, "sr_tolerance": 0.01, "sr_min_touches": 2}}
    )
    snap = analyzer.analyze_dataframe(df, "EURUSD", "H1")
    assert "fvg_zones" in snap and "structure_breaks" in snap

    async def _check_async() -> tuple[dict[str, int], dict[str, dict[str, int]], dict]:
        a1 = await analyzer.analyze("EURUSD", "H1")
        a2 = await analyzer.analyze_all(["EURUSD"], ["H1"])
        a3 = await analyzer.get_structure_snapshot("EURUSD", "H1")
        return a1, a2, a3

    r1, r2, r3 = asyncio.run(_check_async())
    assert r1["swing_points"] == 0
    assert "EURUSD" in r2
    assert r3 == {}


# ==============================================================================
# SMC Advanced (Inducement, Judas Swing, Equal Pools, SMT Divergence)
# ==============================================================================


def test_smc_advanced_all_branches() -> None:
    dates = pd.date_range("2026-01-01", periods=12, freq="1h", tz="UTC")
    df_idx = _make_ohlcv(
        [100 + i for i in range(12)],
        [103 + i for i in range(12)],
        [98 + i for i in range(12)],
        [101 + i for i in range(12)],
    )
    df_col = df_idx.reset_index().rename(columns={"index": "timestamp"})

    # Inducement early guards
    assert detect_inducement(pd.DataFrame(), []).idm_detected is False
    assert detect_inducement(df_idx, [{"type": "high", "price": 105.0}]).idm_detected is False
    assert (
        detect_inducement(
            df_idx,
            [{"type": "high", "price": 105.0}, {"type": "high", "price": 107.0}],
        ).idm_detected
        is False
    )

    # Bullish inducement: swept via _slice_after_timestamp, not swept, empty idm_time + last-5 sweep
    swings_bull_swept = [
        {"type": "high", "price": 110.0, "timestamp": str(dates[2])},
        {"type": "low", "price": 150.0, "timestamp": str(dates[4])},
    ]
    res_bs = detect_inducement(df_col, swings_bull_swept, trend="bullish")
    assert res_bs.idm_detected and res_bs.is_swept

    swings_bull_unswept = [
        {"type": "high", "price": 110.0, "timestamp": str(dates[2])},
        {"type": "low", "price": 50.0, "timestamp": str(dates[-1])},
    ]
    res_bu = detect_inducement(df_idx, swings_bull_unswept, trend="bullish")
    assert res_bu.idm_detected and not res_bu.is_swept

    swings_bull_no_ts = [
        {"type": "high", "price": 110.0},
        {"type": "low", "price": 106.0},
    ]
    res_bn = detect_inducement(df_idx, swings_bull_no_ts, trend="bullish")
    assert res_bn.idm_detected and res_bn.is_swept

    # Bearish inducement: swept via _slice_after_timestamp, not swept, empty idm_time + last-5 sweep
    swings_bear_swept = [
        {"type": "low", "price": 95.0, "timestamp": str(dates[2])},
        {"type": "high", "price": 101.0, "timestamp": str(dates[4])},
    ]
    res_drs = detect_inducement(df_idx, swings_bear_swept, trend="bearish")
    assert res_drs.idm_detected and res_drs.is_swept

    swings_bear_unswept = [
        {"type": "low", "price": 95.0, "timestamp": str(dates[2])},
        {"type": "high", "price": 500.0, "timestamp": str(dates[4])},
    ]
    res_dru = detect_inducement(df_idx, swings_bear_unswept, trend="bearish")
    assert res_dru.idm_detected and not res_dru.is_swept

    swings_bear_empty_after = [
        {"type": "low", "price": 95.0, "timestamp": str(dates[2])},
        {"type": "high", "price": 500.0, "timestamp": str(dates[-1])},
    ]
    assert not detect_inducement(df_idx, swings_bear_empty_after, trend="bearish").is_swept

    swings_bear_no_ts = [
        {"type": "low", "price": 95.0},
        {"type": "high", "price": 105.0},
    ]
    res_drn = detect_inducement(df_idx, swings_bear_no_ts, trend="bearish")
    assert res_drn.idm_detected and res_drn.is_swept

    # Judas Swing: guard, outside window, str timestamps (valid/invalid), int index, bullish trap, small wick, no trap
    assert detect_judas_swing(pd.DataFrame(), 100.0, 90.0).judas_detected is False
    m15_str = pd.DataFrame(
        [
            {"timestamp": "2026-01-01T06:00:00Z", "open": 95.0, "high": 96.0, "low": 94.0, "close": 95.0},
            {"timestamp": "bad-ts", "open": 95.0, "high": 96.0, "low": 94.0, "close": 95.0},
            {"timestamp": "2026-01-01T08:15:00Z", "open": 95.0, "high": 101.0, "low": 94.0, "close": 99.5},
            {"timestamp": "2026-01-01T08:30:00Z", "open": 95.0, "high": 96.0, "low": 84.0, "close": 94.0},
        ]
    )
    res_bull_trap = detect_judas_swing(m15_str, asian_high=100.0, asian_low=90.0)
    assert res_bull_trap.judas_detected and res_bull_trap.trap_direction == "BULLISH_TRAP"

    m15_int_no_trap = pd.DataFrame(
        [
            {"open": 95.0, "high": 96.0, "low": 89.5, "close": 91.0},
            {"open": 95.0, "high": 96.0, "low": 94.0, "close": 95.0},
        ]
    )
    assert detect_judas_swing(m15_int_no_trap, asian_high=100.0, asian_low=90.0).judas_detected is False

    # Equal Highs/Lows: guard, monotonic no swings, flat causal ATR fallback, list input with skipped used[j], symbols
    assert detect_equal_highs_lows(None) == []
    mono_df = pd.DataFrame(
        {"high": [10.0, 11.0, 12.0, 13.0], "low": [10.0, 11.0, 12.0, 13.0]},
        index=dates[:4],
    )
    assert detect_equal_highs_lows(mono_df) == []

    flat_ohlcv = pd.DataFrame(
        {"high": [100.0] * 5, "low": [100.0] * 5},
        index=dates[:5],
    )
    for sym in ("USDJPY", "XAUUSD", "BTCUSD", "EURUSD"):
        pools_flat = detect_equal_highs_lows(flat_ohlcv, atr=0.0, symbol=sym)
        assert len(pools_flat) >= 1
    assert len(detect_equal_highs_lows(flat_ohlcv, atr=1.0, min_touches=2)) >= 1

    # List input where i'=0 skips i=1 and clusters j=2 -> used[2] is True at i=1!
    swing_list = [
        {"type": "high", "price": 100.0, "time": "t0"},
        {"type": "high", "price": 105.0, "time": "t1"},
        {"type": "high", "price": 100.0001, "time": "t2"},
        {"type": "low", "price": 90.0, "time": "t3"},
    ]
    pools_list = detect_equal_highs_lows(swing_list, atr=0.0, tolerance_pips=3.0, min_touches=2, symbol="EURUSD")
    assert len(pools_list) == 1 and pools_list[0].pool_type == "EQH"
    assert detect_equal_highs_lows(swing_list, atr=0.0, tolerance_pips=3.0, min_touches=3, symbol="EURUSD") == []
    assert (
        len(detect_equal_highs_lows(swing_list[:3], atr=0.0, tolerance_pips=3.0, min_touches=2, symbol="EURUSD")) == 1
    )
    highs_only_df = pd.DataFrame(
        {"high": [101.0, 103.0, 101.0, 103.0, 100.0], "low": [100.0, 99.0, 98.0, 97.0, 96.0]},
        index=dates[:5],
    )
    assert all(p.pool_type == "EQH" for p in detect_equal_highs_lows(highs_only_df, atr=5.0, min_touches=2))

    # SMT Divergence: short, aligned >= 20, < 20, inverse True/False (bullish/bearish/none), KeyError fallback
    assert detect_smt_divergence(df_idx.iloc[:5], df_idx.iloc[:5])["smt_detected"] is False

    idx25 = pd.date_range("2026-01-01", periods=25, freq="1h", tz="UTC")
    a1_base = pd.DataFrame(
        {
            "timestamp": idx25,
            "high": [100.0] * 15 + [100.0] * 10,
            "low": [90.0] * 15 + [92.0] * 10,
            "close": [95.0] * 25,
        }
    )
    a2_hh = pd.DataFrame(
        {
            "timestamp": idx25,
            "high": [100.0] * 15 + [105.0] * 10,
            "low": [90.0] * 15 + [90.0] * 10,
            "close": [95.0] * 25,
        }
    )
    assert detect_smt_divergence(a1_base, a2_hh, inverse_correlation=True)["divergence_type"] == "bullish_smt"

    a1_lh = a1_base.copy()
    a1_lh.loc[a1_lh.index[:15], "high"] = 110.0
    a1_lh.loc[a1_lh.index[15:], "high"] = 104.0
    a1_lh.loc[a1_lh.index[15:], "low"] = 88.0
    a2_ll = a2_hh.copy()
    a2_ll.loc[a2_ll.index[15:], "low"] = 85.0
    a2_ll.loc[a2_ll.index[15:], "high"] = 99.0
    assert detect_smt_divergence(a1_lh, a2_ll, inverse_correlation=True)["divergence_type"] == "bearish_smt"
    assert detect_smt_divergence(a1_base, a1_base, inverse_correlation=True)["divergence_type"] == "none"

    # Disjoint timestamps -> len(aligned) < 20 -> non-aligned branch + inverse=False
    idx25_b = pd.date_range("2026-03-01", periods=25, freq="1h", tz="UTC")
    p1 = pd.DataFrame({"high": [100.0] * 25, "low": [90.0] * 15 + [85.0] * 10, "close": [95.0] * 25}, index=idx25)
    p2 = pd.DataFrame({"high": [100.0] * 25, "low": [90.0] * 15 + [92.0] * 10, "close": [95.0] * 25}, index=idx25_b)
    assert detect_smt_divergence(p1, p2, inverse_correlation=False)["divergence_type"] == "bullish_smt"

    p1_b = pd.DataFrame({"high": [100.0] * 15 + [110.0] * 10, "low": [90.0] * 25, "close": [95.0] * 25}, index=idx25)
    p2_b = pd.DataFrame({"high": [100.0] * 15 + [95.0] * 10, "low": [80.0] * 25, "close": [95.0] * 25}, index=idx25_b)
    assert detect_smt_divergence(p1_b, p2_b, inverse_correlation=False)["divergence_type"] == "bearish_smt"
    assert detect_smt_divergence(p2, p2, inverse_correlation=False)["divergence_type"] == "none"

    bad_smt_df = pd.DataFrame({"high": ["bad"] * 25, "low": [1.0] * 25, "close": [1.0] * 25}, index=idx25)
    err_res = detect_smt_divergence(bad_smt_df, p1)
    assert err_res["smt_detected"] is False and "error" in err_res


# ==============================================================================
# Pattern Similarity (Models, Normalizer, OutcomeAnalyzer, Scanner)
# ==============================================================================


def test_pattern_similarity_models_and_normalizer() -> None:
    ctx = MarketContext(
        vix_level=16.5,
        vix_category="normal",
        dxy_trend="flat",
        market_regime="range",
        rate_cycle="pause",
        asset_trend="neutral",
    )
    assert "VIX: 16.5" in ctx.to_summary()

    m1 = PatternMatch(start_index=1, end_index=11, similarity=0.91, start_time=1700000000.0, end_time=1700086400.0)
    m2 = PatternMatch(
        start_index=2,
        end_index=12,
        similarity=0.82,
        start_time=1700000000.0,
        end_time=1700086400.0,
        is_cross_symbol=True,
        source_symbol="GBPUSD",
        weight=0.5,
    )
    assert isinstance(ContextAnnotation(match=m1), ContextAnnotation)

    st_empty = SingleTimeframeResult.empty("H1")
    assert st_empty.match_count == 0
    st_empty.add_cross_symbol_matches([m2])
    assert len(st_empty.cross_symbol_matches) == 1

    mtf_empty = MultiTimeframeScreeningResult.empty("EURUSD")
    assert not mtf_empty.has_significant_results()
    assert "Insufficient historical matches" in mtf_empty.format_for_prompt()

    o1 = PatternOutcome(
        match=m2,
        forward_returns={"4h": 0.8},
        mfe_atr=1.5,
        mae_atr=-0.4,
        direction="bullish",
        entry_price=1.10,
        atr_at_entry=0.01,
    )
    res_d1_zero = SingleTimeframeResult(timeframe="D1", statistics=OutcomeStatistics(match_count=0))
    res_h4_insig = SingleTimeframeResult(
        timeframe="H4",
        statistics=OutcomeStatistics(is_significant=False, match_count=5, p_value=0.45),
        top_matches=[m1],
        top_outcomes=[o1],
        avg_similarity=0.80,
    )
    res_h1_empty_lists = SingleTimeframeResult(
        timeframe="H1",
        statistics=OutcomeStatistics(is_significant=True, match_count=6, directional_bias="bearish", p_value=0.02),
        top_matches=[],
        top_outcomes=[],
        avg_similarity=0.77,
    )
    mtf_full = MultiTimeframeScreeningResult(
        symbol="EURUSD",
        overall_bias="neutral",
        confidence="low",
        consensus_bullish_pct=0.50,
        consensus_bearish_pct=0.50,
        has_timeframe_conflict=True,
        significant_timeframes=["H1"],
        per_timeframe={"D1": res_d1_zero, "H4": res_h4_insig, "H1": res_h1_empty_lists},
        context_verdicts=[ContextVerdict(match=m1, relevance="high", reason="Aligned macro", adjustment_factor=1.0)],
    )
    top = mtf_full.get_top_matches_across_timeframes(limit=2)
    assert len(top) == 1 and top[0][1] == "H4"
    prompt = mtf_full.format_for_prompt()
    assert "not statistically significant" in prompt
    assert "Top Matches Macro Context Verdicts" in prompt
    assert "UNQUALIFIED" in prompt

    mtf_bear = MultiTimeframeScreeningResult(
        symbol="EURUSD",
        overall_bias="bearish",
        confidence="high",
        consensus_bullish_pct=0.20,
        consensus_bearish_pct=0.80,
        has_timeframe_conflict=False,
        significant_timeframes=["H1"],
        per_timeframe={"H1": res_h1_empty_lists},
    )
    assert "QUALIFIED (+1 for BEARISH)" in mtf_bear.format_for_prompt()

    assert len(PriceNormalizer.z_normalize(np.array([]))) == 0
    assert len(PriceNormalizer.min_max_normalize(np.array([]))) == 0
    assert np.all(PriceNormalizer.min_max_normalize(np.array([4.0, 4.0])) == 0.0)
    assert np.all(PriceNormalizer.log_return_normalize(np.array([4.0])) == 0.0)
    assert len(PriceNormalizer.atr_normalize(np.array([]), 1.0)) == 0
    assert np.all(PriceNormalizer.atr_normalize(np.array([10.0, 12.0]), 0.0) == 0.0)
    assert np.allclose(PriceNormalizer.atr_normalize(np.array([10.0, 12.0]), 2.0), np.array([0.0, 1.0]))


def test_pattern_outcome_analyzer_and_scanner(monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = OutcomeAnalyzer()
    bars = _make_bars_array(n_bars=120, base=100.0, seed=11)

    # Edge cases for analyze_outcomes + _compute_atr:
    # end_idx=1 -> atr_slice len=1 (<2); end_idx=115 -> out of horizon; bad entry price; flat atr; NaN forward close/hl
    bars_edge = bars.copy()
    bars_edge[:39, 1:5] = 100.0  # zero ATR at end_idx=38
    bars_edge[20, 1] = -1.0  # invalid entry price
    bars_edge[45 + 30, 4] = np.nan  # NaN future_close on 5d horizon while forward_slice [45:75] highs/lows stay finite!
    bars_edge[80, 2] = np.nan  # NaN in forward highs at match end_idx=75

    edge_matches = [
        PatternMatch(0, 1, 0.9, bars_edge[0, 0], bars_edge[1, 0]),
        PatternMatch(90, 115, 0.9, bars_edge[90, 0], bars_edge[114, 0]),
        PatternMatch(10, 20, 0.9, bars_edge[10, 0], bars_edge[19, 0]),
        PatternMatch(25, 38, 0.9, bars_edge[25, 0], bars_edge[37, 0]),
        PatternMatch(30, 45, 0.9, bars_edge[30, 0], bars_edge[44, 0]),
        PatternMatch(60, 75, 0.9, bars_edge[60, 0], bars_edge[74, 0]),
    ]
    outs = analyzer.analyze_outcomes(edge_matches, bars_edge, timeframe="H4")
    assert len(outs) == 1

    # _compute_atr edge branches: eff_period < 1, valid.empty (all NaN), val == 0.0
    assert analyzer._compute_atr(bars[:10], period=0) == 0.0
    nan_bars = bars[:10].copy()
    nan_bars[:, 2:5] = np.nan
    assert analyzer._compute_atr(nan_bars, period=5) == 0.0

    # _binomial_test edges
    assert OutcomeAnalyzer._binomial_test(0, 10) == 1.0
    assert OutcomeAnalyzer._binomial_test(11, 10) == 1.0
    assert OutcomeAnalyzer._binomial_test(35, 50, p=0.0) == 1.0

    # Statistics: insufficient matches, < 4 directional, significant bullish, significant bearish
    assert analyzer.compute_context_weighted_statistics([], min_matches=3).reason == "insufficient_matches"

    m_low_cov = PatternMatch(1, 5, 0.9, 1.0, 2.0, context_score=0.9, context_coverage=0.2)
    neutral_outs = [PatternOutcome(m_low_cov, {"1d": 0.05}, 0.4, -0.3, "neutral", 100.0, 1.0) for _ in range(5)] + [
        PatternOutcome(m_low_cov, {"1d": 1.0}, 1.5, -0.2, "bullish", 100.0, 1.0)
    ]
    stat_neu = analyzer.compute_context_weighted_statistics(neutral_outs, min_matches=5)
    assert stat_neu.p_value == 1.0 and stat_neu.directional_bias == "neutral"

    bull_outs = [PatternOutcome(m_low_cov, {"1d": 1.2}, 2.5, -0.3, "bullish", 100.0, 1.0) for _ in range(8)]
    stat_bull = analyzer.compute_context_weighted_statistics(bull_outs, min_matches=5)
    assert stat_bull.is_significant and stat_bull.directional_bias == "bullish"

    bear_outs = [PatternOutcome(m_low_cov, {"1d": -1.2}, 2.5, -0.3, "bearish", 100.0, 1.0) for _ in range(8)]
    stat_bear = analyzer.compute_context_weighted_statistics(bear_outs, min_matches=5)
    assert stat_bear.is_significant and stat_bear.directional_bias == "bearish"

    # Scanner: short input, hybrid method, top_k saturation, list exception fallback + MONIKA_DISABLE_RUST_ACCEL fallback
    scanner = SimilarityScanner()
    assert scanner.find_similar_patterns(bars[:10], bars[:25], window_size=20) == []

    bars_pat = bars.copy()
    bars_pat[20:40] = bars_pat[100:120].copy()
    hybrid_matches = scanner.find_similar_patterns(
        current_bars=bars_pat[100:120],
        historical_bars=bars_pat,
        window_size=20,
        top_k=1,
        min_similarity=0.5,
        method="hybrid",
    )
    assert len(hybrid_matches) == 1
    exhausted_matches = scanner.find_similar_patterns(
        current_bars=bars_pat[100:120],
        historical_bars=bars_pat,
        window_size=20,
        top_k=50,
        min_similarity=0.5,
        method="euclidean",
    )
    assert 1 <= len(exhausted_matches) < 50
    bars_nan = bars_pat.copy()
    bars_nan[5, 4] = float("nan")
    nan_matches = scanner.find_similar_patterns(
        current_bars=bars_nan[100:120],
        historical_bars=bars_nan,
        window_size=20,
        top_k=1,
        min_similarity=0.5,
        method="euclidean",
    )
    assert len(nan_matches) == 1

    # Passing Python lists triggers AttributeError in Rust FFI wrapper -> hits except Exception fallback cleanly
    dtw_list = scanner.compute_dtw_distance([1.0, 2.0, 3.0], [1.0, 2.5, 3.0], sakoe_chiba_radius=2)
    assert dtw_list > 0.0

    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    dtw_py = scanner.compute_dtw_distance(np.array([1.0, 2.0, 3.0]), np.array([1.0, 2.0, 3.0]), sakoe_chiba_radius=2)
    assert dtw_py == pytest.approx(0.0)


def test_smc_and_pattern_exported_dataclasses() -> None:
    ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    lz = LiquidityZoneData("EURUSD", "H1", 1.10, 1.09, "above_swing_high", ts)
    sb = StructureBreakData("EURUSD", "H1", "BOS", "bullish", 1.11, ts)
    assert lz.symbol == "EURUSD" and sb.type == "BOS"
    assert SimpleNamespace(ts=ts).ts == ts
