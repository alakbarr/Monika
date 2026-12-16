"""Causal Signal-Strength-Reversal (SSR), Intermarket Divergence, & Bracket Telemetry Engine.

Pure application calculator computing zero-look-ahead multi-timeframe Z-Score/RSI(2)/IBS
exhaustion, DXY exhaustion & polarity, G10 cross-currency relative strength, rolling
cross-asset decoupling correlations, 4-quadrant yield-curve regimes, structural runway,
Anti-Falling-Knife protection, factual quantitative checks (no verdict hints), and V6/V7
bracket geometry using native/Polars indicators in ``monika.domain.indicators.classic``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import math
from typing import Any

import numpy as np
import pandas as pd

from monika.application.analysis.calculators.invariant_calculator import extract_price_precision
from monika.domain.entities.payload_contracts import StructuralRunwayMetrics
from monika.domain.indicators.classic import compute_atr, compute_rsi
from monika.domain.market.instrument_identity import canonical_symbol

_Z20_WINDOW = 20
_CURVE_FLAT_THRESHOLD_BPS = 2.0
_DECOUPLED_CORR_ABS_MAX = 0.25


def _to_finite_float(value: object) -> float | None:
    """Coerce numeric scalar inputs to a finite float, rejecting booleans and NaN/Inf."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        out = float(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            out = float(stripped)
        except ValueError:
            return None
    else:
        return None
    return out if math.isfinite(out) else None


def _bar_sort_key(item: tuple[int, Mapping[str, Any]]) -> tuple[float, int]:
    idx, bar = item
    raw_ts = bar.get("timestamp")
    if raw_ts is None:
        raw_ts = bar.get("time")
    if raw_ts is None:
        raw_ts = bar.get("date")
    if isinstance(raw_ts, datetime):
        return (raw_ts.timestamp(), idx)
    if isinstance(raw_ts, str):
        cleaned = raw_ts.strip().replace("Z", "+00:00")
        try:
            return (datetime.fromisoformat(cleaned).timestamp(), idx)
        except ValueError:
            return (float(idx), idx)
    num_ts = _to_finite_float(raw_ts)
    if num_ts is not None:
        return (num_ts, idx)
    return (float(idx), idx)


def coerce_ohlcv_bar_rows(rows: Sequence[Any]) -> list[dict[str, Any]]:
    """Normalize OHLCV rows from either dicts or ORM PriceOHLCV objects chronologically."""
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, Mapping):
            out.append(dict(row))
            continue
        close_v = getattr(row, "close", None)
        if close_v is not None:
            out.append(
                {
                    "timestamp": getattr(row, "timestamp", None) or getattr(row, "time", None),
                    "open": getattr(row, "open", None),
                    "high": getattr(row, "high", None),
                    "low": getattr(row, "low", None),
                    "close": close_v,
                    "volume": getattr(row, "volume", 0.0),
                }
            )
    return [bar for _, bar in sorted(enumerate(out), key=_bar_sort_key)]


