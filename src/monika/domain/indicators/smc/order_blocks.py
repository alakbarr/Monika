# ==============================================================================
# File: indicators/smc/order_blocks.py
# ==============================================================================

"""Causal Order Blocks, Breaker Blocks, and OB-FVG Spatial Confluence."""

from __future__ import annotations

import bisect
import logging
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from monika.domain.indicators.smc.models import (
    BreakerBlockResult,
    OrderBlockData,
    _causal_atr_array,
    _search_ts,
    _slice_after_timestamp,
    _to_utc_datetime,
)

logger = logging.getLogger(__name__)


def find_order_blocks(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    existing_obs: Optional[Sequence[Any]] = None,
) -> list[OrderBlockData]:
    """
    Detect order blocks using per-bar causal rolling ATR impulse qualification
    (zero look-ahead from future bars) and 50% penetration mitigation.
    """
    bullish_obs: list[OrderBlockData] = []
    bearish_obs: list[OrderBlockData] = []
    existing_unmitigated_keys: set[tuple[str, Any]] = set()

    if existing_obs:
        for item in existing_obs:
            ob_data = OrderBlockData(
                symbol=symbol,
                timeframe=timeframe,
                direction=str(item.direction),
                price_high=float(item.price_high),
                price_low=float(item.price_low),
                formed_at=item.formed_at,
                mitigated_at=item.mitigated_at,
            )
            if ob_data.mitigated_at is None:
                existing_unmitigated_keys.add((ob_data.direction, ob_data.formed_at))
            if ob_data.direction == "bullish":
                bullish_obs.append(ob_data)
            else:
                bearish_obs.append(ob_data)

    n = len(df)
    if n < 10:
        return bullish_obs + bearish_obs

    opens = np.asarray(df["open"], dtype=float)
    highs = np.asarray(df["high"], dtype=float)
    lows = np.asarray(df["low"], dtype=float)
    closes = np.asarray(df["close"], dtype=float)
    timestamps = [t.to_pydatetime() if hasattr(t, "to_pydatetime") else t for t in df.index]

    atr_arr = _causal_atr_array(highs, lows, closes, period=14)
    if len(atr_arr) != n or not np.any(atr_arr > 0.0):
        return bullish_obs + bearish_obs

    max_ob_per_side = 3
    new_bullish: list[OrderBlockData] = []
    new_bearish: list[OrderBlockData] = []

    from monika.core.native.rust_bridge import find_order_blocks_f64

    rust_ob = find_order_blocks_f64(opens, highs, lows, closes, atr_arr)
    if rust_ob is not None:
        ob_indices, ob_directions, ob_p_high, ob_p_low, ob_confirmed, ob_mitigated = rust_ob
        for k in range(len(ob_indices)):
            form_idx = int(ob_indices[k])
            dir_str = "bullish" if ob_directions[k] == 1 else "bearish"
            conf_idx = int(ob_confirmed[k])
            mit_idx = int(ob_mitigated[k])

            ob_item = OrderBlockData(
                symbol=symbol,
                timeframe=timeframe,
                direction=dir_str,
                price_high=float(ob_p_high[k]),
                price_low=float(ob_p_low[k]),
                formed_at=timestamps[form_idx],
                confirmed_at=timestamps[conf_idx],
                mitigated_at=timestamps[mit_idx] if mit_idx >= 0 else None,
            )
            if dir_str == "bullish":
                new_bullish.append(ob_item)
            else:
                new_bearish.append(ob_item)
    else:
        for i in range(2, n - 5):
            atr_i = float(atr_arr[i])
            if not np.isfinite(atr_i) or atr_i <= 0.0:
                continue
            c_open, c_close, c_high, c_low = opens[i], closes[i], highs[i], lows[i]
            impulse_end = min(i + 5, n - 1)

            if c_close < c_open:
                body_size = c_open - c_close
                impulse_move = float(highs[i + 1 : impulse_end + 1].max() - c_high)
                if impulse_move > max(body_size * 2.0, atr_i * 1.5):
                    confirm_idx = min(i + 10, n - 1)
                    if float(lows[i + 1 : confirm_idx + 1].min()) > c_low:
                        new_bullish.append(
                            OrderBlockData(
                                symbol=symbol,
                                timeframe=timeframe,
                                direction="bullish",
                                price_high=float(c_high),
                                price_low=float(c_low),
                                formed_at=timestamps[i],
                                confirmed_at=timestamps[confirm_idx],
                            )
                        )
            elif c_close > c_open:
                body_size = c_close - c_open
                impulse_move = float(c_low - lows[i + 1 : impulse_end + 1].min())
                if impulse_move > max(body_size * 2.0, atr_i * 1.5):
                    confirm_idx = min(i + 10, n - 1)
                    if float(highs[i + 1 : confirm_idx + 1].max()) < c_high:
                        new_bearish.append(
                            OrderBlockData(
                                symbol=symbol,
                                timeframe=timeframe,
                                direction="bearish",
                                price_high=float(c_high),
                                price_low=float(c_low),
                                formed_at=timestamps[i],
                                confirmed_at=timestamps[confirm_idx],
                            )
                        )

    bullish_obs += new_bullish
    bearish_obs += new_bearish
    all_obs = bullish_obs + bearish_obs

    for ob in all_obs:
        idx = _search_ts(timestamps, ob.formed_at, side="right")
        if idx < n:
            ob_mid = (ob.price_high + ob.price_low) / 2.0
            if ob.direction == "bullish":
                hits = np.flatnonzero(lows[idx:] <= ob_mid)
                if len(hits) > 0:
                    ob.mitigated_at = timestamps[idx + int(hits[0])]
            elif ob.direction == "bearish":
                hits = np.flatnonzero(highs[idx:] >= ob_mid)
                if len(hits) > 0:
                    ob.mitigated_at = timestamps[idx + int(hits[0])]

    unmitigated_bullish = [
        ob for ob in sorted(bullish_obs, key=lambda x: x.formed_at, reverse=True) if ob.mitigated_at is None
    ][:max_ob_per_side]
    unmitigated_bearish = [
        ob for ob in sorted(bearish_obs, key=lambda x: x.formed_at, reverse=True) if ob.mitigated_at is None
    ][:max_ob_per_side]

    mitigated = [ob for ob in all_obs if ob.mitigated_at is not None]
    newly_mitigated_existing = [ob for ob in mitigated if (ob.direction, ob.formed_at) in existing_unmitigated_keys]
    seen_mit_ids = {id(ob) for ob in newly_mitigated_existing}
    recent_mitigated = newly_mitigated_existing + [ob for ob in mitigated[-4:] if id(ob) not in seen_mit_ids]
    return unmitigated_bullish + unmitigated_bearish + recent_mitigated


