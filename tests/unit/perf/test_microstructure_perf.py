"""
Microstructure Performance Gate (Phase 5.4).
Enforces hard performance budgets on production market structure detection:
Processes 5,000 candle bars via native Rust C-ABI (`find_swings_f64`, `find_fvg_f64`)
and domain SMC detectors (`find_swings`, `find_fvg`) with Rust/Python parity.
"""

from __future__ import annotations

import time

import numpy as np
import pandas as pd

from monika.core.native.rust_bridge import (
    find_fvg_f64,
    find_swings_f64,
    is_rust_accelerator_available,
)
from monika.domain.indicators.smc import find_fvg, find_swings
from monika.domain.indicators.smc.models import _causal_atr_array


def _make_seeded_candles(num_candles: int = 5000) -> tuple[pd.DataFrame, np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(42)
    returns = rng.normal(0.0, 0.004, num_candles)
    closes = 2000.0 * np.exp(np.cumsum(returns))
    opens = np.roll(closes, 1)
    opens[0] = 2000.0
    wick = rng.uniform(0.2, 1.5, num_candles)
    highs = np.maximum(opens, closes) + wick
    lows = np.minimum(opens, closes) - wick
    volumes = rng.uniform(100.0, 2000.0, num_candles)
    dates = pd.date_range("2025-01-01", periods=num_candles, freq="1h", tz="UTC")
    df = pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )
    atr = _causal_atr_array(highs, lows, closes, period=14)
    return df, highs, lows, atr


def test_native_rust_microstructure_speed_budget():
    """Benchmark native Rust `find_swings_f64` and `find_fvg_f64` on 5,000 candles under 50ms."""
    assert is_rust_accelerator_available() is True
    _, highs, lows, atr = _make_seeded_candles(5000)

    # Warm-up pass
    find_swings_f64(highs[:100], lows[:100], window=5)
    find_fvg_f64(highs[:100], lows[:100], atr[:100], min_atr_factor=0.3)

    start_time = time.perf_counter()
    swings_res = find_swings_f64(highs, lows, window=5)
    fvg_res = find_fvg_f64(highs, lows, atr, min_atr_factor=0.3)
    elapsed_seconds = time.perf_counter() - start_time

    assert swings_res is not None
    sh_idx, sl_idx = swings_res
    assert len(sh_idx) > 50
    assert len(sl_idx) > 50

    assert fvg_res is not None
    formed_idx, fvg_types, gap_highs, gap_lows, _ = fvg_res
    assert len(formed_idx) > 100
    assert int(np.count_nonzero(fvg_types == 1)) > 20
    assert int(np.count_nonzero(fvg_types == 2)) > 20
    assert np.all(gap_highs > gap_lows)

    assert elapsed_seconds < 0.050, (
        f"Native Rust microstructure detection took {elapsed_seconds * 1000:.2f}ms (> 50ms budget)"
    )


def test_domain_smc_rust_and_python_fallback_speed_and_parity(monkeypatch):
    """Benchmark production `find_swings` + `find_fvg` with Rust and Python fallback on 5,000 candles."""
    df, _, _, _ = _make_seeded_candles(5000)

    # Warm-up pass
    find_swings(df.iloc[:100], swing_window=5)
    find_fvg(df.iloc[:100], "XAUUSD", "H1", min_atr_factor=0.3)

    start_rust = time.perf_counter()
    sh_rust, sl_rust = find_swings(df, swing_window=5)
    fvg_rust = find_fvg(df, "XAUUSD", "H1", min_atr_factor=0.3)
    rust_elapsed = time.perf_counter() - start_rust

    assert len(sh_rust) > 50 and len(sl_rust) > 50
    assert len(fvg_rust) > 100
    assert rust_elapsed < 0.250, f"Domain SMC Rust pass took {rust_elapsed * 1000:.2f}ms (> 250ms budget)"

    # Benchmark pure-Python fallback path with Rust accelerator disabled
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    start_py = time.perf_counter()
    sh_py, sl_py = find_swings(df, swing_window=5)
    fvg_py = find_fvg(df, "XAUUSD", "H1", min_atr_factor=0.3)
    py_elapsed = time.perf_counter() - start_py

    assert py_elapsed < 0.600, f"Domain SMC Python fallback took {py_elapsed * 1000:.2f}ms (> 600ms budget)"

    # Strict Rust <-> Python fallback parity across all 5,000 candles
    assert sh_rust["timestamp"].tolist() == sh_py["timestamp"].tolist()
    assert sl_rust["timestamp"].tolist() == sl_py["timestamp"].tolist()
    assert [(f.formed_at, f.direction, f.gap_low, f.gap_high, f.filled_at) for f in fvg_rust] == [
        (f.formed_at, f.direction, f.gap_low, f.gap_high, f.filled_at) for f in fvg_py
    ]
