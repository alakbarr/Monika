# ==============================================================================
# File: application/backtest/visual_strategy_compiler.py
# ==============================================================================

"""Visual Rule Builder schema validator, causal indicator engine, and Python exporter (Fase 5)."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from monika.application.backtest.indicator_catalog import (
    CATALOG_BY_ID as _CATALOG_BY_ID,
    INDICATOR_CATALOG as INDICATOR_CATALOG,
    IndicatorSpec as IndicatorSpec,
    list_indicator_catalog as list_indicator_catalog,
    resolve_indicator_series_key as resolve_indicator_series_key,
)
from monika.domain.indicators.classic import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_donchian_channels,
    compute_ichimoku_series,
    compute_keltner_channels,
    compute_macd,
    compute_moving_averages,
    compute_obv,
    compute_rsi,
    compute_stochastic,
    compute_supertrend,
    compute_vwap,
)
from monika.domain.indicators.smc import detect_structure_breaks, find_fvg, find_order_blocks, find_swings

VALID_OPERATORS: tuple[str, ...] = ("<", "<=", ">", ">=", "==", "crosses_above", "crosses_below")


def _collect_requested_indicators(spec_dict: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    requests: list[tuple[str, dict[str, Any]]] = []
    for side_key in ("long_rules", "short_rules"):
        rules = spec_dict.get(side_key)
        if not isinstance(rules, Sequence) or isinstance(rules, (str, bytes)):
            continue
        for rule in rules:
            if not isinstance(rule, Mapping):
                continue
            for branch in ("left", "right"):
                operand = rule.get(branch)
                if isinstance(operand, Mapping) and operand.get("indicator"):
                    ind_id = str(operand["indicator"]).strip().lower()
                    params = dict(operand.get("params") or {}) if isinstance(operand.get("params"), Mapping) else {}
                    requests.append((ind_id, params))
    return requests


def _validate_operand(operand: Any, label: str, *, allow_constant: bool) -> None:
    if not isinstance(operand, Mapping):
        raise ValueError(f"{label} must be an object")
    op_type = str(operand.get("type") or ("indicator" if operand.get("indicator") else "")).lower()
    if allow_constant and op_type == "constant":
        val = operand.get("value")
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{label}.value must be a finite number")
        return
    ind_id = str(operand.get("indicator") or "").strip().lower()
    if ind_id not in _CATALOG_BY_ID:
        raise ValueError(f"{label}.indicator '{ind_id}' is not in supported catalog")
    spec = _CATALOG_BY_ID[ind_id]
    params = operand.get("params") or {}
    if not isinstance(params, Mapping):
        raise ValueError(f"{label}.params must be an object")
    for p_name, meta in spec.params.items():
        if p_name not in params:
            continue
        raw_val = params[p_name]
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(f"{label}.params.{p_name} must be numeric")
        f_val = float(raw_val)
        if not math.isfinite(f_val) or f_val < float(meta["min"]) or f_val > float(meta["max"]):
            raise ValueError(f"{label}.params.{p_name}={raw_val} out of bounds [{meta['min']}, {meta['max']}]")


def validate_visual_rules(spec_dict: Mapping[str, Any]) -> tuple[bool, str]:
    """Validate visual strategy rule JSON against supported indicators, bounds, and risk parameters."""
    if not isinstance(spec_dict, Mapping):
        return False, "Visual rules must be a JSON object"

    long_rules = spec_dict.get("long_rules") or []
    short_rules = spec_dict.get("short_rules") or []
    if not isinstance(long_rules, list) or not isinstance(short_rules, list):
        return False, "long_rules and short_rules must be lists"
    if len(long_rules) == 0 and len(short_rules) == 0:
        return False, "At least one long or short entry condition rule is required"

    entry_logic = str(spec_dict.get("entry_logic") or "ALL").upper()
    if entry_logic not in ("ALL", "ANY"):
        return False, f"entry_logic must be 'ALL' or 'ANY', got {entry_logic!r}"

    for side_name, rules in (("long_rules", long_rules), ("short_rules", short_rules)):
        for idx, rule in enumerate(rules):
            if not isinstance(rule, Mapping):
                return False, f"{side_name}[{idx}] must be an object"
            op = str(rule.get("op") or "").strip()
            if op not in VALID_OPERATORS:
                return False, f"{side_name}[{idx}].op '{op}' must be one of {VALID_OPERATORS}"
            try:
                _validate_operand(rule.get("left"), f"{side_name}[{idx}].left", allow_constant=False)
                _validate_operand(rule.get("right"), f"{side_name}[{idx}].right", allow_constant=True)
            except ValueError as exc:
                return False, str(exc)

    risk = spec_dict.get("risk") or {}
    if not isinstance(risk, Mapping):
        return False, "risk config must be an object"
    sl_mode = str(risk.get("sl_mode") or "atr").lower()
    if sl_mode not in ("atr", "pct"):
        return False, "risk.sl_mode must be 'atr' or 'pct'"
    if sl_mode == "atr":
        sl_mult = float(risk.get("sl_atr_mult", 1.5))
        tp_mult = float(risk.get("tp_atr_mult", 3.0))
        if sl_mult <= 0 or tp_mult <= 0:
            return False, "sl_atr_mult and tp_atr_mult must be > 0"
    else:
        sl_pct = float(risk.get("sl_pct", 1.0))
        tp_pct = float(risk.get("tp_pct", 2.0))
        if sl_pct <= 0 or tp_pct <= 0:
            return False, "sl_pct and tp_pct must be > 0"
    risk_pct = float(risk.get("risk_per_trade_pct", 1.0))
    if risk_pct <= 0 or risk_pct > 10.0:
        return False, "risk_per_trade_pct must be in (0, 10.0]"

    return True, ""


def _col_series(df: pd.DataFrame, name: str) -> pd.Series:
    return pd.Series(np.asarray(df[name], dtype=float), index=df.index, dtype=float)


def _series_to_nullable_list(values: Sequence[float] | pd.Series | np.ndarray) -> list[float | None]:
    arr = np.asarray(values, dtype=float)
    out: list[float | None] = []
    for x in arr:
        out.append(round(float(x), 6) if math.isfinite(float(x)) else None)
    return out


def _as_utc_dt(value: Any) -> datetime:
    if isinstance(value, pd.Timestamp):
        dt = value.to_pydatetime()
    elif isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _resolve_htf_rule(timeframe: str) -> str:
    tf = str(timeframe or "H1").strip().upper()
    return {
        "M1": "4h",
        "M5": "4h",
        "M15": "4h",
        "M30": "4h",
        "H1": "4h",
        "H4": "1D",
        "D1": "1W",
        "W1": "1W",
    }.get(tf, "4h")


def _compute_causal_htf_series(
    df: pd.DataFrame,
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    timeframe: str,
) -> dict[str, list[float | None]]:
    n = len(df)
    empty_out: dict[str, list[float | None]] = {
        "htf_ema_50": [None] * n,
        "htf_ema_200": [None] * n,
        "htf_adx_14": [None] * n,
        "htf_atr_14": [None] * n,
    }
    try:
        dt_index = pd.to_datetime(df.index, utc=True)
    except ValueError, TypeError:
        return empty_out

    htf_rule = _resolve_htf_rule(timeframe)
    ohlc = pd.DataFrame(
        {
            "open": open_.to_numpy(dtype=float),
            "high": high.to_numpy(dtype=float),
            "low": low.to_numpy(dtype=float),
            "close": close.to_numpy(dtype=float),
        },
        index=dt_index,
    )
    htf_df = (
        ohlc.resample(htf_rule, label="right", closed="left")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
    )
    if not isinstance(htf_df, pd.DataFrame) or htf_df.empty:
        return empty_out

    htf_high = _col_series(htf_df, "high")
    htf_low = _col_series(htf_df, "low")
    htf_close = _col_series(htf_df, "close")
    htf_mas = compute_moving_averages(htf_close, sma_periods=(), ema_periods=(50, 200))
    htf_adx, _, _ = compute_adx(htf_high, htf_low, htf_close, period=14)
    htf_atr = compute_atr(htf_high, htf_low, htf_close, period=14)

    return {
        "htf_ema_50": _series_to_nullable_list(htf_mas["EMA_50"].reindex(dt_index, method="ffill")),
        "htf_ema_200": _series_to_nullable_list(htf_mas["EMA_200"].reindex(dt_index, method="ffill")),
        "htf_adx_14": _series_to_nullable_list(htf_adx.reindex(dt_index, method="ffill")),
        "htf_atr_14": _series_to_nullable_list(htf_atr.reindex(dt_index, method="ffill")),
    }


def compute_causal_indicator_matrix(
    df: pd.DataFrame,
    *,
    symbol: str = "XAUUSD",
    timeframe: str = "H1",
    spec_dict: Mapping[str, Any] | None = None,
) -> dict[str, list[float | None]]:
    """Compute strictly causal OHLCV, technical indicator, and SMC series for strategy evaluation."""
    if df is None or df.empty:
        return {}

    close = _col_series(df, "close")
    high = _col_series(df, "high")
    low = _col_series(df, "low")
    open_ = _col_series(df, "open")
    volume = _col_series(df, "volume") if "volume" in df.columns else pd.Series(0.0, index=df.index, dtype=float)
    n = len(df)

    from monika.core.native._ffi_loader import index_to_local_day_codes_i64, index_to_utc_ns_i64
    from monika.core.native.rust_bridge import (
        BUNDLE_FLAG_EXTENDED,
        BUNDLE_FLAG_OBV,
        compute_canonical_bundle_f64,
        smc_rasterize_active_masks_i64,
    )

    day_codes = index_to_local_day_codes_i64(df.index)
    bundle = compute_canonical_bundle_f64(
        open_.to_numpy(dtype=np.float64, copy=False),
        high.to_numpy(dtype=np.float64, copy=False),
        low.to_numpy(dtype=np.float64, copy=False),
        close.to_numpy(dtype=np.float64, copy=False),
        volume.to_numpy(dtype=np.float64, copy=False),
        day_codes=day_codes,
        sma_periods=(20, 50, 200),
        ema_periods=(9, 21, 50, 200),
        flags=BUNDLE_FLAG_OBV | BUNDLE_FLAG_EXTENDED,
    )

    if bundle is not None:

        def _arr_to_nullable(a: np.ndarray) -> list[float | None]:
            return [float(x) if math.isfinite(x) else None for x in a]

        series_map: dict[str, list[float | None]] = {
            "open": _series_to_nullable_list(open_),
            "high": _series_to_nullable_list(high),
            "low": _series_to_nullable_list(low),
            "close": _series_to_nullable_list(close),
            "volume": _series_to_nullable_list(volume),
            "atr_14": _arr_to_nullable(bundle["atr"]),
            "rsi_14": _arr_to_nullable(bundle["rsi"]),
            "vwap": _arr_to_nullable(bundle["vwap"]),
            "obv": _arr_to_nullable(bundle["obv"]),
            "sma_20": _arr_to_nullable(bundle["sma_20"]),
            "sma_50": _arr_to_nullable(bundle["sma_50"]),
            "sma_200": _arr_to_nullable(bundle["sma_200"]),
            "ema_9": _arr_to_nullable(bundle["ema_9"]),
            "ema_21": _arr_to_nullable(bundle["ema_21"]),
            "ema_50": _arr_to_nullable(bundle["ema_50"]),
            "ema_200": _arr_to_nullable(bundle["ema_200"]),
            "macd_12_26_9": _arr_to_nullable(bundle["macd"]),
            "macd_signal_12_26_9": _arr_to_nullable(bundle["macd_signal"]),
            "macd_hist_12_26_9": _arr_to_nullable(bundle["macd_hist"]),
            "bb_upper_20_2.0": _arr_to_nullable(bundle["bb_upper"]),
            "bb_middle_20_2.0": _arr_to_nullable(bundle["bb_middle"]),
            "bb_lower_20_2.0": _arr_to_nullable(bundle["bb_lower"]),
            "bb_pct_b_20_2.0": _arr_to_nullable(bundle["bb_pct_b"]),
            "adx_14": _arr_to_nullable(bundle["adx"]),
            "plus_di_14": _arr_to_nullable(bundle["plus_di"]),
            "minus_di_14": _arr_to_nullable(bundle["minus_di"]),
            "stoch_k_14_3": _arr_to_nullable(bundle["stoch_k"]),
            "stoch_d_14_3": _arr_to_nullable(bundle["stoch_d"]),
            "supertrend_10_3.0": _arr_to_nullable(bundle["supertrend"]),
            "supertrend_dir_10_3.0": _arr_to_nullable(bundle["supertrend_dir"]),
            "donchian_upper_20": _arr_to_nullable(bundle["donchian_upper"]),
            "donchian_lower_20": _arr_to_nullable(bundle["donchian_lower"]),
            "keltner_upper_20_2.0": _arr_to_nullable(bundle["keltner_upper"]),
            "keltner_lower_20_2.0": _arr_to_nullable(bundle["keltner_lower"]),
            "ichimoku_tenkan": _arr_to_nullable(bundle["ichimoku_tenkan"]),
            "ichimoku_kijun": _arr_to_nullable(bundle["ichimoku_kijun"]),
        }
    else:
        series_map = {
            "open": _series_to_nullable_list(open_),
            "high": _series_to_nullable_list(high),
            "low": _series_to_nullable_list(low),
            "close": _series_to_nullable_list(close),
            "volume": _series_to_nullable_list(volume),
            "atr_14": _series_to_nullable_list(compute_atr(high, low, close, period=14)),
            "rsi_14": _series_to_nullable_list(compute_rsi(close, period=14)),
            "vwap": _series_to_nullable_list(compute_vwap(high, low, close, volume)),
            "obv": _series_to_nullable_list(compute_obv(close, volume)),
        }

        mas = compute_moving_averages(close, sma_periods=(20, 50, 200), ema_periods=(9, 21, 50, 200))
        for k, ser in mas.items():
            series_map[k.lower()] = _series_to_nullable_list(ser)

        macd_l, macd_s, macd_h = compute_macd(close, fast=12, slow=26, signal=9)
        series_map["macd_12_26_9"] = _series_to_nullable_list(macd_l)
        series_map["macd_signal_12_26_9"] = _series_to_nullable_list(macd_s)
        series_map["macd_hist_12_26_9"] = _series_to_nullable_list(macd_h)

        bb_u, bb_m, bb_l, bb_pb, _ = compute_bollinger_bands(close, period=20, std_dev=2.0)
        series_map["bb_upper_20_2.0"] = _series_to_nullable_list(bb_u)
        series_map["bb_middle_20_2.0"] = _series_to_nullable_list(bb_m)
        series_map["bb_lower_20_2.0"] = _series_to_nullable_list(bb_l)
        series_map["bb_pct_b_20_2.0"] = _series_to_nullable_list(bb_pb)

        adx_s, pdi_s, ndi_s = compute_adx(high, low, close, period=14)
        series_map["adx_14"] = _series_to_nullable_list(adx_s)
        series_map["plus_di_14"] = _series_to_nullable_list(pdi_s)
        series_map["minus_di_14"] = _series_to_nullable_list(ndi_s)

        sk, sd = compute_stochastic(high, low, close, k_period=14, d_period=3)
        series_map["stoch_k_14_3"] = _series_to_nullable_list(sk)
        series_map["stoch_d_14_3"] = _series_to_nullable_list(sd)

        st_lvl, st_dir = compute_supertrend(high, low, close, period=10, multiplier=3.0)
        series_map["supertrend_10_3.0"] = _series_to_nullable_list(st_lvl)
        series_map["supertrend_dir_10_3.0"] = _series_to_nullable_list(st_dir)

        d_u, _, d_l = compute_donchian_channels(high, low, close, window=20)
        series_map["donchian_upper_20"] = _series_to_nullable_list(d_u)
        series_map["donchian_lower_20"] = _series_to_nullable_list(d_l)

        k_u, _, k_l = compute_keltner_channels(high, low, close, window=20, window_atr=10, multiplier=2.0)
        series_map["keltner_upper_20_2.0"] = _series_to_nullable_list(k_u)
        series_map["keltner_lower_20_2.0"] = _series_to_nullable_list(k_l)

        ichi = compute_ichimoku_series(high, low, close)
        series_map["ichimoku_tenkan"] = _series_to_nullable_list(ichi["tenkan_sen"])
        series_map["ichimoku_kijun"] = _series_to_nullable_list(ichi["kijun_sen"])
    series_map.update(_compute_causal_htf_series(df, open_, high, low, close, timeframe))

    # Custom parameterized requests from visual rules
    if spec_dict:
        for ind_id, params in _collect_requested_indicators(spec_dict):
            key = resolve_indicator_series_key(ind_id, params)
            if key in series_map:
                continue
            if ind_id == "sma":
                p = int(params.get("period", 20))
                res = compute_moving_averages(close, sma_periods=(p,), ema_periods=())
                series_map[key] = _series_to_nullable_list(res[f"SMA_{p}"])
            elif ind_id == "ema":
                p = int(params.get("period", 21))
                res = compute_moving_averages(close, sma_periods=(), ema_periods=(p,))
                series_map[key] = _series_to_nullable_list(res[f"EMA_{p}"])
            elif ind_id == "rsi":
                p = int(params.get("period", 14))
                series_map[key] = _series_to_nullable_list(compute_rsi(close, period=p))
            elif ind_id == "atr":
                p = int(params.get("period", 14))
                series_map[key] = _series_to_nullable_list(compute_atr(high, low, close, period=p))
            elif ind_id in ("adx", "plus_di", "minus_di"):
                p = int(params.get("period", 14))
                a, pd_s, nd_s = compute_adx(high, low, close, period=p)
                series_map[f"adx_{p}"] = _series_to_nullable_list(a)
                series_map[f"plus_di_{p}"] = _series_to_nullable_list(pd_s)
                series_map[f"minus_di_{p}"] = _series_to_nullable_list(nd_s)
            elif ind_id in ("macd", "macd_signal", "macd_hist"):
                fast = int(params.get("fast", 12))
                slow = int(params.get("slow", 26))
                sig = int(params.get("signal", 9))
                ml, ms, mh = compute_macd(close, fast=fast, slow=slow, signal=sig)
                series_map[f"macd_{fast}_{slow}_{sig}"] = _series_to_nullable_list(ml)
                series_map[f"macd_signal_{fast}_{slow}_{sig}"] = _series_to_nullable_list(ms)
                series_map[f"macd_hist_{fast}_{slow}_{sig}"] = _series_to_nullable_list(mh)
            elif ind_id in ("stoch_k", "stoch_d"):
                kp = int(params.get("k_period", 14))
                dp = int(params.get("d_period", 3))
                s_k, s_d = compute_stochastic(high, low, close, k_period=kp, d_period=dp)
                series_map[f"stoch_k_{kp}_{dp}"] = _series_to_nullable_list(s_k)
                series_map[f"stoch_d_{kp}_{dp}"] = _series_to_nullable_list(s_d)
            elif ind_id in ("bb_upper", "bb_middle", "bb_lower", "bb_pct_b"):
                p = int(params.get("period", 20))
                sd = round(float(params.get("std_dev", 2.0)), 1)
                u, m, l, pb, _ = compute_bollinger_bands(close, period=p, std_dev=sd)
                series_map[f"bb_upper_{p}_{sd}"] = _series_to_nullable_list(u)
                series_map[f"bb_middle_{p}_{sd}"] = _series_to_nullable_list(m)
                series_map[f"bb_lower_{p}_{sd}"] = _series_to_nullable_list(l)
                series_map[f"bb_pct_b_{p}_{sd}"] = _series_to_nullable_list(pb)
            elif ind_id in ("supertrend", "supertrend_dir"):
                p = int(params.get("period", 10))
                mult = round(float(params.get("multiplier", 3.0)), 1)
                lvl, d_s = compute_supertrend(high, low, close, period=p, multiplier=mult)
                series_map[f"supertrend_{p}_{mult}"] = _series_to_nullable_list(lvl)
                series_map[f"supertrend_dir_{p}_{mult}"] = _series_to_nullable_list(d_s)
            elif ind_id in ("donchian_upper", "donchian_lower"):
                win = int(params.get("window", 20))
                du, _, dl = compute_donchian_channels(high, low, close, window=win)
                series_map[f"donchian_upper_{win}"] = _series_to_nullable_list(du)
                series_map[f"donchian_lower_{win}"] = _series_to_nullable_list(dl)
            else:  # keltner_upper / keltner_lower
                win = int(params.get("window", 20))
                mult = round(float(params.get("multiplier", 2.0)), 1)
                ku, _, kl = compute_keltner_channels(high, low, close, window=win, window_atr=10, multiplier=mult)
                series_map[f"keltner_upper_{win}_{mult}"] = _series_to_nullable_list(ku)
                series_map[f"keltner_lower_{win}_{mult}"] = _series_to_nullable_list(kl)

    # Strictly causal SMC active binary series (O((N+M) log N) Rust rasterizer with Python fallback)
    bar_ts_ns = index_to_utc_ns_i64(df.index)
    fvgs = find_fvg(df, symbol, timeframe)
    obs = find_order_blocks(df, symbol, timeframe)
    sh, sl = find_swings(df, swing_window=5)
    breaks = detect_structure_breaks(df, sh, sl, symbol, timeframe)

    def _dt_to_ns(dt: Any) -> int:
        return int(pd.Timestamp(_as_utc_dt(dt)).as_unit("ns").value)

    fvg_st = np.array([_dt_to_ns(f.formed_at) for f in fvgs], dtype=np.int64)
    fvg_en = np.array(
        [_dt_to_ns(f.filled_at) if f.filled_at is not None else np.iinfo(np.int64).max for f in fvgs],
        dtype=np.int64,
    )
    fvg_dr = np.array([1 if f.direction == "bullish" else 2 for f in fvgs], dtype=np.uint8)
    fvg_masks = smc_rasterize_active_masks_i64(bar_ts_ns, fvg_st, fvg_dr, end_ts_ns=fvg_en)

    ob_st = np.array([_dt_to_ns(o.confirmed_at or o.formed_at) for o in obs], dtype=np.int64)
    ob_en = np.array(
        [_dt_to_ns(o.mitigated_at) if o.mitigated_at is not None else np.iinfo(np.int64).max for o in obs],
        dtype=np.int64,
    )
    ob_dr = np.array([1 if o.direction == "bullish" else 2 for o in obs], dtype=np.uint8)
    ob_masks = smc_rasterize_active_masks_i64(bar_ts_ns, ob_st, ob_dr, end_ts_ns=ob_en)

    bos_items = [b for b in breaks if b.type != "ChoCH"]
    choch_items = [b for b in breaks if b.type == "ChoCH"]
    bos_masks = smc_rasterize_active_masks_i64(
        bar_ts_ns,
        np.array([_dt_to_ns(b.formed_at) for b in bos_items], dtype=np.int64),
        np.array([1 if b.direction == "bullish" else 2 for b in bos_items], dtype=np.uint8),
        start_bar_lag=5,
        fixed_pulse_bars=5,
    )
    choch_masks = smc_rasterize_active_masks_i64(
        bar_ts_ns,
        np.array([_dt_to_ns(b.formed_at) for b in choch_items], dtype=np.int64),
        np.array([1 if b.direction == "bullish" else 2 for b in choch_items], dtype=np.uint8),
        start_bar_lag=5,
        fixed_pulse_bars=5,
    )

    if fvg_masks is not None and ob_masks is not None and bos_masks is not None and choch_masks is not None:
        series_map["smc_bullish_fvg"] = fvg_masks[0].tolist()
        series_map["smc_bearish_fvg"] = fvg_masks[1].tolist()
        series_map["smc_bullish_ob"] = ob_masks[0].tolist()
        series_map["smc_bearish_ob"] = ob_masks[1].tolist()
        series_map["smc_bullish_bos"] = bos_masks[0].tolist()
        series_map["smc_bearish_bos"] = bos_masks[1].tolist()
        series_map["smc_bullish_choch"] = choch_masks[0].tolist()
        series_map["smc_bearish_choch"] = choch_masks[1].tolist()
        return series_map

    ts_list = [_as_utc_dt(t) for t in df.index]

    bull_fvg: list[float | None] = [0.0] * n
    bear_fvg: list[float | None] = [0.0] * n
    for fvg in fvgs:
        f_at = _as_utc_dt(fvg.formed_at)
        end_at = _as_utc_dt(fvg.filled_at) if fvg.filled_at is not None else None
        for idx, ts in enumerate(ts_list):
            if ts >= f_at and (end_at is None or ts < end_at):
                if fvg.direction == "bullish":
                    bull_fvg[idx] = 1.0
                else:
                    bear_fvg[idx] = 1.0

    bull_ob: list[float | None] = [0.0] * n
    bear_ob: list[float | None] = [0.0] * n
    for ob in obs:
        c_at = _as_utc_dt(ob.confirmed_at or ob.formed_at)
        m_at = _as_utc_dt(ob.mitigated_at) if ob.mitigated_at is not None else None
        for idx, ts in enumerate(ts_list):
            if ts >= c_at and (m_at is None or ts < m_at):
                if ob.direction == "bullish":
                    bull_ob[idx] = 1.0
                else:
                    bear_ob[idx] = 1.0

    bull_bos: list[float | None] = [0.0] * n
    bear_bos: list[float | None] = [0.0] * n
    bull_choch: list[float | None] = [0.0] * n
    bear_choch: list[float | None] = [0.0] * n
    for brk in breaks:
        b_at = _as_utc_dt(brk.formed_at)
        # Causal lag +5 bars avoids future fractal confirmation leak
        first_idx = next((i for i, ts in enumerate(ts_list) if ts >= b_at), n) + 5
        for idx in range(first_idx, min(n, first_idx + 5)):
            if brk.type == "ChoCH":
                if brk.direction == "bullish":
                    bull_choch[idx] = 1.0
                else:
                    bear_choch[idx] = 1.0
            else:
                if brk.direction == "bullish":
                    bull_bos[idx] = 1.0
                else:
                    bear_bos[idx] = 1.0

    series_map["smc_bullish_fvg"] = bull_fvg
    series_map["smc_bearish_fvg"] = bear_fvg
    series_map["smc_bullish_ob"] = bull_ob
    series_map["smc_bearish_ob"] = bear_ob
    series_map["smc_bullish_bos"] = bull_bos
    series_map["smc_bearish_bos"] = bear_bos
    series_map["smc_bullish_choch"] = bull_choch
    series_map["smc_bearish_choch"] = bear_choch

    return series_map


def _eval_rule(rule: Mapping[str, Any], series_map: Mapping[str, list[float | None]], idx: int) -> bool:
    left_spec = rule["left"]
    right_spec = rule["right"]
    left_key = resolve_indicator_series_key(left_spec["indicator"], left_spec.get("params"))
    left_arr = series_map.get(left_key)
    if left_arr is None or idx >= len(left_arr):
        return False
    lv_raw = left_arr[idx]
    if lv_raw is None:
        return False
    lv = float(lv_raw)

    op = str(rule["op"])
    is_const = str(right_spec.get("type") or "").lower() == "constant"
    if is_const:
        rv = float(right_spec["value"])
        rv_prev = rv
    else:
        right_key = resolve_indicator_series_key(right_spec["indicator"], right_spec.get("params"))
        right_arr = series_map.get(right_key)
        if right_arr is None or idx >= len(right_arr):
            return False
        rv_raw = right_arr[idx]
        if rv_raw is None:
            return False
        rv = float(rv_raw)
        rv_prev_raw = right_arr[idx - 1] if idx >= 1 else None
        rv_prev = float(rv_prev_raw) if rv_prev_raw is not None else float("nan")

    if op == "<":
        return lv < rv
    if op == "<=":
        return lv <= rv
    if op == ">":
        return lv > rv
    if op == ">=":
        return lv >= rv
    if op == "==":
        return abs(lv - rv) <= 1e-6

    if idx < 1 or not math.isfinite(rv_prev):
        return False
    lv_prev_raw = left_arr[idx - 1]
    if lv_prev_raw is None:
        return False
    lv_prev = float(lv_prev_raw)
    if op == "crosses_above":
        return lv_prev <= rv_prev and lv > rv
    return lv_prev >= rv_prev and lv < rv


def evaluate_visual_signals(
    df: pd.DataFrame,
    spec_dict: Mapping[str, Any],
    *,
    symbol: str = "XAUUSD",
    timeframe: str = "H1",
    start_index: int = 20,
    series_map: Mapping[str, list[float | None]] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate validated visual rules causally across bars `[start_index .. len(df)-1]`."""
    ok, err = validate_visual_rules(spec_dict)
    if not ok:
        raise ValueError(f"Invalid visual strategy specification: {err}")

    resolved_map = series_map or compute_causal_indicator_matrix(
        df, symbol=symbol, timeframe=timeframe, spec_dict=spec_dict
    )
    long_rules = list(spec_dict.get("long_rules") or [])
    short_rules = list(spec_dict.get("short_rules") or [])
    entry_logic = str(spec_dict.get("entry_logic") or "ALL").upper()
    comb_fn = all if entry_logic == "ALL" else any

    risk = spec_dict.get("risk") or {}
    cooldown = max(0, int(risk.get("cooldown_bars", 1)))
    last_sig_bar = -9999
    signals: list[dict[str, Any]] = []

    n = len(df)
    for idx in range(max(1, start_index), n):
        if idx - last_sig_bar <= cooldown:
            continue
        long_hit = bool(long_rules) and comb_fn(_eval_rule(r, resolved_map, idx) for r in long_rules)
        short_hit = bool(short_rules) and comb_fn(_eval_rule(r, resolved_map, idx) for r in short_rules)
        if long_hit and not short_hit:
            signals.append(
                {
                    "bar_index": idx,
                    "direction": "buy",
                    "stop_loss": None,
                    "take_profit": None,
                    "confidence": 0.72,
                    "rationale": "Visual long rules satisfied",
                }
            )
            last_sig_bar = idx
        elif short_hit and not long_hit:
            signals.append(
                {
                    "bar_index": idx,
                    "direction": "sell",
                    "stop_loss": None,
                    "take_profit": None,
                    "confidence": 0.72,
                    "rationale": "Visual short rules satisfied",
                }
            )
            last_sig_bar = idx

    return signals


