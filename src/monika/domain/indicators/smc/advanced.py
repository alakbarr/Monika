# ==============================================================================
# File: indicators/smc/advanced.py
# ==============================================================================

"""Causal ICT/SMC Primitives: Inducement, Judas Swing, Equal Pools, SMT Divergence."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

import numpy as np
import pandas as pd

from monika.domain.indicators.smc.models import (
    EqualPoolResult,
    InducementResult,
    JudasSwingResult,
    _causal_atr_array,
    _slice_after_timestamp,
)


def detect_inducement(df: pd.DataFrame, swings: List[Dict[str, Any]], trend: str = "bullish") -> InducementResult:
    """Identify the first minor internal pullback swing (Inducement / IDM)."""
    if df is None or len(df) < 5 or not swings:
        return InducementResult()

    trend_lower = trend.lower()
    recent_swings = [s for s in swings if s.get("type")]
    if len(recent_swings) < 2:
        return InducementResult()

    ohlcv = df.copy()
    if not isinstance(ohlcv.index, pd.DatetimeIndex) and "timestamp" in ohlcv.columns:
        ohlcv = ohlcv.set_index("timestamp")

    highs = [s for s in recent_swings if "high" in s.get("type", "")]
    lows = [s for s in recent_swings if "low" in s.get("type", "")]
    if not highs or not lows:
        return InducementResult()

    if "bull" in trend_lower:
        last_high = highs[-1]
        idm_target = lows[-1]
        idm_price = float(idm_target.get("price", 0.0))
        idm_time = str(idm_target.get("time") or idm_target.get("timestamp") or idm_target.get("formed_at", ""))

        sweep_time: Optional[str] = None
        is_swept = False
        valid_ob_low: Optional[float] = None
        valid_ob_high: Optional[float] = float(last_high.get("price", 0.0))

        if idm_time:
            after_idm = _slice_after_timestamp(ohlcv, idm_time)
            if len(after_idm) > 0:
                low_vals = np.asarray(after_idm["low"], dtype=float)
                sweep_indices = np.where(low_vals < idm_price)[0]
                if len(sweep_indices) > 0:
                    is_swept = True
                    sweep_time = str(after_idm.index[sweep_indices[0]])
                    valid_ob_low = float(np.nanmin(low_vals[sweep_indices]))

        if not is_swept:
            recent_lows = np.asarray(ohlcv["low"].iloc[-5:], dtype=float)
            recent_min = float(np.nanmin(recent_lows))
            is_swept = bool(recent_min < idm_price)
            if is_swept:
                sweep_time = str(ohlcv.index[-1])
                valid_ob_low = recent_min

        return InducementResult(
            idm_detected=True,
            idm_price=round(idm_price, 5),
            idm_time=idm_time,
            is_swept=is_swept,
            sweep_time=sweep_time,
            valid_ob_low=round(valid_ob_low, 5) if valid_ob_low is not None else None,
            valid_ob_high=round(valid_ob_high, 5) if valid_ob_high is not None else None,
            details={"trend": "bullish", "last_high": last_high.get("price")},
        )

    last_low = lows[-1]
    idm_target = highs[-1]
    idm_price = float(idm_target.get("price", 0.0))
    idm_time = str(idm_target.get("time") or idm_target.get("timestamp") or idm_target.get("formed_at", ""))

    sweep_time = None
    is_swept = False
    valid_ob_high = None
    valid_ob_low = float(last_low.get("price", 0.0))

    if idm_time:
        after_idm = _slice_after_timestamp(ohlcv, idm_time)
        if len(after_idm) > 0:
            high_vals = np.asarray(after_idm["high"], dtype=float)
            sweep_indices = np.where(high_vals > idm_price)[0]
            if len(sweep_indices) > 0:
                is_swept = True
                sweep_time = str(after_idm.index[sweep_indices[0]])
                valid_ob_high = float(np.nanmax(high_vals[sweep_indices]))

    if not is_swept:
        recent_highs = np.asarray(ohlcv["high"].iloc[-5:], dtype=float)
        recent_max = float(np.nanmax(recent_highs))
        is_swept = bool(recent_max > idm_price)
        if is_swept:
            sweep_time = str(ohlcv.index[-1])
            valid_ob_high = recent_max

    return InducementResult(
        idm_detected=True,
        idm_price=round(idm_price, 5),
        idm_time=idm_time,
        is_swept=is_swept,
        sweep_time=sweep_time,
        valid_ob_low=round(valid_ob_low, 5) if valid_ob_low is not None else None,
        valid_ob_high=round(valid_ob_high, 5) if valid_ob_high is not None else None,
        details={"trend": "bearish", "last_low": last_low.get("price")},
    )


def detect_judas_swing(
    df_m15: pd.DataFrame, asian_high: float, asian_low: float, d1_bias: str = "bullish"
) -> JudasSwingResult:
    """Detect false London Open expansion strictly during 08:00 - 09:30 UTC."""
    if df_m15 is None or len(df_m15) < 1 or not asian_high or not asian_low:
        return JudasSwingResult()

    for row in df_m15.itertuples():
        ts_val = getattr(row, "timestamp", row[0])
        if isinstance(ts_val, (pd.Timestamp, datetime)):
            bar_time = ts_val.astimezone(timezone.utc) if getattr(ts_val, "tzinfo", None) else ts_val
            hour, minute = bar_time.hour, bar_time.minute
            if not ((hour == 8) or (hour == 9 and minute <= 30)):
                continue
        elif isinstance(ts_val, str):
            try:
                dt = pd.to_datetime(ts_val, utc=True)
                if not ((dt.hour == 8) or (dt.hour == 9 and dt.minute <= 30)):
                    continue
            except ValueError, TypeError:
                continue

        bar_high = float(getattr(row, "high", 0.0))
        bar_low = float(getattr(row, "low", 0.0))
        bar_open = float(getattr(row, "open", 0.0))
        bar_close = float(getattr(row, "close", 0.0))
        candle_range = max(bar_high - bar_low, 1e-6)

        if bar_high > asian_high and bar_close < asian_high:
            rejection_ratio = (bar_high - max(bar_open, bar_close)) / candle_range
            if rejection_ratio >= 0.35:
                return JudasSwingResult(
                    judas_detected=True,
                    trap_direction="BEARISH_TRAP",
                    expansion_extreme=round(bar_high, 5),
                    rejection_ratio=round(rejection_ratio, 3),
                    asian_high=round(asian_high, 5),
                    asian_low=round(asian_low, 5),
                    timestamp=str(ts_val),
                    details=f"Swept Asian High {asian_high} during London Open (08:00-09:30 UTC) with {round(rejection_ratio * 100, 1)}% rejection wick.",
                )

        if bar_low < asian_low and bar_close > asian_low:
            rejection_ratio = (min(bar_open, bar_close) - bar_low) / candle_range
            if rejection_ratio >= 0.35:
                return JudasSwingResult(
                    judas_detected=True,
                    trap_direction="BULLISH_TRAP",
                    expansion_extreme=round(bar_low, 5),
                    rejection_ratio=round(rejection_ratio, 3),
                    asian_high=round(asian_high, 5),
                    asian_low=round(asian_low, 5),
                    timestamp=str(ts_val),
                    details=f"Swept Asian Low {asian_low} during London Open (08:00-09:30 UTC) with {round(rejection_ratio * 100, 1)}% rejection wick.",
                )

    return JudasSwingResult()


def _cluster_equal_levels(
    prices: np.ndarray,
    tols: np.ndarray,
    times: Any,
    label: str,
    min_touches: int,
    pip_factor: float,
    index_positions: Optional[np.ndarray] = None,
) -> List[EqualPoolResult]:
    """Greedily cluster sorted price levels within per-swing tolerance into EQH/EQL pools."""
    k = len(prices)
    pools: List[EqualPoolResult] = []
    if k >= min_touches >= 2:
        from monika.core.native.rust_bridge import detect_equal_levels_f64

        rust_eq = detect_equal_levels_f64(prices, tols, min_touches=min_touches)
        if rust_eq is not None:
            group_ids, avg_prices, last_tols, counts = rust_eq
            for gid in range(len(counts)):
                members = np.flatnonzero(group_ids == gid)
                swing_times = (
                    [str(times[int(index_positions[m])]) for m in members]
                    if index_positions is not None
                    else [str(times[m]) for m in members]
                )
                pools.append(
                    EqualPoolResult(
                        pool_type=label,
                        price_level=round(float(avg_prices[gid]), 5),
                        touch_count=int(counts[gid]),
                        tolerance_pips=round(float(last_tols[gid]) * pip_factor, 2),
                        swing_times=swing_times,
                    )
                )
            return pools
    used = np.zeros(k, dtype=bool)
    for i in range(k):
        if used[i]:
            continue
        used[i] = True
        rem_slice = slice(i + 1, k)
        hits_rel = np.flatnonzero((~used[rem_slice]) & (np.abs(prices[i] - prices[rem_slice]) <= tols[rem_slice]))
        if len(hits_rel) > 0:
            hits = hits_rel + (i + 1)
            used[hits] = True
            if len(hits) + 1 >= min_touches:
                members = np.concatenate(([i], hits))
                avg_price = float(np.mean(prices[members]))
                tol_final = float(tols[members[-1]])
                swing_times = (
                    [str(times[int(index_positions[m])]) for m in members]
                    if index_positions is not None
                    else [str(times[m]) for m in members]
                )
                pools.append(
                    EqualPoolResult(
                        pool_type=label,
                        price_level=round(avg_price, 5),
                        touch_count=len(members),
                        tolerance_pips=round(tol_final * pip_factor, 2),
                        swing_times=swing_times,
                    )
                )
    return pools


def detect_equal_highs_lows(
    data: Union[pd.DataFrame, List[Dict[str, Any]]],
    atr: float = 0.0,
    tolerance_ratio: float = 0.12,
    tolerance_pips: float = 3.0,
    min_touches: int = 2,
    symbol: Optional[str] = None,
) -> List[EqualPoolResult]:
    """
    Cluster near-identical swing highs/lows into EQH/EQL liquidity pools
    using per-pivot causal ATR tolerance (no full-sample mean leak).
    """
    pools: List[EqualPoolResult] = []
    if data is None or len(data) < 2:
        return pools

    pip_size = 0.0001
    if symbol:
        clean = symbol.upper().replace(".M", "").replace("/", "")
        if "JPY" in clean:
            pip_size = 0.01
        elif any(k in clean for k in ("XAU", "GOLD")):
            pip_size = 0.1
        elif any(k in clean for k in ("BTC", "ETH", "US30", "NAS100", "SPX500")):
            pip_size = 1.0
    pip_factor = 1.0 / pip_size
    default_tol = tolerance_pips * pip_size

    if isinstance(data, pd.DataFrame):
        h_arr = data["high"].to_numpy(dtype=np.float64, copy=False)
        l_arr = data["low"].to_numpy(dtype=np.float64, copy=False)
        c_arr = data["close"].to_numpy(dtype=np.float64, copy=False) if "close" in data.columns else h_arr
        hi_idx = np.flatnonzero((h_arr[1:-1] >= h_arr[:-2]) & (h_arr[1:-1] >= h_arr[2:])) + 1
        lo_idx = np.flatnonzero((l_arr[1:-1] <= l_arr[:-2]) & (l_arr[1:-1] <= l_arr[2:])) + 1
        if len(hi_idx) == 0 and len(lo_idx) == 0:
            return pools
        causal_atr = _causal_atr_array(h_arr, l_arr, c_arr, period=14) if atr <= 0 else None
        for label, src_arr, idxs in (("EQH", h_arr, hi_idx), ("EQL", l_arr, lo_idx)):
            if len(idxs) == 0:
                continue
            if atr > 0:
                tols = np.full(len(idxs), atr * tolerance_ratio, dtype=np.float64)
            else:
                assert causal_atr is not None
                atr_vals = causal_atr[idxs]
                tols = np.where(np.isfinite(atr_vals) & (atr_vals > 0), atr_vals * tolerance_ratio, default_tol)
            pools.extend(
                _cluster_equal_levels(
                    prices=src_arr[idxs],
                    tols=tols,
                    times=data.index,
                    label=label,
                    min_touches=min_touches,
                    pip_factor=pip_factor,
                    index_positions=idxs,
                )
            )
        return pools

    tol_scalar = atr * tolerance_ratio if atr > 0 else default_tol
    for kind, label in (("high", "EQH"), ("low", "EQL")):
        group = [s for s in data if kind in s.get("type", "")]
        if not group:
            continue
        prices = np.array([float(s["price"]) for s in group], dtype=np.float64)
        tols = np.full(len(group), tol_scalar, dtype=np.float64)
        times = [str(s.get("time", "")) for s in group]
        pools.extend(_cluster_equal_levels(prices, tols, times, label, min_touches, pip_factor))

    return pools


def detect_smt_divergence(
    asset1_df: pd.DataFrame,
    asset2_df: pd.DataFrame,
    asset1_name: str = "EURUSD",
    asset2_name: str = "DXY",
    lookback: int = 30,
    inverse_correlation: bool = True,
) -> Dict[str, Any]:
    """Detect Smart Money Technique (SMT) Divergence between correlated/inverse pairs."""
    if asset1_df is None or asset2_df is None or len(asset1_df) < 10 or len(asset2_df) < 10:
        return {
            "smt_detected": False,
            "divergence_type": "none",
            "asset1": asset1_name,
            "asset2": asset2_name,
            "details": "Insufficient candle data for SMT divergence analysis",
        }

    df1 = (
        asset1_df.set_index("timestamp")
        if not isinstance(asset1_df.index, pd.DatetimeIndex) and "timestamp" in asset1_df.columns
        else asset1_df
    )
    df2 = (
        asset2_df.set_index("timestamp")
        if not isinstance(asset2_df.index, pd.DatetimeIndex) and "timestamp" in asset2_df.columns
        else asset2_df
    )

    aligned = (
        df1[["high", "low", "close"]]
        .join(df2[["high", "low", "close"]], lsuffix="_a1", rsuffix="_a2", how="inner")
        .sort_index()
    )

    try:
        if len(aligned) >= 20:
            sub = aligned.iloc[-lookback:]
            h1_recent, h1_prior = float(sub["high_a1"].iloc[-10:].max()), float(sub["high_a1"].iloc[:-10].max())
            l1_recent, l1_prior = float(sub["low_a1"].iloc[-10:].min()), float(sub["low_a1"].iloc[:-10].min())
            h2_recent, h2_prior = float(sub["high_a2"].iloc[-10:].max()), float(sub["high_a2"].iloc[:-10].max())
            l2_recent, l2_prior = float(sub["low_a2"].iloc[-10:].min()), float(sub["low_a2"].iloc[:-10].min())
        else:
            sub1 = asset1_df.iloc[-lookback:]
            sub2 = asset2_df.iloc[-lookback:]
            h1_recent, h1_prior = float(sub1["high"].iloc[-10:].max()), float(sub1["high"].iloc[:-10].max())
            l1_recent, l1_prior = float(sub1["low"].iloc[-10:].min()), float(sub1["low"].iloc[:-10].min())
            h2_recent, h2_prior = float(sub2["high"].iloc[-10:].max()), float(sub2["high"].iloc[:-10].max())
            l2_recent, l2_prior = float(sub2["low"].iloc[-10:].min()), float(sub2["low"].iloc[:-10].min())

        smt_detected = False
        div_type = "none"
        details = []

        if inverse_correlation:
            if h2_recent > h2_prior and l1_recent > l1_prior:
                smt_detected, div_type = True, "bullish_smt"
                details.append(
                    f"{asset2_name} made Higher High ({h2_prior:.4f} -> {h2_recent:.4f}) while {asset1_name} refused to make Lower Low ({l1_prior:.4f} -> {l1_recent:.4f}), signaling institutional accumulation in {asset1_name}."
                )
            elif l2_recent < l2_prior and h1_recent < h1_prior:
                smt_detected, div_type = True, "bearish_smt"
                details.append(
                    f"{asset2_name} made Lower Low ({l2_prior:.4f} -> {l2_recent:.4f}) while {asset1_name} refused to make Higher High ({h1_prior:.4f} -> {h1_recent:.4f}), signaling institutional distribution in {asset1_name}."
                )
        else:
            if l1_recent < l1_prior and l2_recent > l2_prior:
                smt_detected, div_type = True, "bullish_smt"
                details.append(
                    f"{asset1_name} made Lower Low while {asset2_name} made Higher Low, indicating bullish SMT divergence."
                )
            elif h1_recent > h1_prior and h2_recent < h2_prior:
                smt_detected, div_type = True, "bearish_smt"
                details.append(
                    f"{asset1_name} made Higher High while {asset2_name} made Lower High, indicating bearish SMT divergence."
                )

        return {
            "smt_detected": smt_detected,
            "divergence_type": div_type,
            "asset1": asset1_name,
            "asset2": asset2_name,
            "inverse_correlation": inverse_correlation,
            "details": "; ".join(details) if details else "No SMT divergence detected across lookback window.",
        }
    except (KeyError, ValueError, TypeError) as exc:
        return {"smt_detected": False, "divergence_type": "none", "error": str(exc)}
