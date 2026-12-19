# ==============================================================================
# Package: monika.infrastructure.ml.timesfm
# File: server.py
# Description: Isolated Out-of-Process TimesFM 3.0 Neural Foundation Microservice.
# ==============================================================================

"""Isolated TimesFM 3.0 FastAPI sidecar keeping PyTorch/weights outside main daemon."""

from __future__ import annotations

import argparse
import asyncio
import atexit
from contextlib import asynccontextmanager
import hmac
import importlib
import logging
import math
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Protocol

from fastapi import Depends, FastAPI, Header, HTTPException
import numpy as np
from pydantic import BaseModel, Field
import uvicorn


class _StoppableServer(Protocol):
    should_exit: bool


from monika.infrastructure.ml.timesfm.quantiles import build_past_only_covariates_matrix
from monika.infrastructure.ml.timesfm.sidecar import get_timesfm_run_dir

logger = logging.getLogger("TimesFMSidecar")

# Global model & auth state
_model: Any = None
_model_lock = threading.Lock()
_model_loading: bool = False
_model_load_error: Optional[str] = None
_device = "cpu"
_model_id = "google/timesfm-3.0-pytorch"
_SIDECAR_AUTH_TOKEN: str = ""
_active_server: Optional[_StoppableServer] = None
_active_stop_event: Optional[threading.Event] = None
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_CONTEXT_POINTS = 4096
_MAX_HORIZON_STEPS = 168
_MAX_COVARIATE_SERIES = 16


def _load_model_in_background() -> None:
    """Load TimesFM weights off the ASGI event loop so `/health` responds immediately."""
    global _model_loading, _model_load_error
    _model_loading = True
    _model_load_error = None
    try:
        init_timesfm_model(_model_id, _device)
    except Exception as exc:
        _model_load_error = f"{type(exc).__name__}: {exc}"
        logger.error(f"Background TimesFM model initialization failed: {_model_load_error}", exc_info=True)
    finally:
        _model_loading = False


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    bg_task: Optional[asyncio.Task[None]] = None
    if _model is None and not _model_loading:
        bg_task = asyncio.create_task(asyncio.to_thread(_load_model_in_background))
    try:
        yield
    finally:
        if bg_task is not None and not bg_task.done():
            bg_task.cancel()


app = FastAPI(title="Monika TimesFM 3.0 Sidecar Microservice", version="1.2.0", lifespan=_lifespan)


def _resolve_run_dir() -> Path:
    run_dir = get_timesfm_run_dir()
    run_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(run_dir, 0o700)
        except OSError as exc:
            logger.debug("[TimesFMSidecar] POSIX chmod 0700 skipped for run_dir: %s", exc)
    return run_dir