def _extract_clean_ohlc(
    bars: Sequence[Mapping[str, Any]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Sort chronologically and validate finite positive OHLC rows."""
    if not bars:
        return None
    ordered = [bar for _, bar in sorted(enumerate(bars), key=_bar_sort_key)]
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    for bar in ordered:
        c = _to_finite_float(bar.get("close"))
        if c is None or c <= 0.0:
            continue
        h = _to_finite_float(bar.get("high"))
        l = _to_finite_float(bar.get("low"))
        o = _to_finite_float(bar.get("open"))
        high_v = h if (h is not None and h > 0.0) else c
        low_v = l if (l is not None and l > 0.0) else c
        open_v = o if (o is not None and o > 0.0) else c
        if high_v < low_v:
            continue
        opens.append(open_v)
        highs.append(high_v)
        lows.append(low_v)
        closes.append(c)
    if not closes:
        return None
    return (
        np.asarray(opens, dtype=np.float64),
        np.asarray(highs, dtype=np.float64),
        np.asarray(lows, dtype=np.float64),
        np.asarray(closes, dtype=np.float64),
    )


def _safe_last_rsi(close_s: pd.Series, period: int) -> float:
    series = compute_rsi(close_s, period=period)
    raw = float(series.iloc[-1])
    return round(max(0.0, min(100.0, raw)), 4)


def _count_consecutive_direction(closes: np.ndarray, *, bearish: bool) -> int:
    count = 0
    for idx in range(len(closes) - 1, 0, -1):
        diff = float(closes[idx] - closes[idx - 1])
        if (diff < 0.0) if bearish else (diff > 0.0):
            count += 1
        else:
            break
    return count


def compute_timeframe_ssr_metrics(
    bars: Sequence[Mapping[str, Any]],
    *,
    min_bars: int = _Z20_WINDOW,
) -> dict[str, Any]:
    """Compute strictly causal SSR exhaustion metrics on completed OHLC bars.

    Fails closed (``valid=False``) when valid bar history is shorter than ``max(20, min_bars)``.
    """
    eff_min = max(_Z20_WINDOW, int(min_bars))
    extracted = _extract_clean_ohlc(bars)
    if extracted is None or len(extracted[3]) < eff_min:
        return {
            "valid": False,
            "n_bars": 0 if extracted is None else len(extracted[3]),
            "close": None,
            "z20": None,
            "rsi2": None,
            "rsi14": None,
            "atr14": None,
            "ibs": None,
            "bar_body_atr": None,
            "consecutive_bear_bars": 0,
            "consecutive_bull_bars": 0,
        }

    opens, highs, lows, closes = extracted
    high_s = pd.Series(highs)
    low_s = pd.Series(lows)
    close_s = pd.Series(closes)

    rsi2 = _safe_last_rsi(close_s, period=2)
    rsi14 = _safe_last_rsi(close_s, period=14)
    atr_series = compute_atr(high_s, low_s, close_s, period=14)
    atr_raw = float(atr_series.iloc[-1])
    atr14 = round(atr_raw, 6) if (math.isfinite(atr_raw) and atr_raw > 0.0) else None

    window20 = closes[-_Z20_WINDOW:]
    mean20 = float(np.mean(window20))
    std20 = float(np.std(window20, ddof=0))
    last_close = float(closes[-1])
    z20 = round((last_close - mean20) / std20, 4) if std20 > 1e-12 else 0.0

    last_high = float(highs[-1])
    last_low = float(lows[-1])
    last_open = float(opens[-1])
    span = last_high - last_low
    ibs = round((last_close - last_low) / span, 4) if span > 1e-12 else 0.5
    body_atr = round((last_close - last_open) / atr14, 4) if (atr14 is not None and atr14 > 1e-12) else None

    return {
        "valid": True,
        "n_bars": len(closes),
        "close": last_close,
        "z20": z20,
        "rsi2": rsi2,
        "rsi14": rsi14,
        "atr14": atr14,
        "ibs": ibs,
        "bar_body_atr": body_atr,
        "consecutive_bear_bars": _count_consecutive_direction(closes, bearish=True),
        "consecutive_bull_bars": _count_consecutive_direction(closes, bearish=False),
    }


def compute_dxy_regime_metrics(dxy_bars: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute causal DXY exhaustion & polarity state on closed bars."""
    ssr = compute_timeframe_ssr_metrics(dxy_bars, min_bars=_Z20_WINDOW)
    if not ssr["valid"]:
        return {
            "valid": False,
            "dxy_rsi2": None,
            "dxy_z20": None,
            "dxy_roc5_pct": None,
            "usd_polarity": "UNKNOWN",
        }
    extracted = _extract_clean_ohlc(dxy_bars)
    assert extracted is not None
    closes = extracted[3]
    roc5_pct = round(((float(closes[-1]) - float(closes[-6])) / float(closes[-6])) * 100.0, 4)
    rsi2 = float(ssr["rsi2"])
    z20 = float(ssr["z20"])

    if rsi2 >= 80.0 or z20 >= 1.5:
        polarity = "USD_STRONG_OVERBOUGHT"
    elif rsi2 <= 20.0 or z20 <= -1.5:
        polarity = "USD_WEAK_OVERSOLD"
    elif z20 >= 0.5:
        polarity = "USD_STRONG"
    elif z20 <= -0.5:
        polarity = "USD_WEAK"
    else:
        polarity = "NEUTRAL"

    return {
        "valid": True,
        "dxy_rsi2": rsi2,
        "dxy_z20": z20,
        "dxy_roc5_pct": roc5_pct,
        "usd_polarity": polarity,
    }


def compute_cross_currency_relative_strength(
    pair_bars_map: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """Compute synthetic relative currency strength across G10 FX + Gold pairs."""
    buckets: dict[str, list[float]] = {}
    pairs_used = 0
    for raw_sym, bars in pair_bars_map.items():
        sym = canonical_symbol(raw_sym)
        if len(sym) != 6 or not sym.isalpha():
            continue
        extracted = _extract_clean_ohlc(bars)
        if extracted is None or len(extracted[3]) < _Z20_WINDOW:
            continue
        closes = extracted[3]
        roc5 = ((float(closes[-1]) - float(closes[-6])) / float(closes[-6])) * 100.0
        roc20 = ((float(closes[-1]) - float(closes[-20])) / float(closes[-20])) * 100.0
        score = 0.6 * roc5 + 0.4 * roc20
        base, quote = sym[:3], sym[3:6]
        buckets.setdefault(base, []).append(score)
        buckets.setdefault(quote, []).append(-score)
        pairs_used += 1

    if not buckets:
        return {"scores": {}, "strongest": None, "weakest": None, "pairs_used": 0}

    scores = {ccy: round(sum(vals) / len(vals), 4) for ccy, vals in sorted(buckets.items())}
    strongest = max(scores, key=lambda c: scores[c])
    weakest = min(scores, key=lambda c: scores[c])
    return {
        "scores": scores,
        "strongest": strongest,
        "weakest": weakest,
        "pairs_used": pairs_used,
    }


def _series_changes(
    series: Sequence[float],
    *,
    pct_returns: bool,
) -> np.ndarray | None:
    vals = [_to_finite_float(v) for v in series]
    if any(v is None for v in vals) or len(vals) < 6:
        return None
    arr = np.asarray([float(v) for v in vals if v is not None], dtype=np.float64)
    if pct_returns:
        prev = arr[:-1]
        if np.any(prev <= 0.0):
            return None
        return (arr[1:] - prev) / prev
    return np.diff(arr)


def _rolling_pearson(
    asset_chg: np.ndarray | None,
    factor_chg: np.ndarray | None,
    *,
    window: int,
) -> float | None:
    if asset_chg is None or factor_chg is None:
        return None
    n = min(len(asset_chg), len(factor_chg), window)
    a = asset_chg[-n:]
    b = factor_chg[-n:]
    if float(np.std(a)) <= 1e-12 or float(np.std(b)) <= 1e-12:
        return None
    corr = float(np.corrcoef(a, b)[0, 1])
    return round(max(-1.0, min(1.0, corr)), 4)


def compute_macro_decoupling_metrics(
    asset_closes: Sequence[float],
    *,
    dxy_closes: Sequence[float] | None = None,
    real_10y_series: Sequence[float] | None = None,
    window: int = _Z20_WINDOW,
) -> dict[str, Any]:
    """Measure rolling empirical correlation vs DXY & US 10Y Real Yield for decoupling detection."""
    eff_win = max(5, int(window))
    asset_ret = _series_changes(asset_closes, pct_returns=True)
    dxy_ret = _series_changes(dxy_closes, pct_returns=True) if dxy_closes is not None else None
    real_chg = _series_changes(real_10y_series, pct_returns=False) if real_10y_series is not None else None

    corr_dxy = _rolling_pearson(asset_ret, dxy_ret, window=eff_win)
    corr_real = _rolling_pearson(asset_ret, real_chg, window=eff_win)
    decoupled_dxy = corr_dxy is not None and abs(corr_dxy) < _DECOUPLED_CORR_ABS_MAX
    decoupled_real = corr_real is not None and abs(corr_real) < _DECOUPLED_CORR_ABS_MAX

    notes: list[str] = []
    if corr_dxy is not None:
        notes.append(f"corr_dxy={corr_dxy:+.2f}" + (" (DECOUPLED)" if decoupled_dxy else ""))
    if corr_real is not None:
        notes.append(f"corr_real10y={corr_real:+.2f}" + (" (DECOUPLED)" if decoupled_real else ""))

    return {
        "corr_dxy_20d": corr_dxy,
        "corr_us10y_real_20d": corr_real,
        "decoupled_from_dxy": decoupled_dxy,
        "decoupled_from_real_yield": decoupled_real,
        "decoupling_summary": " | ".join(notes) if notes else "INSUFFICIENT_HISTORY",
    }


def classify_true_yield_curve_regime(yield_points: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Classify the 2Y/10Y Treasury curve across all 4 textbook steepener/flattener quadrants."""
    valid_pts: list[tuple[float, float]] = []
    for pt in yield_points:
        y2 = _to_finite_float(pt.get("two_year") if pt.get("two_year") is not None else pt.get("y2"))
        y10 = _to_finite_float(pt.get("ten_year") if pt.get("ten_year") is not None else pt.get("y10"))
        if y2 is not None and y10 is not None:
            valid_pts.append((y2, y10))

    if len(valid_pts) < 2:
        return {
            "regime": "UNKNOWN",
            "latest_spread_bps": None,
            "delta_spread_bps": None,
            "delta_2y_bps": None,
            "delta_10y_bps": None,
            "is_inverted": False,
        }

    oldest_y2, oldest_y10 = valid_pts[0]
    latest_y2, latest_y10 = valid_pts[-1]
    spread_bps = round((latest_y10 - latest_y2) * 100.0, 2)
    delta_2y_bps = round((latest_y2 - oldest_y2) * 100.0, 2)
    delta_10y_bps = round((latest_y10 - oldest_y10) * 100.0, 2)
    delta_spread_bps = round(delta_10y_bps - delta_2y_bps, 2)
    net_rate_move = delta_10y_bps + delta_2y_bps

    if delta_spread_bps > _CURVE_FLAT_THRESHOLD_BPS:
        regime = "BULL_STEEPENER" if net_rate_move < 0.0 else "BEAR_STEEPENER"
    elif delta_spread_bps < -_CURVE_FLAT_THRESHOLD_BPS:
        regime = "BULL_FLATTENER" if net_rate_move < 0.0 else "BEAR_FLATTENER"
    else:
        regime = "FLAT_STABLE"

    return {
        "regime": regime,
        "latest_spread_bps": spread_bps,
        "delta_spread_bps": delta_spread_bps,
        "delta_2y_bps": delta_2y_bps,
        "delta_10y_bps": delta_10y_bps,
        "is_inverted": spread_bps < 0.0,
    }


_ZONE_LEVEL_KEYS: tuple[str, ...] = (
    "price",
    "level",
    "price_high",
    "price_low",
    "gap_high",
    "gap_low",
    "zone_high",
    "zone_low",
    "high",
    "low",
)


def _extract_zone_levels(zones: Sequence[Any]) -> list[float]:
    levels: list[float] = []
    for item in zones:
        scalar = _to_finite_float(item)
        if scalar is not None and scalar > 0.0:
            levels.append(scalar)
            continue
        is_map = isinstance(item, Mapping)
        for key in _ZONE_LEVEL_KEYS:
            raw_v = item.get(key) if is_map else getattr(item, key, None)
            v = _to_finite_float(raw_v)
            if v is not None and v > 0.0:
                levels.append(v)
    return levels


def _finite_atr_multiple(distance: float, atr_f: float) -> float | None:
    """Convert a price distance into ATR multiples, failing closed on float overflow."""
    ratio = distance / atr_f
    return round(ratio, 3) if math.isfinite(ratio) else None


def compute_structural_runway_atr(
    current_price: float,
    atr: float,
    *,
    sr_zones: Sequence[Any] = (),
    smc_zones: Sequence[Any] = (),
) -> StructuralRunwayMetrics:
    """Measure distance in ATR multiples to nearest opposing structural support & resistance."""
    px = _to_finite_float(current_price)
    atr_f = _to_finite_float(atr)
    if px is None or px <= 0.0 or atr_f is None or atr_f <= 0.0:
        return {"runway_up_atr": None, "runway_dn_atr": None}

    min_clearance = 0.05 * atr_f
    levels = _extract_zone_levels(sr_zones) + _extract_zone_levels(smc_zones)
    above = [lvl for lvl in levels if lvl > px + min_clearance]
    below = [lvl for lvl in levels if lvl < px - min_clearance]

    runway_up = _finite_atr_multiple(min(above) - px, atr_f) if above else None
    runway_dn = _finite_atr_multiple(px - max(below), atr_f) if below else None
    return {"runway_up_atr": runway_up, "runway_dn_atr": runway_dn}


def evaluate_anti_falling_knife_guard(
    *,
    h4_ssr: Mapping[str, Any],
    h1_ssr: Mapping[str, Any],
    d1_ssr: Mapping[str, Any] | None = None,
    macro_crisis_veto: bool = False,
) -> dict[str, Any]:
    """Fail-closed structural guard blocking counter-trend catches into cascading crashes/spikes."""
    blocked: list[str] = []
    reasons: list[str] = []

    if macro_crisis_veto:
        blocked.append("BUY")
        reasons.append("MACRO_CRISIS_VETO_ACTIVE")

    d1_valid = isinstance(d1_ssr, Mapping) and bool(d1_ssr.get("valid"))
    if d1_valid and d1_ssr is not None:
        d1_z20 = float(d1_ssr["z20"])
        d1_ibs = float(d1_ssr["ibs"])
        d1_body = _to_finite_float(d1_ssr.get("bar_body_atr")) or 0.0
        h1_ibs = _to_finite_float(h1_ssr.get("ibs"))
        h1_body = _to_finite_float(h1_ssr.get("bar_body_atr")) or 0.0
        h4_z20 = _to_finite_float(h4_ssr.get("z20")) or 0.0

        if (
            d1_z20 <= -2.2
            and d1_ibs <= 0.25
            and d1_body <= -1.5
            and h1_ibs is not None
            and h1_ibs < 0.25
            and h1_body < -1.0
        ):
            if "BUY" not in blocked:
                blocked.append("BUY")
            reasons.append(f"FALLING_KNIFE_LONG_BLOCKED(d1_z20={d1_z20:.2f}, d1_ibs={d1_ibs:.2f}, h1_ibs={h1_ibs:.2f})")

        if (
            d1_z20 >= 2.2
            and d1_ibs >= 0.75
            and d1_body >= 1.5
            and h1_ibs is not None
            and h1_ibs > 0.75
            and h1_body > 1.0
            and h4_z20 >= 1.5
        ):
            blocked.append("SELL")
            reasons.append(
                f"PARABOLIC_BLOWOFF_SHORT_BLOCKED(d1_z20={d1_z20:.2f}, d1_ibs={d1_ibs:.2f}, h1_ibs={h1_ibs:.2f})"
            )

    severity = "EXTREME" if len(blocked) > 0 and macro_crisis_veto else ("ELEVATED" if blocked else "NONE")
    return {
        "buy_clear": "BUY" not in blocked,
        "sell_clear": "SELL" not in blocked,
        "blocked_directions": blocked,
        "reasons": reasons,
        "knife_severity": severity,
    }


def compute_quantitative_checks(
    *,
    h4_ssr: Mapping[str, Any],
    h1_ssr: Mapping[str, Any],
    dxy_regime: Mapping[str, Any] | None = None,
    runway: Mapping[str, Any] | None = None,
    knife_guard: Mapping[str, Any] | None = None,
    symbol_is_usd_base: bool = False,
    symbol_is_usd_quote: bool = True,
) -> dict[str, Any]:
    """Compute strictly factual quantitative physics checks with ZERO verdict hints."""
    h4_valid = bool(h4_ssr.get("valid"))
    h1_valid = bool(h1_ssr.get("valid"))
    h4_z20 = _to_finite_float(h4_ssr.get("z20")) if h4_valid else None
    h4_rsi2 = _to_finite_float(h4_ssr.get("rsi2")) if h4_valid else None
    h1_z20 = _to_finite_float(h1_ssr.get("z20")) if h1_valid else None
    h1_rsi2 = _to_finite_float(h1_ssr.get("rsi2")) if h1_valid else None

    h4_oversold = h4_z20 is not None and h4_rsi2 is not None and h4_z20 <= -1.25 and h4_rsi2 <= 18.0
    h4_overbought = h4_z20 is not None and h4_rsi2 is not None and h4_z20 >= 1.25 and h4_rsi2 >= 82.0
    h1_sync_buy = h4_oversold and h1_z20 is not None and h1_rsi2 is not None and h1_z20 <= -0.8 and h1_rsi2 <= 25.0
    h1_sync_sell = h4_overbought and h1_z20 is not None and h1_rsi2 is not None and h1_z20 >= 0.8 and h1_rsi2 >= 75.0

    usd_pol = str((dxy_regime or {}).get("usd_polarity") or "UNKNOWN")
    if symbol_is_usd_quote and not symbol_is_usd_base:
        dxy_tailwind_buy = usd_pol != "USD_STRONG"
        dxy_tailwind_sell = usd_pol != "USD_WEAK"
    elif symbol_is_usd_base and not symbol_is_usd_quote:
        dxy_tailwind_buy = usd_pol != "USD_WEAK"
        dxy_tailwind_sell = usd_pol != "USD_STRONG"
    else:
        dxy_tailwind_buy = True
        dxy_tailwind_sell = True

    up_atr = _to_finite_float((runway or {}).get("runway_up_atr"))
    dn_atr = _to_finite_float((runway or {}).get("runway_dn_atr"))
    runway_up_ok = up_atr is None or up_atr >= 1.25
    runway_dn_ok = dn_atr is None or dn_atr >= 1.25

    buy_knife_clear = bool((knife_guard or {"buy_clear": True}).get("buy_clear", True))
    sell_knife_clear = bool((knife_guard or {"sell_clear": True}).get("sell_clear", True))

    return {
        "h4_z20_oversold": h4_oversold,
        "h4_z20_overbought": h4_overbought,
        "h1_flush_sync_buy": h1_sync_buy,
        "h1_flush_sync_sell": h1_sync_sell,
        "dxy_polarity": usd_pol,
        "dxy_allows_long": dxy_tailwind_buy,
        "dxy_allows_short": dxy_tailwind_sell,
        "runway_up_atr": up_atr,
        "runway_dn_atr": dn_atr,
        "runway_up_sufficient": runway_up_ok,
        "runway_dn_sufficient": runway_dn_ok,
        "anti_falling_knife_buy_clear": buy_knife_clear,
        "anti_falling_knife_sell_clear": sell_knife_clear,
    }


def build_v6_bracket_options(
    symbol: str,
    current_price: float,
    atr: float,
    *,
    sl_atr_mult: float = 1.50,
    tp1_atr_mult: float = 1.00,
    tp2_atr_mult: float = 2.25,
    partial_tp1_fraction: float = 0.60,
) -> dict[str, Any]:
    """Construct fail-closed ATR-normalized V6/V7 brackets with TP1 partial & TP2 runner."""
    px = _to_finite_float(current_price)
    atr_f = _to_finite_float(atr)
    if px is None or px <= 0.0 or atr_f is None or atr_f <= 0.0:
        return {"valid": False, "error": "invalid_price_or_atr"}
    if (
        not math.isfinite(sl_atr_mult)
        or not math.isfinite(tp1_atr_mult)
        or not math.isfinite(tp2_atr_mult)
        or sl_atr_mult <= 0.0
        or tp1_atr_mult <= 0.0
        or tp2_atr_mult <= tp1_atr_mult
    ):
        raise ValueError("Bracket ATR multipliers must satisfy sl > 0 and tp2 > tp1 > 0")
    if not math.isfinite(partial_tp1_fraction) or partial_tp1_fraction <= 0.0 or partial_tp1_fraction >= 1.0:
        raise ValueError("partial_tp1_fraction must lie strictly within (0, 1)")

    prec = extract_price_precision(symbol)
    sl_dist = atr_f * sl_atr_mult
    tp1_dist = atr_f * tp1_atr_mult
    tp2_dist = atr_f * tp2_atr_mult
    rr_raw = tp2_atr_mult / sl_atr_mult
    if not (
        math.isfinite(sl_dist)
        and math.isfinite(tp1_dist)
        and math.isfinite(tp2_dist)
        and math.isfinite(px + sl_dist)
        and math.isfinite(px + tp2_dist)
        and math.isfinite(rr_raw)
        and sl_dist > 0.0
        and tp1_dist > 0.0
        and tp2_dist > tp1_dist
        and rr_raw > 0.0
    ):
        return {"valid": False, "error": "nonfinite_or_overflow_bracket"}

    entry_q = round(px, prec)
    long_sl = round(px - sl_dist, prec)
    long_tp1 = round(px + tp1_dist, prec)
    long_tp2 = round(px + tp2_dist, prec)
    short_sl = round(px + sl_dist, prec)
    short_tp1 = round(px - tp1_dist, prec)
    short_tp2 = round(px - tp2_dist, prec)
    rr_runner = round(rr_raw, 4)
    if (
        not (0.0 < long_sl < entry_q < long_tp1 < long_tp2)
        or not (0.0 < short_tp2 < short_tp1 < entry_q < short_sl)
        or rr_runner <= 0.0
    ):
        return {"valid": False, "error": "degenerate_bracket_after_rounding"}

    return {
        "valid": True,
        "symbol": canonical_symbol(symbol),
        "price_precision": prec,
        "partial_tp1_fraction": partial_tp1_fraction,
        "long_option_v7": {
            "direction": "buy",
            "entry": entry_q,
            "stop_loss": long_sl,
            "tp1_partial": long_tp1,
            "tp2_runner": long_tp2,
            "sl_atr_mult": sl_atr_mult,
            "tp1_atr_mult": tp1_atr_mult,
            "tp2_atr_mult": tp2_atr_mult,
            "rr_runner": rr_runner,
        },
        "short_option_v7": {
            "direction": "sell",
            "entry": entry_q,
            "stop_loss": short_sl,
            "tp1_partial": short_tp1,
            "tp2_runner": short_tp2,
            "sl_atr_mult": sl_atr_mult,
            "tp1_atr_mult": tp1_atr_mult,
            "tp2_atr_mult": tp2_atr_mult,
            "rr_runner": rr_runner,
        },
    }


__all__ = [
    "build_v6_bracket_options",
    "classify_true_yield_curve_regime",
    "coerce_ohlcv_bar_rows",
    "compute_cross_currency_relative_strength",
    "compute_dxy_regime_metrics",
    "compute_macro_decoupling_metrics",
    "compute_quantitative_checks",
    "compute_structural_runway_atr",
    "compute_timeframe_ssr_metrics",
    "evaluate_anti_falling_knife_guard",
]