def _rule_to_python_expr(rule: Mapping[str, Any]) -> str:
    left_key = resolve_indicator_series_key(rule["left"]["indicator"], rule["left"].get("params"))
    op = str(rule["op"])
    right_spec = rule["right"]
    is_const = str(right_spec.get("type") or "").lower() == "constant"
    r_expr = (
        repr(float(right_spec["value"]))
        if is_const
        else f"val({resolve_indicator_series_key(right_spec['indicator'], right_spec.get('params'))!r}, -1)"
    )
    r_prev = (
        repr(float(right_spec["value"]))
        if is_const
        else f"val({resolve_indicator_series_key(right_spec['indicator'], right_spec.get('params'))!r}, -2)"
    )
    l_cur = f"val({left_key!r}, -1)"
    l_prev = f"val({left_key!r}, -2)"

    if op in ("<", "<=", ">", ">="):
        return f"({l_cur} is not None and {r_expr} is not None and {l_cur} {op} {r_expr})"
    if op == "==":
        return f"({l_cur} is not None and {r_expr} is not None and abs({l_cur} - {r_expr}) <= 1e-6)"
    if op == "crosses_above":
        return f"({l_prev} is not None and {l_cur} is not None and {r_prev} is not None and {r_expr} is not None and {l_prev} <= {r_prev} and {l_cur} > {r_expr})"
    return f"({l_prev} is not None and {l_cur} is not None and {r_prev} is not None and {r_expr} is not None and {l_prev} >= {r_prev} and {l_cur} < {r_expr})"