def _init_sidecar_auth_token(run_dir: Path) -> str:
    env_tok = os.environ.get("MONIKA_TIMESFM_TOKEN", "").strip()
    token = env_tok or secrets.token_urlsafe(32)
    token_path = run_dir / ".sidecar_token"
    fd = os.open(
        str(token_path),
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    if os.name != "nt":
        try:
            os.chmod(token_path, 0o600)
        except OSError as exc:
            logger.debug("[TimesFMSidecar] POSIX chmod 0600 skipped for token_path: %s", exc)
    return token


def _verify_bearer_token(authorization: Optional[str] = Header(default=None, alias="Authorization")) -> None:
    if not _SIDECAR_AUTH_TOKEN:
        raise HTTPException(status_code=503, detail="Sidecar authentication token not initialized.")
    raw = (authorization or "").strip()
    if not raw.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer authentication header.")
    supplied = raw[7:].strip()
    if not supplied or not hmac.compare_digest(supplied, _SIDECAR_AUTH_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid TimesFM sidecar token.")


class PredictRequest(BaseModel):
    context: List[float] = Field(..., min_length=10, max_length=_MAX_CONTEXT_POINTS)
    horizon: int = Field(default=24, ge=1, le=_MAX_HORIZON_STEPS)
    return_quantiles: bool = True
    past_only_covariates: Optional[Dict[str, List[float]]] = None


class PredictResponse(BaseModel):
    status: str
    quantiles: Dict[str, List[float]]
    inference_ms: float
    model_id: str
    device: str


def init_timesfm_model(model_id: str, device: str) -> Any:
    global _model, _device, _model_id, _model_load_error
    with _model_lock:
        if _model is not None:
            return _model

        logger.info(f"Loading PyTorch and TimesFM 3.0 ({model_id}) on device={device}...")
        t0 = time.perf_counter()
        torch_mod = importlib.import_module("torch")
        try:
            torch_mod.set_num_threads(8)
        except Exception as exc:
            logger.debug("[TimesFMSidecar] torch.set_num_threads skipped: %s", exc)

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
        _model_load_error = None
        elapsed = time.perf_counter() - t0
        logger.info(f"TimesFM 3.0 successfully initialized on {_device} in {elapsed:.2f}s.")
        return _model


@app.get("/health")
def health() -> Dict[str, Any]:
    status = "ok" if _model is not None else ("error" if _model_load_error else "loading")
    return {
        "status": status,
        "model_loaded": _model is not None,
        "device": _device,
        "model_id": _model_id,
        "error": _model_load_error,
    }


@app.post("/shutdown", dependencies=[Depends(_verify_bearer_token)])
def shutdown_sidecar() -> Dict[str, str]:
    """Trigger graceful uvicorn shutdown when requested by the owning Monika daemon."""
    if _active_server is not None:
        _active_server.should_exit = True
    if _active_stop_event is not None:
        _active_stop_event.set()
    return {"status": "shutting_down"}


@app.post("/predict", response_model=PredictResponse, dependencies=[Depends(_verify_bearer_token)])
def predict(req: PredictRequest) -> PredictResponse:
    global _model
    if _model is None:
        if _model_loading:
            raise HTTPException(status_code=503, detail="TimesFM model is still loading.")
        if _model_load_error:
            raise HTTPException(status_code=503, detail=f"TimesFM model failed to load: {_model_load_error}")
        init_timesfm_model(_model_id, _device)

    if _model is None:
        raise HTTPException(status_code=503, detail="TimesFM model not initialized.")

    if not req.context or len(req.context) < 10 or len(req.context) > _MAX_CONTEXT_POINTS:
        raise HTTPException(status_code=400, detail="Invalid context sequence length.")
    if any(not math.isfinite(float(x)) for x in req.context):
        raise HTTPException(status_code=400, detail="Non-finite value in context sequence.")
    if req.past_only_covariates:
        if len(req.past_only_covariates) > _MAX_COVARIATE_SERIES:
            raise HTTPException(status_code=400, detail="Too many covariate series.")
        for cov_name, cov_vals in req.past_only_covariates.items():
            if len(cov_vals) > _MAX_CONTEXT_POINTS or any(not math.isfinite(float(v)) for v in cov_vals):
                raise HTTPException(status_code=400, detail=f"Invalid or oversized covariate series '{cov_name}'.")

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
                cov_matrix = build_past_only_covariates_matrix(req.past_only_covariates, len(ctx_arr))
                if cov_matrix is not None:
                    kwargs["past_only_covariates"] = cov_matrix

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
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Inference error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e)) from e


def parent_watchdog(
    parent_pid: int,
    stop_event: threading.Event,
    server: Optional[_StoppableServer] = None,
    poll_interval: float = 2.0,
) -> None:
    """Signal graceful uvicorn server shutdown if parent process exits."""
    import psutil

    while not stop_event.wait(poll_interval):
        try:
            p = psutil.Process(parent_pid)
            if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
                logger.warning(f"Parent process {parent_pid} terminated. Requesting graceful sidecar shutdown.")
                break
        except Exception:
            logger.warning(f"Parent process {parent_pid} not found. Requesting graceful sidecar shutdown.")
            break

    if server is not None:
        server.should_exit = True
    stop_event.set()


def main() -> int:
    global _SIDECAR_AUTH_TOKEN, _active_server, _active_stop_event, _device, _model_id

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [TimesFM-Sidecar] %(message)s",
    )

    parser = argparse.ArgumentParser(description="Monika TimesFM 3.0 Sidecar Microservice")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8002, help="Bind port (default: 8002)")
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

    if str(args.host).strip().lower() not in _LOOPBACK_HOSTS:
        raise SystemExit(f"Security violation: TimesFM sidecar refuses non-loopback host {args.host!r}.")

    _device = str(args.device)
    _model_id = str(args.model_id)

    run_dir = _resolve_run_dir()
    _SIDECAR_AUTH_TOKEN = _init_sidecar_auth_token(run_dir)
    pid_path = run_dir / ".sidecar.pid"
    pid_path.write_text(str(os.getpid()), encoding="utf-8")

    stop_event = threading.Event()

    def _cleanup() -> None:
        stop_event.set()
        (run_dir / ".sidecar_token").unlink(missing_ok=True)
        pid_path.unlink(missing_ok=True)

    atexit.register(_cleanup)

    config = uvicorn.Config(app, host=args.host, port=args.port, log_level="info")
    server = uvicorn.Server(config)
    _active_server = server
    _active_stop_event = stop_event

    if args.parent_pid:
        t = threading.Thread(
            target=parent_watchdog,
            args=(args.parent_pid, stop_event, server),
            daemon=True,
        )
        t.start()

    try:
        server.run()
    finally:
        _active_server = None
        _active_stop_event = None
        _cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
