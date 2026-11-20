# ==============================================================================
# File: infrastructure/ml/timesfm/in_process.py
# ==============================================================================

"""In-process PyTorch/TimesFM neural inference fallback helper."""

import asyncio
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger("TradingAgent.TimesFMEngine")


async def run_in_process_inference(
    symbol: str,
    input_ts: np.ndarray,
    horizon_steps: int,
    covariates: Dict[str, pd.Series],
    *,
    mode: str,
    settings: dict,
    model_initialized: bool,
    get_model_attr: Optional[Callable[[Optional[dict]], Any]],
    cls_get_model_fn: Any,
    has_instance_get_model: bool,
    orig_get_model_fn: Any,
) -> Tuple[Optional[Dict[str, List[float]]], str, bool]:
    """Run local PyTorch/TimesFM inference when explicitly configured or mocked."""
    model = None
    has_custom_get_model = has_instance_get_model or (
        orig_get_model_fn is not None and cls_get_model_fn is not orig_get_model_fn
    )
    if mode == "in_process" or has_custom_get_model or model_initialized:
        if has_custom_get_model or model_initialized:
            model = get_model_attr(settings) if callable(get_model_attr) else None
        elif callable(get_model_attr):
            model = await asyncio.to_thread(get_model_attr, settings)

    if model is None:
        return None, "statistical_garch_fallback", True

    try:
        predict_fn = getattr(model, "predict", None)
        forecast_fn = getattr(model, "forecast", None)
        if callable(predict_fn):
            predict_kwargs: Dict[str, Any] = {
                "context": input_ts,
                "horizon": horizon_steps,
                "return_quantiles": True,
            }
            if isinstance(covariates, dict) and covariates:
                covar_dict = {
                    col: s.astype(float).to_numpy(dtype=float) for col, s in covariates.items() if col != "timestamp"
                }
                if covar_dict:
                    predict_kwargs["past_only_covariates"] = covar_dict

            try:
                output = await asyncio.to_thread(predict_fn, **predict_kwargs)
            except TypeError:
                output = await asyncio.to_thread(
                    predict_fn,
                    context=input_ts,
                    horizon=horizon_steps,
                    return_quantiles=True,
                )
            raw_out_q = getattr(output, "quantiles", None) if output is not None else None
            if raw_out_q is not None:
                q_arr = np.asarray(raw_out_q)
                if q_arr.shape[1] >= 9 and float(np.mean(q_arr[:, -1] - q_arr[:, 0])) > 1e-4:
                    return (
                        {
                            f"q{(idx + 1) * 10}": [float(val) for val in q_arr[:, idx]]
                            for idx in range(min(9, q_arr.shape[1]))
                        },
                        "neural_timesfm_3.0",
                        False,
                    )
        elif callable(forecast_fn):
            try:
                preds = await asyncio.to_thread(forecast_fn, [input_ts], freq=[0])
            except TypeError:
                preds = await asyncio.to_thread(forecast_fn, [input_ts], horizon=horizon_steps)

            if isinstance(preds, (list, tuple)) and len(preds) >= 2:
                raw_quantiles = preds[1]
                return (
                    {f"q{d * 10}": [float(val) for val in raw_quantiles[0, :, d - 1]] for d in range(1, 10)},
                    "neural_timesfm_legacy",
                    False,
                )
    except Exception as infer_err:
        logger.error(f"[{symbol}] In-process TimesFM forward pass error: {infer_err}. Using fallback.")

    return None, "statistical_garch_fallback", True


__all__ = ["run_in_process_inference"]
