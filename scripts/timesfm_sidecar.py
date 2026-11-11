#!/usr/bin/env python3
# ==============================================================================
# File: scripts/timesfm_sidecar.py
# Description: Isolated Out-of-Process TimesFM 3.0 Neural Foundation Microservice.
# Keeps PyTorch and 1.55 GB weights completely outside the main trading daemon.
# ==============================================================================

import argparse
import importlib
import logging
import os
import sys
import threading
import time
from typing import Any, Dict, List, Optional

import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [TimesFM-Sidecar] %(message)s",
)
logger = logging.getLogger("TimesFMSidecar")

app = FastAPI(title="Monika TimesFM 3.0 Sidecar Microservice", version="1.0.0")

# Global model state
_model = None
_model_lock = threading.Lock()
_device = "cpu"
_model_id = "google/timesfm-3.0-pytorch"


class PredictRequest(BaseModel):
    context: List[float]
    horizon: int = 24
    return_quantiles: bool = True
    past_only_covariates: Optional[Dict[str, List[float]]] = None


class PredictResponse(BaseModel):
    status: str
    quantiles: Dict[str, List[float]]
    inference_ms: float
    model_id: str
    device: str


def init_timesfm_model(model_id: str, device: str) -> Any:
    global _model, _device, _model_id
    with _model_lock:
        if _model is not None:
            return _model

        logger.info(f"Loading PyTorch and TimesFM 3.0 ({model_id}) on device={device}...")
        t0 = time.perf_counter()
        torch_mod = importlib.import_module("torch")
        try:
            torch_mod.set_num_threads(8)
        except Exception:
            pass

        has_cuda = getattr(torch_mod, "cuda", None) and torch_mod.cuda.is_available()
        actual_device = "cuda" if (device.lower() in ("cuda", "gpu") and has_cuda) else "cpu"

        timesfm_mod = importlib.import_module("timesfm")
        if hasattr(timesfm_mod, "TimesFM3Forecaster"):
            hf_token = os.getenv("HF_TOKEN")
            try:
                model = timesfm_mod.TimesFM3Forecaster.from_pretrained(
                    pretrained_model_name_or_path=model_id,
                    device=actual_device,
                    token=hf_token,
                    local_files_only=True,
                )
            except Exception:
                model = timesfm_mod.TimesFM3Forecaster.from_pretrained(
                    pretrained_model_name_or_path=model_id,
                    device=actual_device,
                    token=hf_token,
                )
        elif hasattr(timesfm_mod, "TimesFm"):
            backend = "gpu" if actual_device == "cuda" else "cpu"
            model = timesfm_mod.TimesFm(
                context_len=512,
                horizon_len=24,
                input_patch_len=32,
                output_patch_len=128,
                num_layers=20,
                model_dims=1280,
                backend=backend,
            )
            model.load_from_checkpoint(repo_id=model_id)
        else:
            raise RuntimeError("Compatible TimesFM class not found in installed package.")

        _model = model
        _device = actual_device
        _model_id = model_id
        elapsed = time.perf_counter() - t0
        logger.info(f"TimesFM 3.0 successfully initialized on {_device} in {elapsed:.2f}s.")
        return _model


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "model_loaded": _model is not None,
        "device": _device,
        "model_id": _model_id,
    }


@app.post("/predict", response_model=PredictResponse)
def predict(req: PredictRequest) -> PredictResponse:
    global _model
    if _model is None:
        init_timesfm_model(_model_id, _device)

    if _model is None:
        raise HTTPException(status_code=503, detail="TimesFM model not initialized.")

    if not req.context or len(req.context) < 10:
        raise HTTPException(status_code=400, detail="Insufficient context data.")

    t0 = time.perf_counter()
    ctx_arr = np.asarray(req.context, dtype=np.float64)

    try:
        with _model_lock:
            if hasattr(_model, "predict"):
                kwargs: Dict[str, Any] = {
                    "context": ctx_arr,
                    "horizon": req.horizon,
                    "return_quantiles": req.return_quantiles,
                }
                if req.past_only_covariates:
                    cov_dict = {k: np.asarray(v, dtype=np.float64) for k, v in req.past_only_covariates.items()}
                    kwargs["past_only_covariates"] = cov_dict

                try:
                    out = _model.predict(**kwargs)
                except TypeError:
                    out = _model.predict(
                        context=ctx_arr,
                        horizon=req.horizon,
                        return_quantiles=req.return_quantiles,
                    )

                if hasattr(out, "quantiles"):
                    q_arr = np.asarray(out.quantiles)
                    # Shape is typically (horizon, 9)
                    if q_arr.ndim == 2 and q_arr.shape[1] >= 9:
                        quantiles = {f"q{d * 10}": [float(val) for val in q_arr[:, d - 1]] for d in range(1, 10)}
                    else:
                        raise ValueError(f"Unexpected quantiles shape: {q_arr.shape}")
                else:
                    raise ValueError("Model output missing 'quantiles' attribute.")
            elif hasattr(_model, "forecast"):
                preds = _model.forecast([ctx_arr], horizon=req.horizon)
                raw_q = preds[1]
                quantiles = {f"q{d * 10}": [float(val) for val in raw_q[0, :, d - 1]] for d in range(1, 10)}
            else:
                raise RuntimeError("Unsupported TimesFM model interface.")

        inf_ms = (time.perf_counter() - t0) * 1000
        return PredictResponse(
            status="success",
            quantiles=quantiles,
            inference_ms=round(inf_ms, 2),
            model_id=_model_id,
            device=_device,
        )
    except Exception as e:
        logger.error(f"Inference error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


def parent_watchdog(parent_pid: int) -> None:
    """Terminates sidecar if parent process terminates."""
    import psutil

    while True:
        time.sleep(2.0)
        try:
            p = psutil.Process(parent_pid)
            if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
                logger.warning(f"Parent process {parent_pid} terminated. Exiting sidecar.")
                os._exit(0)
        except Exception:
            logger.warning(f"Parent process {parent_pid} not found. Exiting sidecar.")
            os._exit(0)


def main() -> None:
    parser = argparse.ArgumentParser(description="Monika TimesFM 3.0 Sidecar Microservice")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8001, help="Bind port (default: 8001)")
    parser.add_argument("--device", default="cpu", help="Compute device: cpu, cuda (default: cpu)")
    parser.add_argument(
        "--model-id",
        default="google/timesfm-3.0-pytorch",
        help="HuggingFace model ID (default: google/timesfm-3.0-pytorch)",
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=None,
        help="Parent PID to monitor for automatic termination",
    )
    args = parser.parse_args()

    if args.parent_pid:
        t = threading.Thread(target=parent_watchdog, args=(args.parent_pid,), daemon=True)
        t.start()

    init_timesfm_model(args.model_id, args.device)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