def detect_breaker_blocks(
    df: pd.DataFrame, order_blocks: List[Any], swings: Optional[List[Dict[str, Any]]] = None
) -> List[BreakerBlockResult]:
    """
    Identify violated Order Blocks that flipped polarity (Breaker vs Mitigation Block)
    strictly using post-formation bars and pre-break causal swings.
    """
    breakers: List[BreakerBlockResult] = []
    if df is None or df.empty or not order_blocks:
        return breakers

    highs_arr = df["high"].to_numpy(dtype=np.float64, copy=False)
    lows_arr = df["low"].to_numpy(dtype=np.float64, copy=False)
    closes_all = df["close"].to_numpy(dtype=np.float64, copy=False)
    last_close = float(closes_all[-1])
    highs_tail5_max = float(np.max(highs_arr[-5:]))
    lows_tail5_min = float(np.min(lows_arr[-5:]))

    has_dt_index = isinstance(df.index, pd.DatetimeIndex)
    can_bisect = has_dt_index and bool(df.index.is_monotonic_increasing) and not df.index.hasnans
    idx_dts: list[Any] = (
        [ts.to_pydatetime() for ts in pd.to_datetime(df.index, utc=True)]
        if can_bisect
        else [_to_utc_datetime(x) for x in df.index]
    )

    low_swings: list[tuple[Optional[Any], float]] = []
    high_swings: list[tuple[Optional[Any], float]] = []
    if swings is None:
        if len(df) >= 5:
            h_wins = sliding_window_view(highs_arr, 5).max(axis=1)
            l_wins = sliding_window_view(lows_arr, 5).min(axis=1)
            h_idx = np.flatnonzero(highs_arr[2:-2] == h_wins) + 2
            l_idx = np.flatnonzero(lows_arr[2:-2] == l_wins) + 2
            high_swings = [(idx_dts[int(pos)], float(highs_arr[int(pos)])) for pos in h_idx]
            low_swings = [(idx_dts[int(pos)], float(lows_arr[int(pos)])) for pos in l_idx]
    else:
        for s in swings:
            kind = str(s.get("type", ""))
            s_ts = _to_utc_datetime(s.get("time") or s.get("timestamp") or s.get("formed_at"))
            price = float(s["price"])
            if "low" in kind:
                low_swings.append((s_ts, price))
            elif "high" in kind:
                high_swings.append((s_ts, price))

    ob_meta: list[tuple[str, float, float, int, int]] = []
    for ob in order_blocks:
        ob_type = str(
            getattr(ob, "type", "")
            or getattr(ob, "direction", "")
            or (ob.get("type") or ob.get("direction") if isinstance(ob, dict) else "")
            or ""
        )
        price_low = float(
            getattr(ob, "price_low", 0.0) or (ob.get("price_low", 0.0) if isinstance(ob, dict) else 0.0) or 0.0
        )
        price_high = float(
            getattr(ob, "price_high", 0.0) or (ob.get("price_high", 0.0) if isinstance(ob, dict) else 0.0) or 0.0
        )
        ob_time = str(
            getattr(ob, "time", "")
            or getattr(ob, "formed_at", "")
            or getattr(ob, "timestamp", "")
            or (ob.get("time") or ob.get("formed_at") or ob.get("timestamp", "") if isinstance(ob, dict) else "")
            or ""
        )
        if not price_low or not price_high:
            continue
        if not ob_time:
            start_pos = 0
        elif can_bisect:
            ob_dt = _to_utc_datetime(ob_time)
            if ob_dt is None:
                continue
            start_pos = bisect.bisect_right(idx_dts, ob_dt)
        else:
            df_after_ob = _slice_after_timestamp(df, ob_time)
            if df_after_ob.empty:
                continue
            start_pos = len(df) - len(df_after_ob)
        if start_pos >= len(closes_all):
            continue
        is_bull = "bull" in ob_type.lower()
        is_bear = (not is_bull) and ("bear" in ob_type.lower())
        if not is_bull and not is_bear:
            continue
        ob_meta.append((ob_time, price_low, price_high, start_pos, 1 if is_bull else 2))

    if ob_meta:
        from monika.core.native._ffi_loader import index_to_utc_ns_i64
        from monika.core.native.rust_bridge import detect_breaker_blocks_f64

        i64_min = int(np.iinfo(np.int64).min)
        if has_dt_index and not df.index.hasnans:
            bar_ts_ns = index_to_utc_ns_i64(df.index)
        else:
            bar_ts_ns = np.array(
                [i64_min if d is None else int(pd.Timestamp(d).as_unit("ns").value) for d in idx_dts],
                dtype=np.int64,
            )
        ls_ts_ns = np.array(
            [i64_min if d is None else int(pd.Timestamp(d).as_unit("ns").value) for d, _ in low_swings],
            dtype=np.int64,
        )
        ls_prices = np.array([p for _, p in low_swings], dtype=np.float64)
        hs_ts_ns = np.array(
            [i64_min if d is None else int(pd.Timestamp(d).as_unit("ns").value) for d, _ in high_swings],
            dtype=np.int64,
        )
        hs_prices = np.array([p for _, p in high_swings], dtype=np.float64)
        sp_arr = np.array([m[3] for m in ob_meta], dtype=np.uintp)
        dr_arr = np.array([m[4] for m in ob_meta], dtype=np.uint8)
        oh_arr = np.array([m[2] for m in ob_meta], dtype=np.float64)
        ol_arr = np.array([m[1] for m in ob_meta], dtype=np.float64)
        rust_res = detect_breaker_blocks_f64(
            highs_arr,
            lows_arr,
            closes_all,
            bar_ts_ns,
            sp_arr,
            dr_arr,
            oh_arr,
            ol_arr,
            low_swing_ts_ns=ls_ts_ns,
            low_swing_prices=ls_prices,
            high_swing_ts_ns=hs_ts_ns,
            high_swing_prices=hs_prices,
        )
        if rust_res is not None:
            o_idx, o_brk, o_dir, o_ret, o_swp = rust_res
            for j in range(len(o_idx)):
                ob_time, price_low, price_high, _, _ = ob_meta[int(o_idx[j])]
                swept = bool(o_swp[j])
                retested = bool(o_ret[j])
                new_dir = int(o_dir[j])
                breakers.append(
                    BreakerBlockResult(
                        breaker_detected=True,
                        block_type="BREAKER_BLOCK" if swept else "MITIGATION_BLOCK",
                        direction="BEARISH_RESISTANCE" if new_dir == 2 else "BULLISH_SUPPORT",
                        price_low=round(price_low, 5),
                        price_high=round(price_high, 5),
                        original_ob_time=ob_time,
                        broken_at=str(df.index[int(o_brk[j])]),
                        retested=retested,
                        liquidity_swept=swept,
                        strength=(1.3 if swept else 1.0) * (1.2 if retested else 1.0),
                    )
                )
            return breakers

    for ob_time, price_low, price_high, start_pos, ob_dir in ob_meta:
        close_arr = closes_all[start_pos:]
        is_bull = ob_dir == 1

        hits = np.flatnonzero(close_arr < price_low) if is_bull else np.flatnonzero(close_arr > price_high)
        if len(hits) == 0:
            continue

        first_broken_idx = start_pos + int(hits[0])
        broken_time = str(df.index[first_broken_idx])
        broken_dt = idx_dts[first_broken_idx]
        retested = (
            bool(highs_tail5_max >= price_low and last_close <= price_high)
            if is_bull
            else bool(lows_tail5_min <= price_high and last_close >= price_low)
        )

        swept = False
        src_swings = low_swings if is_bull else high_swings
        if src_swings:
            causal_vals = [p for s_dt, p in src_swings if s_dt is None or broken_dt is None or s_dt <= broken_dt]
            if len(causal_vals) >= 2:
                swept = (causal_vals[-1] < causal_vals[-2]) if is_bull else (causal_vals[-1] > causal_vals[-2])

        b_type = "BREAKER_BLOCK" if swept else "MITIGATION_BLOCK"
        breakers.append(
            BreakerBlockResult(
                breaker_detected=True,
                block_type=b_type,
                direction="BEARISH_RESISTANCE" if is_bull else "BULLISH_SUPPORT",
                price_low=round(price_low, 5),
                price_high=round(price_high, 5),
                original_ob_time=ob_time,
                broken_at=broken_time,
                retested=retested,
                liquidity_swept=swept,
                strength=(1.3 if swept else 1.0) * (1.2 if retested else 1.0),
            )
        )

    return breakers


