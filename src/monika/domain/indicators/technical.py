# ==============================================================================
# File: domain/indicators/technical.py
# ==============================================================================

"""
Pure Domain Technical Indicator Calculator.

Calculates all canonical technical indicators in-memory from pandas DataFrames
without database sessions, async orchestration, or reverse service hijacks.
For DB persistence and async orchestration, use
``monika.application.services.technical_indicator_service.TechnicalIndicatorService``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd

from monika.core.serialization import fast_json
from monika.domain.indicators.classic import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_cvd_series,
    compute_donchian_channels,
    compute_ichimoku,
    compute_ichimoku_series,
    compute_keltner_channels,
    compute_lag1_autocorrelation,
    compute_macd,
    compute_moving_averages,
    compute_obv,
    compute_pivot_points,
    compute_rsi,
    compute_stochastic,
    compute_supertrend,
    compute_vwap,
    compute_wma,
    compute_yang_zhang_volatility,
    detect_macd_divergence,
    detect_rsi_divergence,
)

logger = logging.getLogger(__name__)


def _build_entry(name: str, value: Any, include_json: bool) -> dict[str, Any]:
    """Build indicator record with optional eager JSON serialization."""
    if include_json:
        return {"name": name, "value_json": fast_json.dumps(value)}
    return {"name": name, "value": value}


def _append_scalar_series(
    result_map: dict[datetime, list[dict[str, Any]]],
    keys: list[datetime],
    name: str,
    series: Optional[pd.Series],
    n_target: int,
    decimals: int,
    include_json: bool = True,
) -> None:
    if series is None or len(series) == 0:
        return
    arr = series.to_numpy(dtype=float)[-n_target:]
    for idx, ts in enumerate(keys):
        v = arr[idx]
        if not np.isnan(v):
            result_map[ts].append(_build_entry(name, round(float(v), decimals), include_json))


def _append_macd(
    result_map: dict[datetime, list[dict[str, Any]]],
    keys: list[datetime],
    macd_line: Optional[pd.Series],
    signal_line: Optional[pd.Series],
    hist_line: Optional[pd.Series],
    n_target: int,
    include_json: bool = True,
) -> None:
    if macd_line is None or len(macd_line) == 0:
        return
    m_arr = macd_line.to_numpy(dtype=float)[-n_target:]
    s_arr = signal_line.to_numpy(dtype=float)[-n_target:] if signal_line is not None else None
    h_arr = hist_line.to_numpy(dtype=float)[-n_target:] if hist_line is not None else None

    for idx, ts in enumerate(keys):
        m = m_arr[idx]
        if not np.isnan(m):
            s = s_arr[idx] if s_arr is not None else np.nan
            h = h_arr[idx] if h_arr is not None else np.nan
            result_map[ts].append(
                _build_entry(
                    "MACD",
                    {
                        "macd": round(float(m), 5),
                        "signal": round(float(s), 5) if not np.isnan(s) else None,
                        "histogram": round(float(h), 5) if not np.isnan(h) else None,
                    },
                    include_json,
                )
            )


def _append_bollinger(
    result_map: dict[datetime, list[dict[str, Any]]],
    keys: list[datetime],
    upper: Optional[pd.Series],
    mid: Optional[pd.Series],
    lower: Optional[pd.Series],
    pct_b: Optional[pd.Series],
    width: Optional[pd.Series],
    n_target: int,
    include_json: bool = True,
) -> None:
    if upper is None or mid is None or lower is None or len(upper) == 0:
        return
    u_arr = upper.to_numpy(dtype=float)[-n_target:]
    m_arr = mid.to_numpy(dtype=float)[-n_target:]
    l_arr = lower.to_numpy(dtype=float)[-n_target:]
    p_arr = pct_b.to_numpy(dtype=float)[-n_target:] if pct_b is not None else None
    w_arr = width.to_numpy(dtype=float)[-n_target:] if width is not None else None

    for idx, ts in enumerate(keys):
        u, m, l_val = u_arr[idx], m_arr[idx], l_arr[idx]
        if not np.isnan(u) and not np.isnan(m) and not np.isnan(l_val):
            p = p_arr[idx] if p_arr is not None else np.nan
            w = w_arr[idx] if w_arr is not None else np.nan
            result_map[ts].append(
                _build_entry(
                    "BBANDS",
                    {
                        "upper": round(float(u), 5),
                        "mid": round(float(m), 5),
                        "lower": round(float(l_val), 5),
                        "pct_b": round(float(p), 4) if not np.isnan(p) else None,
                        "width": round(float(w), 4) if not np.isnan(w) else None,
                    },
                    include_json,
                )
            )


def _append_stochastic(
    result_map: dict[datetime, list[dict[str, Any]]],
    keys: list[datetime],
    k_series: Optional[pd.Series],
    d_series: Optional[pd.Series],
    n_target: int,
    include_json: bool = True,
) -> None:
    if k_series is None or len(k_series) == 0:
        return
    k_arr = k_series.to_numpy(dtype=float)[-n_target:]
    d_arr = d_series.to_numpy(dtype=float)[-n_target:] if d_series is not None else None

    for idx, ts in enumerate(keys):
        k_val = k_arr[idx]
        if not np.isnan(k_val):
            d_val = d_arr[idx] if d_arr is not None else np.nan
            result_map[ts].append(
                _build_entry(
                    "STOCH",
                    {
                        "k": round(float(k_val), 2),
                        "d": round(float(d_val), 2) if not np.isnan(d_val) else None,
                    },
                    include_json,
                )
            )


def _append_adx(
    result_map: dict[datetime, list[dict[str, Any]]],
    keys: list[datetime],
    period: int,
    adx_series: Optional[pd.Series],
    plus_di: Optional[pd.Series],
    minus_di: Optional[pd.Series],
    n_target: int,
    include_json: bool = True,
) -> None:
    if adx_series is None or len(adx_series) == 0:
        return
    a_arr = adx_series.to_numpy(dtype=float)[-n_target:]
    p_arr = plus_di.to_numpy(dtype=float)[-n_target:] if plus_di is not None else None
    m_arr = minus_di.to_numpy(dtype=float)[-n_target:] if minus_di is not None else None

    for idx, ts in enumerate(keys):
        v = a_arr[idx]
        if not np.isnan(v):
            pos = p_arr[idx] if p_arr is not None else np.nan
            neg = m_arr[idx] if m_arr is not None else np.nan
            result_map[ts].append(
                _build_entry(
                    f"ADX_{period}",
                    {
                        "adx": round(float(v), 2),
                        "plus_di": round(float(pos), 2) if not np.isnan(pos) else None,
                        "minus_di": round(float(neg), 2) if not np.isnan(neg) else None,
                        "trending": bool(v > 25),
                        "strong": bool(v > 40),
                    },
                    include_json,
                )
            )


class TechnicalIndicatorCalculator:
    """Pure in-memory domain calculator for OHLCV technical indicators (zero DB/service coupling)."""

    def __init__(self, settings: Optional[dict] = None):
        cfg = (settings or {}).get("trading", {}).get("indicators", {}) or (settings or {}).get("indicators", {})
        self.ma_periods: list[int] = cfg.get("ma_periods", [20, 50, 200])
        self.rsi_period: int = cfg.get("rsi_period", 14)
        self.stoch_k: int = cfg.get("stochastic_k", 14)
        self.stoch_d: int = cfg.get("stochastic_d", 3)
        self.macd_fast: int = cfg.get("macd_fast", 12)
        self.macd_slow: int = cfg.get("macd_slow", 26)
        self.macd_signal: int = cfg.get("macd_signal", 9)
        self.bb_period: int = cfg.get("bollinger_period", 20)
        self.bb_std: float = float(cfg.get("bollinger_std", 2.0))
        self.atr_period: int = cfg.get("atr_period", 14)
        self.adx_period: int = cfg.get("adx_period", 14)

    def _compute_all(
        self,
        df: pd.DataFrame,
        is_final: bool = True,
        *,
        include_json: bool = True,
    ) -> dict[datetime, list[dict[str, Any]]]:
        """Compute canonical indicators across the trailing 100 bars of an OHLCV DataFrame."""
        if df is None or len(df) == 0:
            return {}

        required_cols = ("open", "high", "low", "close", "volume")
        if not all(col in df.columns for col in required_cols):
            return {}

        if not is_final and len(df) > 1:
            df = df.iloc[:-1].copy()

        target_df = df.iloc[-100:] if len(df) > 100 else df
        n_target = len(target_df)

        keys: list[datetime] = []
        for t in target_df.index:
            if hasattr(t, "to_pydatetime"):
                keys.append(t.to_pydatetime())
            elif isinstance(t, (int, float)):
                keys.append(datetime.fromtimestamp(float(t), tz=timezone.utc))
            else:
                p_ts = pd.to_datetime(t)
                keys.append(p_ts.to_pydatetime() if hasattr(p_ts, "to_pydatetime") else t)

        result: dict[datetime, list[dict[str, Any]]] = {ts: [] for ts in keys}

        from monika.core.native.rust_bridge import (
            BUNDLE_FLAG_OBV,
            BUNDLE_FLAG_YZ_AC1,
            compute_canonical_bundle_f64,
        )

        vol_arr = df["volume"].to_numpy(dtype=np.float64, copy=False)
        has_pos_vol = bool(len(vol_arr) > 0 and (vol_arr > 0).any())
        b_flags = BUNDLE_FLAG_YZ_AC1 | (BUNDLE_FLAG_OBV if has_pos_vol else 0)
        bundle = compute_canonical_bundle_f64(
            df["open"].to_numpy(dtype=np.float64, copy=False),
            df["high"].to_numpy(dtype=np.float64, copy=False),
            df["low"].to_numpy(dtype=np.float64, copy=False),
            df["close"].to_numpy(dtype=np.float64, copy=False),
            vol_arr,
            sma_periods=tuple(self.ma_periods),
            ema_periods=tuple(self.ma_periods),
            n_tail=n_target,
            flags=b_flags,
            rsi_period=self.rsi_period,
            macd_fast=self.macd_fast,
            macd_slow=self.macd_slow,
            macd_signal=self.macd_signal,
            bb_period=self.bb_period,
            bb_std=float(self.bb_std),
            stoch_k=self.stoch_k,
            stoch_d=self.stoch_d,
            atr_period=self.atr_period,
            adx_period=self.adx_period,
            yz_window=20,
            ac1_window=20,
        )
        if bundle is not None:
            for period in self.ma_periods:
                _append_scalar_series(
                    result, keys, f"SMA_{period}", pd.Series(bundle[f"sma_{period}"]), n_target, 5, include_json
                )
                _append_scalar_series(
                    result, keys, f"EMA_{period}", pd.Series(bundle[f"ema_{period}"]), n_target, 5, include_json
                )
            _append_scalar_series(
                result, keys, f"RSI_{self.rsi_period}", pd.Series(bundle["rsi"]), n_target, 2, include_json
            )
            _append_macd(
                result,
                keys,
                pd.Series(bundle["macd"]),
                pd.Series(bundle["macd_signal"]),
                pd.Series(bundle["macd_hist"]),
                n_target,
                include_json,
            )
            _append_bollinger(
                result,
                keys,
                pd.Series(bundle["bb_upper"]),
                pd.Series(bundle["bb_middle"]),
                pd.Series(bundle["bb_lower"]),
                pd.Series(bundle["bb_pct_b"]),
                pd.Series(bundle["bb_width"]),
                n_target,
                include_json,
            )
            _append_stochastic(
                result, keys, pd.Series(bundle["stoch_k"]), pd.Series(bundle["stoch_d"]), n_target, include_json
            )
            if has_pos_vol:
                _append_scalar_series(result, keys, "OBV", pd.Series(bundle["obv"]), n_target, 2, include_json)
            _append_scalar_series(
                result, keys, f"ATR_{self.atr_period}", pd.Series(bundle["atr"]), n_target, 5, include_json
            )
            _append_adx(
                result,
                keys,
                self.adx_period,
                pd.Series(bundle["adx"]),
                pd.Series(bundle["plus_di"]),
                pd.Series(bundle["minus_di"]),
                n_target,
                include_json,
            )
            _append_scalar_series(
                result, keys, "YANG_ZHANG_VOL_20", pd.Series(bundle["yang_zhang"]), n_target, 6, include_json
            )
            _append_scalar_series(result, keys, "AC1_20", pd.Series(bundle["ac1"]), n_target, 4, include_json)
            return result

        close = pd.Series(df["close"])
        high = pd.Series(df["high"])
        low = pd.Series(df["low"])

        ma_dict = compute_moving_averages(
            close,
            sma_periods=tuple(self.ma_periods),
            ema_periods=tuple(self.ma_periods),
        )
        for period in self.ma_periods:
            _append_scalar_series(
                result, keys, f"SMA_{period}", ma_dict.get(f"SMA_{period}"), n_target, 5, include_json
            )
            _append_scalar_series(
                result, keys, f"EMA_{period}", ma_dict.get(f"EMA_{period}"), n_target, 5, include_json
            )

        rsi_series = compute_rsi(close, period=self.rsi_period)
        _append_scalar_series(result, keys, f"RSI_{self.rsi_period}", rsi_series, n_target, 2, include_json)

        macd_line, signal_line, hist = compute_macd(
            close, fast=self.macd_fast, slow=self.macd_slow, signal=self.macd_signal
        )
        _append_macd(result, keys, macd_line, signal_line, hist, n_target, include_json)

        bb_upper, bb_mid, bb_lower, bb_pct, bb_width = compute_bollinger_bands(
            close, period=self.bb_period, std_dev=float(self.bb_std)
        )
        _append_bollinger(result, keys, bb_upper, bb_mid, bb_lower, bb_pct, bb_width, n_target, include_json)

        stoch_k_series, stoch_d_series = compute_stochastic(
            high, low, close, k_period=self.stoch_k, d_period=self.stoch_d
        )
        _append_stochastic(result, keys, stoch_k_series, stoch_d_series, n_target, include_json)

        volume = pd.Series(df["volume"]) if "volume" in df.columns else None
        if volume is not None and len(volume) > 0 and (volume > 0).any():
            obv_series = compute_obv(close, volume)
            _append_scalar_series(result, keys, "OBV", obv_series, n_target, 2, include_json)

        atr_series = compute_atr(high, low, close, period=self.atr_period)
        _append_scalar_series(result, keys, f"ATR_{self.atr_period}", atr_series, n_target, 5, include_json)

        adx_series, adx_pos, adx_neg = compute_adx(high, low, close, period=self.adx_period)
        _append_adx(result, keys, self.adx_period, adx_series, adx_pos, adx_neg, n_target, include_json)

        yz_series = compute_yang_zhang_volatility(df, window=20)
        _append_scalar_series(result, keys, "YANG_ZHANG_VOL_20", yz_series, n_target, 6, include_json)

        ac1_series = compute_lag1_autocorrelation(close, window=20)
        _append_scalar_series(result, keys, "AC1_20", ac1_series, n_target, 4, include_json)

        return result


__all__ = [
    "TechnicalIndicatorCalculator",
    "compute_adx",
    "compute_atr",
    "compute_bollinger_bands",
    "compute_cvd_series",
    "compute_donchian_channels",
    "compute_ichimoku",
    "compute_ichimoku_series",
    "compute_keltner_channels",
    "compute_lag1_autocorrelation",
    "compute_macd",
    "compute_moving_averages",
    "compute_obv",
    "compute_pivot_points",
    "compute_rsi",
    "compute_stochastic",
    "compute_supertrend",
    "compute_vwap",
    "compute_wma",
    "compute_yang_zhang_volatility",
    "detect_macd_divergence",
    "detect_rsi_divergence",
]
