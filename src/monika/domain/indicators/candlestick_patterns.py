# ==============================================================================
# File: indicators/candlestick_patterns.py
# ==============================================================================

"""
Algorithmic Candlestick Pattern Detection Engine with causal trailing trend context.
Identifies high-probability reversal and continuation price action formations:
- Pin Bar / Hammer / Inverted Hammer / Shooting Star
- Bullish & Bearish Engulfing
- Standard Doji, Long-legged Doji, Dragonfly Doji, Gravestone Doji
- Morning Star & Evening Star
"""

from __future__ import annotations

from typing import Any, Dict, List


def _trailing_trend_context(candles: List[Dict[str, Any]], idx: int, window: int = 5) -> str:
    """Compute causal trailing trend direction over the prior `window` bars strictly before `idx`."""
    start = max(0, idx - window)
    if idx - start < 2:
        return "neutral"
    closes = [candles[k]["close"] for k in range(start, idx)]
    net_move = closes[-1] - closes[0]
    avg_range = sum(max(1e-9, candles[k]["high"] - candles[k]["low"]) for k in range(start, idx)) / len(closes)
    if net_move < -0.5 * avg_range:
        return "downtrend"
    if net_move > 0.5 * avg_range:
        return "uptrend"
    return "ranging"


def detect_candlestick_patterns(candles: Any, lookback: int = 5) -> Dict[str, Any]:
    """
    Analyze candlestick sequence to detect classical price action patterns
    with causal trailing trend context calibration.
    """
    if candles is None or len(candles) < 2:
        return {
            "detected_patterns": [],
            "latest_pattern": None,
            "overall_bias": "neutral",
            "bullish_patterns_count": 0,
            "bearish_patterns_count": 0,
        }

    n_total = len(candles)
    index_offset = 0
    formatted_candles: List[Dict[str, Any]] = []
    if hasattr(candles, "iloc"):
        tail_len = min(n_total, max(2, lookback + 6))
        index_offset = n_total - tail_len
        tail_df = candles.iloc[index_offset:]
        o_vals = tail_df["open"].tolist() if "open" in tail_df.columns else [0.0] * tail_len
        h_vals = tail_df["high"].tolist() if "high" in tail_df.columns else [0.0] * tail_len
        l_vals = tail_df["low"].tolist() if "low" in tail_df.columns else [0.0] * tail_len
        c_vals = tail_df["close"].tolist() if "close" in tail_df.columns else [0.0] * tail_len
        t_vals = (
            tail_df["time"].tolist()
            if "time" in tail_df.columns
            else (tail_df["timestamp"].tolist() if "timestamp" in tail_df.columns else [""] * tail_len)
        )
        for o_v, h_v, l_v, c_v, t_v in zip(o_vals, h_vals, l_vals, c_vals, t_vals):
            formatted_candles.append(
                {
                    "open": float(o_v),
                    "high": float(h_v),
                    "low": float(l_v),
                    "close": float(c_v),
                    "time": str(t_v or ""),
                }
            )
        n = n_total
    else:
        candle_list: List[Any]
        if isinstance(candles, (list, tuple)):
            candle_list = list(candles)
        else:
            try:
                candle_list = list(candles)
            except TypeError:
                candle_list = []

        for c in candle_list:
            try:
                o = float(c.get("open", 0))
                h = float(c.get("high", 0))
                l = float(c.get("low", 0))
                cl = float(c.get("close", 0))
                t = c.get("time") or c.get("timestamp") or ""
                formatted_candles.append({"open": o, "high": h, "low": l, "close": cl, "time": str(t)})
            except ValueError, TypeError:
                continue

        n = len(formatted_candles)
        if n < 2:
            return {
                "detected_patterns": [],
                "latest_pattern": None,
                "overall_bias": "neutral",
                "bullish_patterns_count": 0,
                "bearish_patterns_count": 0,
            }

    eval_start = max(1, n - lookback) - index_offset
    patterns = []

    for local_i in range(eval_start, len(formatted_candles)):
        i = local_i + index_offset
        cur = formatted_candles[local_i]
        prev = formatted_candles[local_i - 1]
        prev2 = formatted_candles[local_i - 2] if local_i >= 2 else None
        trend_ctx = _trailing_trend_context(formatted_candles, local_i)

        c_open, c_high, c_low, c_close = cur["open"], cur["high"], cur["low"], cur["close"]
        p_open, p_close = prev["open"], prev["close"]

        total_range = c_high - c_low
        if total_range <= 1e-7:
            continue

        body_top = max(c_open, c_close)
        body_bottom = min(c_open, c_close)
        body_size = body_top - body_bottom
        upper_shadow = c_high - body_top
        lower_shadow = body_bottom - c_low
        is_bullish = c_close >= c_open

        # 1. Doji Detection
        if body_size <= total_range * 0.10:
            doji_type = "Standard Doji"
            if upper_shadow <= total_range * 0.10 and lower_shadow >= total_range * 0.70:
                doji_type = "Dragonfly Doji (Bullish Rejection)"
                bias = "bullish"
                conf = 0.80 if trend_ctx == "downtrend" else 0.65
            elif lower_shadow <= total_range * 0.10 and upper_shadow >= total_range * 0.70:
                doji_type = "Gravestone Doji (Bearish Rejection)"
                bias = "bearish"
                conf = 0.80 if trend_ctx == "uptrend" else 0.65
            else:
                bias = "neutral"
                conf = 0.70

            patterns.append(
                {
                    "index": i,
                    "candle_time": cur["time"],
                    "pattern": doji_type,
                    "bias": bias,
                    "trend_context": trend_ctx,
                    "confidence": conf,
                    "description": f"{doji_type} detected ({trend_ctx}) with body {body_size / total_range:.1%} of range.",
                }
            )

        # 2. Pin Bar / Hammer / Shooting Star Detection (contextual confidence)
        if lower_shadow >= total_range * 0.60 and upper_shadow <= total_range * 0.20:
            conf = 0.85 if trend_ctx == "downtrend" else (0.75 if trend_ctx == "neutral" else 0.65)
            patterns.append(
                {
                    "index": i,
                    "candle_time": cur["time"],
                    "pattern": "Bullish Pin Bar / Hammer",
                    "bias": "bullish",
                    "trend_context": trend_ctx,
                    "confidence": conf,
                    "description": f"Long lower rejection wick ({lower_shadow / total_range:.1%}) in {trend_ctx} context.",
                }
            )
        elif upper_shadow >= total_range * 0.60 and lower_shadow <= total_range * 0.20:
            conf = 0.85 if trend_ctx == "uptrend" else (0.75 if trend_ctx == "neutral" else 0.65)
            patterns.append(
                {
                    "index": i,
                    "candle_time": cur["time"],
                    "pattern": "Bearish Pin Bar / Shooting Star",
                    "bias": "bearish",
                    "trend_context": trend_ctx,
                    "confidence": conf,
                    "description": f"Long upper rejection wick ({upper_shadow / total_range:.1%}) in {trend_ctx} context.",
                }
            )

        # 3. Engulfing Patterns
        p_body_top = max(p_open, p_close)
        p_body_bottom = min(p_open, p_close)
        p_body_size = p_body_top - p_body_bottom
        p_is_bullish = p_close >= p_open

        if not p_is_bullish and is_bullish:
            if c_close > p_body_top and c_open <= p_body_bottom and body_size > p_body_size * 1.1:
                patterns.append(
                    {
                        "index": i,
                        "candle_time": cur["time"],
                        "pattern": "Bullish Engulfing",
                        "bias": "bullish",
                        "trend_context": trend_ctx,
                        "confidence": 0.90 if trend_ctx == "downtrend" else 0.80,
                        "description": "Bullish candle body completely engulfs the prior bearish candle body.",
                    }
                )

        if p_is_bullish and not is_bullish:
            if c_open >= p_body_top and c_close < p_body_bottom and body_size > p_body_size * 1.1:
                patterns.append(
                    {
                        "index": i,
                        "candle_time": cur["time"],
                        "pattern": "Bearish Engulfing",
                        "bias": "bearish",
                        "trend_context": trend_ctx,
                        "confidence": 0.90 if trend_ctx == "uptrend" else 0.80,
                        "description": "Bearish candle body completely engulfs the prior bullish candle body.",
                    }
                )

        # 4. 3-Bar Patterns: Morning Star & Evening Star
        if prev2 is not None:
            p2_open, p2_close = prev2["open"], prev2["close"]
            p2_body = abs(p2_close - p2_open)
            p2_is_bear = p2_close < p2_open
            p2_is_bull = p2_close > p2_open

            if p2_is_bear and p_body_size < p2_body * 0.4 and is_bullish and c_close > (p2_open + p2_close) / 2:
                patterns.append(
                    {
                        "index": i,
                        "candle_time": cur["time"],
                        "pattern": "Morning Star",
                        "bias": "bullish",
                        "trend_context": trend_ctx,
                        "confidence": 0.90,
                        "description": "3-candle bullish reversal: Bearish plunge -> Indecision base -> Strong Bullish recovery.",
                    }
                )

            if p2_is_bull and p_body_size < p2_body * 0.4 and not is_bullish and c_close < (p2_open + p2_close) / 2:
                patterns.append(
                    {
                        "index": i,
                        "candle_time": cur["time"],
                        "pattern": "Evening Star",
                        "bias": "bearish",
                        "trend_context": trend_ctx,
                        "confidence": 0.90,
                        "description": "3-candle bearish reversal: Bullish rally -> Indecision peak -> Strong Bearish breakdown.",
                    }
                )

    bull_count = sum(1 for p in patterns if p["bias"] == "bullish")
    bear_count = sum(1 for p in patterns if p["bias"] == "bearish")

    overall_bias = "neutral"
    if bull_count > bear_count:
        overall_bias = "bullish"
    elif bear_count > bull_count:
        overall_bias = "bearish"

    latest_pat = patterns[-1] if patterns else None

    return {
        "detected_patterns": patterns,
        "latest_pattern": latest_pat,
        "overall_bias": overall_bias,
        "bullish_patterns_count": bull_count,
        "bearish_patterns_count": bear_count,
        "candles_analyzed": min(lookback, n),
    }
