# ==============================================================================
# File: tests/indicators/test_indicators_hypothesis.py
# Property-Based Quantitative Invariants (Hypothesis)
# ==============================================================================

"""Property-based verification of indicator bounds, symmetry, and fail-closed invariants."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from hypothesis import given, settings
from hypothesis import strategies as st

from monika.domain.indicators.classic import compute_adx, compute_atr, compute_rsi
from monika.domain.indicators.microstructure import compute_vpin
from monika.domain.indicators.pattern_similarity.models import PatternMatch
from monika.domain.indicators.pattern_similarity.outcome_analyzer import OutcomeAnalyzer
from monika.domain.indicators.pattern_similarity.scanner import SimilarityScanner
from monika.domain.indicators.regime_detector import SchmittRegimeDetector


@st.composite
def ohlc_bars_strategy(draw, min_len: int = 40, max_len: int = 90):
    n = draw(st.integers(min_value=min_len, max_value=max_len))
    deltas = draw(
        st.lists(
            st.floats(min_value=-2.0, max_value=2.0, allow_nan=False, allow_infinity=False), min_size=n, max_size=n
        )
    )
    closes = np.maximum(10.0, 100.0 + np.cumsum(deltas))
    spreads = draw(
        st.lists(st.floats(min_value=0.0, max_value=2.0, allow_nan=False, allow_infinity=False), min_size=n, max_size=n)
    )
    spreads_arr = np.asarray(spreads, dtype=np.float64)
    highs = closes + spreads_arr
    lows = np.maximum(0.5, closes - spreads_arr)
    opens = (highs + lows) * 0.5
    return opens, highs, lows, closes


@settings(max_examples=25, deadline=None)
@given(bars=ohlc_bars_strategy(min_len=45, max_len=80), period=st.integers(min_value=3, max_value=14))
def test_rsi_atr_adx_mathematical_bounds(bars, period: int):
    _, highs, lows, closes = bars
    h_s = pd.Series(highs)
    l_s = pd.Series(lows)
    c_s = pd.Series(closes)

    rsi = compute_rsi(c_s, period=period).dropna()
    assert ((rsi >= 0.0) & (rsi <= 100.0)).all()

    atr = compute_atr(h_s, l_s, c_s, period=period).dropna()
    assert (atr >= 0.0).all()

    adx, p_di, m_di = compute_adx(h_s, l_s, c_s, period=period)
    valid_adx = adx.dropna()
    if not valid_adx.empty:
        assert ((valid_adx >= 0.0) & (valid_adx <= 100.0 + 1e-9)).all()
    for di in (p_di.dropna(), m_di.dropna()):
        if not di.empty:
            assert ((di >= 0.0) & (di <= 100.0 + 1e-9)).all()


@settings(max_examples=20, deadline=None)
@given(
    prices=st.lists(
        st.floats(min_value=1.0, max_value=5000.0, allow_nan=False, allow_infinity=False), min_size=15, max_size=40
    ),
    zero_vol=st.booleans(),
)
def test_vpin_always_bounded_or_fail_closed_nan(prices: list[float], zero_vol: bool):
    vols = [0.0] * len(prices) if zero_vol else [100.0] * len(prices)
    df = pd.DataFrame({"price": prices, "volume": vols})
    val = compute_vpin(df, bucket_volume=50.0, n_buckets=5)
    if zero_vol:
        assert math.isnan(val)
    elif math.isfinite(val):
        assert 0.0 <= val <= 1.0


@settings(max_examples=20, deadline=None)
@given(scale=st.floats(min_value=0.0, max_value=2.0, allow_nan=False, allow_infinity=False))
def test_schmitt_regime_never_disarms_on_nan_dropout(scale: float):
    det = SchmittRegimeDetector(enter_fused=0.50, exit_fused=0.30, correlation_window=30)
    rng = np.random.default_rng(7)
    factor = rng.normal(0.0, 0.02, 40)
    crisis_df = pd.DataFrame({"A": factor, "B": factor + 1e-5, "C": factor - 1e-5})
    det.update(crisis_df)
    assert det.state.name == "FUSED"

    nan_df = pd.DataFrame({"A": [np.nan] * 30, "B": [scale] * 30})
    state_after = det.update(nan_df)
    assert state_after.name == "FUSED"


@settings(max_examples=20, deadline=None)
@given(step=st.floats(min_value=0.5, max_value=3.0, allow_nan=False, allow_infinity=False))
def test_outcome_analyzer_bull_bear_symmetry(step: float):
    n = 90
    ts = np.arange(n, dtype=float) * 3600.0
    bull_c = 100.0 + np.arange(n, dtype=float) * step * 0.2
    bear_c = 200.0 - np.arange(n, dtype=float) * step * 0.2
    bull_bars = np.column_stack([ts, bull_c - 0.1, bull_c + 0.3, bull_c - 0.3, bull_c, np.full(n, 500.0)])
    bear_bars = np.column_stack([ts, bear_c + 0.1, bear_c + 0.3, bear_c - 0.3, bear_c, np.full(n, 500.0)])

    m = PatternMatch(start_index=10, end_index=30, similarity=0.9, start_time=ts[10], end_time=ts[29])
    analyzer = OutcomeAnalyzer()
    o_bull = analyzer.analyze_outcomes([m], bull_bars, timeframe="D1")
    o_bear = analyzer.analyze_outcomes([m], bear_bars, timeframe="D1")
    if o_bull and o_bear:
        assert o_bull[0].direction == "bullish"
        assert o_bear[0].direction == "bearish"
        assert o_bull[0].mfe_atr > 0.0
        assert o_bear[0].mfe_atr > 0.0
        assert o_bull[0].mae_atr <= 0.0
        assert o_bear[0].mae_atr <= 0.0


def test_scanner_never_emits_nan_matches():
    rng = np.random.default_rng(19)
    n = 100
    c = 100.0 + np.cumsum(rng.normal(0.0, 1.0, n))
    c[30:40] = np.nan
    bars = np.column_stack([np.arange(n) * 3600.0, c, c + 0.5, c - 0.5, c, np.full(n, 100.0)])
    matches = SimilarityScanner().find_similar_patterns(bars[-15:], bars, window_size=15, top_k=5, min_similarity=0.3)
    assert all(math.isfinite(m.similarity) for m in matches)
