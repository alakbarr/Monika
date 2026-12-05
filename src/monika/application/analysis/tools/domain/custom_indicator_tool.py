# ==============================================================================
# File: analysis/tools/domain/custom_indicator_tool.py
# ==============================================================================

"""
Pure-Compute Custom Technical Indicator Evaluator (`evaluate_custom_indicator`).

Computes Rust-accelerated / NumPy technical indicators safely inside both
direct tool dispatch and `execute_code` PTC scripts with strict NaN/Inf validation.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Literal, Optional

import numpy as np
from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.native.rust_bridge import (
    atr_f64,
    bollinger_bands_f64,
    ema_f64,
    macd_f64,
    rsi_f64,
    sma_f64,
)
from monika.core.security.tool_classification import ToolCapability


class EvaluateCustomIndicatorInput(BaseModel):
    """Input schema for deterministic indicator computation on numeric price arrays."""

    indicator: Literal["sma", "ema", "rsi", "bollinger", "macd", "atr"] = Field(
        ...,
        description="Indicator algorithm to evaluate: 'sma', 'ema', 'rsi', 'bollinger', 'macd', or 'atr'.",
    )
    prices: List[float] = Field(..., min_length=2, description="Close price series ordered oldest -> newest.")
    high: Optional[List[float]] = Field(None, description="High price series (required for 'atr').")
    low: Optional[List[float]] = Field(None, description="Low price series (required for 'atr').")
    period: int = Field(14, ge=2, le=300, description="Lookback window period (for sma, ema, rsi, bollinger, atr).")
    std_dev: float = Field(2.0, gt=0.1, le=6.0, description="Standard deviation multiplier (for 'bollinger').")
    fast: int = Field(12, ge=2, le=100, description="Fast EMA period (for 'macd').")
    slow: int = Field(26, ge=3, le=200, description="Slow EMA period (for 'macd').")
    signal: int = Field(9, ge=2, le=100, description="Signal EMA period (for 'macd').")


def _clean_float_list(arr: np.ndarray) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    for x in arr.tolist():
        f_val = float(x)
        out.append(round(f_val, 6) if math.isfinite(f_val) else None)
    return out


def compute_custom_indicator(params: EvaluateCustomIndicatorInput) -> Dict[str, Any]:
    """Compute a deterministic technical indicator from finite price vectors."""
    if not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in params.prices):
        return {"status": "ERROR", "error": "Input 'prices' must contain only finite numbers (no NaN/Inf)."}

    close_arr = np.asarray(params.prices, dtype=np.float64)
    ind = params.indicator

    if ind == "sma":
        res = sma_f64(close_arr, params.period)
        series = (
            _clean_float_list(res)
            if res is not None
            else [
                round(float(np.mean(close_arr[max(0, i - params.period + 1) : i + 1])), 6)
                if i + 1 >= params.period
                else None
                for i in range(len(close_arr))
            ]
        )
        return {"status": "SUCCESS", "indicator": ind, "latest": series[-1], "values": series[-50:]}

    if ind == "ema":
        res = ema_f64(close_arr, params.period)
        if res is not None:
            series = _clean_float_list(res)
        else:
            alpha = 2.0 / (params.period + 1.0)
            vals: List[float] = [float(close_arr[0])]
            for px in close_arr[1:]:
                vals.append(alpha * float(px) + (1.0 - alpha) * vals[-1])
            series = [round(v, 6) for v in vals]
        return {"status": "SUCCESS", "indicator": ind, "latest": series[-1], "values": series[-50:]}

    if ind == "rsi":
        res = rsi_f64(close_arr, params.period)
        if res is not None:
            series = _clean_float_list(res)
        else:
            diffs = np.diff(close_arr, prepend=close_arr[0])
            gains = np.where(diffs > 0, diffs, 0.0)
            losses = np.where(diffs < 0, -diffs, 0.0)
            series = []
            for i in range(len(close_arr)):
                if i < params.period:
                    series.append(None)
                else:
                    ag = float(np.mean(gains[i - params.period + 1 : i + 1]))
                    al = float(np.mean(losses[i - params.period + 1 : i + 1]))
                    rs_val = 100.0 if al == 0.0 else (100.0 - 100.0 / (1.0 + ag / al))
                    series.append(round(rs_val, 4))
        return {"status": "SUCCESS", "indicator": ind, "latest": series[-1], "values": series[-50:]}

    if ind == "bollinger":
        res = bollinger_bands_f64(close_arr, params.period, params.std_dev)
        if res is not None:
            upper_s, mid_s, lower_s = (_clean_float_list(res[0]), _clean_float_list(res[1]), _clean_float_list(res[2]))
        else:
            upper_s, mid_s, lower_s = [], [], []
            for i in range(len(close_arr)):
                if i + 1 < params.period:
                    upper_s.append(None)
                    mid_s.append(None)
                    lower_s.append(None)
                else:
                    win = close_arr[i - params.period + 1 : i + 1]
                    m = float(np.mean(win))
                    sd = float(np.std(win)) * params.std_dev
                    mid_s.append(round(m, 6))
                    upper_s.append(round(m + sd, 6))
                    lower_s.append(round(m - sd, 6))
        return {
            "status": "SUCCESS",
            "indicator": ind,
            "latest": {"upper": upper_s[-1], "middle": mid_s[-1], "lower": lower_s[-1]},
            "upper": upper_s[-30:],
            "middle": mid_s[-30:],
            "lower": lower_s[-30:],
        }

    if ind == "macd":
        if params.fast >= params.slow:
            return {"status": "ERROR", "error": "MACD requires fast < slow period."}
        res = macd_f64(close_arr, params.fast, params.slow, params.signal)
        if res is not None:
            line_s, sig_s, hist_s = (_clean_float_list(res[0]), _clean_float_list(res[1]), _clean_float_list(res[2]))
        else:
            af, as_ = 2.0 / (params.fast + 1.0), 2.0 / (params.slow + 1.0)
            ef, es = float(close_arr[0]), float(close_arr[0])
            macd_vals: List[float] = []
            for px in close_arr:
                ef = af * float(px) + (1.0 - af) * ef
                es = as_ * float(px) + (1.0 - as_) * es
                macd_vals.append(ef - es)
            asig = 2.0 / (params.signal + 1.0)
            sig = macd_vals[0]
            sig_vals: List[float] = []
            for mv in macd_vals:
                sig = asig * mv + (1.0 - asig) * sig
                sig_vals.append(sig)
            line_s = [round(v, 6) for v in macd_vals]
            sig_s = [round(v, 6) for v in sig_vals]
            hist_s = [round(a - b, 6) for a, b in zip(macd_vals, sig_vals)]
        return {
            "status": "SUCCESS",
            "indicator": ind,
            "latest": {"macd": line_s[-1], "signal": sig_s[-1], "hist": hist_s[-1]},
            "macd": line_s[-30:],
            "signal": sig_s[-30:],
            "hist": hist_s[-30:],
        }

    # atr
    if (
        not params.high
        or not params.low
        or len(params.high) != len(params.prices)
        or len(params.low) != len(params.prices)
    ):
        return {"status": "ERROR", "error": "ATR requires 'high' and 'low' arrays matching length of 'prices'."}
    if not all(math.isfinite(float(x)) for x in params.high + params.low):
        return {"status": "ERROR", "error": "High/low arrays must contain finite numbers only."}
    high_arr = np.asarray(params.high, dtype=np.float64)
    low_arr = np.asarray(params.low, dtype=np.float64)
    res = atr_f64(high_arr, low_arr, close_arr, params.period)
    if res is not None:
        atr_s = _clean_float_list(res)
    else:
        trs = [float(high_arr[0] - low_arr[0])]
        for i in range(1, len(close_arr)):
            tr = max(
                float(high_arr[i] - low_arr[i]),
                abs(float(high_arr[i] - close_arr[i - 1])),
                abs(float(low_arr[i] - close_arr[i - 1])),
            )
            trs.append(tr)
        atr_s = [
            round(float(np.mean(trs[i - params.period + 1 : i + 1])), 6) if i + 1 >= params.period else None
            for i in range(len(trs))
        ]
    return {"status": "SUCCESS", "indicator": ind, "latest": atr_s[-1], "values": atr_s[-50:]}


@unified_tool_registry.register(
    name="evaluate_custom_indicator",
    category="PURE_COMPUTE",
    input_model=EvaluateCustomIndicatorInput,
    capability=ToolCapability.PURE_COMPUTE,
    parallel_safe=True,
)
async def handle_evaluate_custom_indicator(
    params: EvaluateCustomIndicatorInput,
    context: Optional[Any] = None,
) -> str:
    """Evaluate a pure-compute technical indicator over supplied OHLC/close price arrays."""
    return json.dumps(compute_custom_indicator(params), ensure_ascii=False)


__all__ = ["EvaluateCustomIndicatorInput", "compute_custom_indicator", "handle_evaluate_custom_indicator"]