def compile_to_python(spec_dict: Mapping[str, Any]) -> str:
    """Compile validated visual strategy specification into sandbox-compliant Python code."""
    ok, err = validate_visual_rules(spec_dict)
    if not ok:
        raise ValueError(f"Cannot export invalid visual strategy: {err}")

    comb = " and " if str(spec_dict.get("entry_logic") or "ALL").upper() == "ALL" else " or "
    long_exprs = [_rule_to_python_expr(r) for r in (spec_dict.get("long_rules") or [])]
    short_exprs = [_rule_to_python_expr(r) for r in (spec_dict.get("short_rules") or [])]
    long_cond = comb.join(long_exprs) if long_exprs else "False"
    short_cond = comb.join(short_exprs) if short_exprs else "False"

    risk = spec_dict.get("risk") or {}
    sl_mode = str(risk.get("sl_mode") or "atr").lower()
    sl_mult = float(risk.get("sl_atr_mult", 1.5))
    tp_mult = float(risk.get("tp_atr_mult", 3.0))
    sl_pct = float(risk.get("sl_pct", 1.0))
    tp_pct = float(risk.get("tp_pct", 2.0))

    lines = [
        "def evaluate(bars, indicators):",
        "    if len(bars) < 2:",
        "        return None",
        "    def val(key, offset):",
        "        seq = indicators.get(key)",
        "        if seq is None or len(seq) < abs(offset):",
        "            return None",
        "        return seq[offset]",
        "",
        f"    long_hit = {long_cond}",
        f"    short_hit = {short_cond}",
        "    if long_hit == short_hit:",
        "        return None",
        "    close_px = bars[-1]['close']",
        "    atr_val = val('atr_14', -1)",
    ]
    if sl_mode == "atr":
        lines.extend(
            [
                "    if atr_val is None or atr_val <= 0:",
                "        return None",
                f"    sl_dist = atr_val * {sl_mult}",
                f"    tp_dist = atr_val * {tp_mult}",
            ]
        )
    else:
        lines.extend(
            [
                f"    sl_dist = close_px * ({sl_pct} / 100.0)",
                f"    tp_dist = close_px * ({tp_pct} / 100.0)",
            ]
        )
    lines.extend(
        [
            "    if long_hit:",
            "        return {'direction': 'buy', 'stop_loss': close_px - sl_dist, 'take_profit': close_px + tp_dist, 'confidence': 0.72, 'rationale': 'Compiled visual long setup'}",
            "    return {'direction': 'sell', 'stop_loss': close_px + sl_dist, 'take_profit': close_px - tp_dist, 'confidence': 0.72, 'rationale': 'Compiled visual short setup'}",
        ]
    )
    return "\n".join(lines) + "\n"


__all__ = [
    "INDICATOR_CATALOG",
    "VALID_OPERATORS",
    "compile_to_python",
    "compute_causal_indicator_matrix",
    "evaluate_visual_signals",
    "list_indicator_catalog",
    "resolve_indicator_series_key",
    "validate_visual_rules",
]