def compute_ob_fvg_confluence(*args: Any, **kwargs: Any) -> Any:
    """
    Compute spatial geometric overlap between Order Blocks and Fair Value Gaps.
    Supports both scalar 4-arg mode and list mode.
    """
    if len(args) == 4 or ("ob_high" in kwargs and "ob_low" in kwargs):
        ob_high = float(args[0] if len(args) > 0 else kwargs.get("ob_high", 0.0))
        ob_low = float(args[1] if len(args) > 1 else kwargs.get("ob_low", 0.0))
        fvg_high = float(args[2] if len(args) > 2 else kwargs.get("fvg_high", 0.0))
        fvg_low = float(args[3] if len(args) > 3 else kwargs.get("fvg_low", 0.0))

        ob_range = max(ob_high - ob_low, 1e-6)
        overlap_low = max(ob_low, fvg_low)
        overlap_high = min(ob_high, fvg_high)

        if overlap_low < overlap_high:
            overlap_pct = round(min(100.0, ((overlap_high - overlap_low) / ob_range) * 100.0), 2)
            return {
                "confluent": True,
                "overlap_pct": overlap_pct,
                "confluent_zone": [round(overlap_low, 5), round(overlap_high, 5)],
            }
        return {"confluent": False, "overlap_pct": 0.0, "confluent_zone": None}

    obs = args[0] if len(args) > 0 else kwargs.get("obs", [])
    fvgs = args[1] if len(args) > 1 else kwargs.get("fvgs", [])
    if not obs or not fvgs:
        return obs

    for ob in obs:
        ob_low = getattr(ob, "price_low", 0.0) or (ob.get("price_low", 0.0) if isinstance(ob, dict) else 0.0)
        ob_high = getattr(ob, "price_high", 0.0) or (ob.get("price_high", 0.0) if isinstance(ob, dict) else 0.0)
        ob_range = max(ob_high - ob_low, 1e-6)

        for fvg in fvgs:
            fvg_low = getattr(fvg, "gap_low", 0.0) or (fvg.get("gap_low", 0.0) if isinstance(fvg, dict) else 0.0)
            fvg_high = getattr(fvg, "gap_high", 0.0) or (fvg.get("gap_high", 0.0) if isinstance(fvg, dict) else 0.0)
            overlap_low = max(ob_low, fvg_low)
            overlap_high = min(ob_high, fvg_high)

            if overlap_low < overlap_high:
                overlap_pct = min(1.0, (overlap_high - overlap_low) / ob_range)
                if isinstance(ob, dict):
                    ob["has_confluent_fvg"] = True
                    ob["confluent_fvg_overlap_pct"] = round(overlap_pct, 3)
                    ob["confluent_fvg_zone"] = [round(overlap_low, 5), round(overlap_high, 5)]
                else:
                    setattr(ob, "has_confluent_fvg", True)
                    setattr(ob, "confluent_fvg_overlap_pct", round(overlap_pct, 3))
                    setattr(ob, "confluent_fvg_zone", [round(overlap_low, 5), round(overlap_high, 5)])

    return obs
