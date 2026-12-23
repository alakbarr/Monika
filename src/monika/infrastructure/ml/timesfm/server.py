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
from collections import defaultdict
from contextlib import asynccontextmanager
import hmac
import importlib
import logging
import math
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from typing import Any, AsyncIterator, Dict, List, Literal, Optional, Protocol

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
_SERVER_MICRO_BATCH_SIZE = 32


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


def _assert_port_available(host: str, port: int) -> None:
    """Probe loopback TCP bind before touching runtime token or PID files."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        if os.name == "nt":
            so_exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if so_exclusive is not None:
                sock.setsockopt(socket.SOL_SOCKET, so_exclusive, 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            raise RuntimeError(f"TimesFM sidecar port {host}:{port} already in use: {exc}") from exc


def _init_sidecar_auth_token(run_dir: Path) -> str:
    env_tok = os.environ.get("MONIKA_TIMESFM_TOKEN", "").strip()
    token = env_tok or secrets.token_urlsafe(32)
    token_path = run_dir / ".sidecar_token"
    tmp_path = run_dir / f".sidecar_token.{os.getpid()}.tmp"
    fd = os.open(
        str(tmp_path),
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    if os.name != "nt":
        try:
            os.chmod(tmp_path, 0o600)
        except OSError as exc:
            logger.debug("[TimesFMSidecar] POSIX chmod 0600 skipped for token_path: %s", exc)
    os.replace(tmp_path, token_path)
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
    context: Optional[List[float]] = Field(default=None, min_length=10, max_length=_MAX_CONTEXT_POINTS)
    target_2d: Optional[List[List[float]]] = None
    horizon: int = Field(default=24, ge=1, le=_MAX_HORIZON_STEPS)
    return_quantiles: bool = True
    past_only_covariates: Optional[Dict[str, List[float]]] = None
    past_future_covariates: Optional[List[List[float]]] = None
    use_linear_detrending: bool = False
    use_znorm: bool = False
    make_positive: bool = False
    use_symmetric_averaging: bool = False
    return_all_variates: bool = False
    padding_mode: Literal["none", "edge"] = "none"


class BatchPredictRequest(BaseModel):
    items: List[PredictRequest] = Field(..., min_length=1, max_length=128)


class PredictResponse(BaseModel):
    status: str
    quantiles: Dict[str, List[float]]
    all_variate_quantiles: Optional[List[Dict[str, List[float]]]] = None
    inference_ms: float
    model_id: str
    device: str


class BatchPredictResponse(BaseModel):
    status: str
    results: List[Dict[str, List[float]]]
    all_variate_results: Optional[List[Optional[List[Dict[str, List[float]]]]]] = None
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


def _ensure_model_ready() -> Any:
    if _model is None:
        if _model_loading:
            raise HTTPException(status_code=503, detail="TimesFM model is still loading.")
        if _model_load_error:
            raise HTTPException(status_code=503, detail=f"TimesFM model failed to load: {_model_load_error}")
        init_timesfm_model(_model_id, _device)
    if _model is None:
        raise HTTPException(status_code=503, detail="TimesFM model not initialized.")
    return _model


def _validate_predict_item(
    req: PredictRequest, idx: int = 0
) -> tuple[np.ndarray, Optional[np.ndarray], Optional[np.ndarray]]:
    if req.target_2d is not None:
        if len(req.target_2d) < 2 or len(req.target_2d) > 8:
            raise HTTPException(status_code=400, detail=f"item[{idx}] invalid target_2d channel count.")
        clen = len(req.target_2d[0])
        if clen < 10 or clen > _MAX_CONTEXT_POINTS or any(len(ch) != clen for ch in req.target_2d):
            raise HTTPException(status_code=400, detail=f"item[{idx}] invalid or mismatched target_2d lengths.")
        arr = np.asarray(req.target_2d, dtype=np.float32)
    elif req.context is not None and 10 <= len(req.context) <= _MAX_CONTEXT_POINTS:
        arr = np.asarray(req.context, dtype=np.float32)
    else:
        raise HTTPException(status_code=400, detail="Invalid context sequence length.")

    if not np.all(np.isfinite(arr)):
        raise HTTPException(status_code=400, detail="Non-finite value in context sequence.")

    cov_mat: Optional[np.ndarray] = None
    if req.past_only_covariates:
        if len(req.past_only_covariates) > _MAX_COVARIATE_SERIES:
            raise HTTPException(status_code=400, detail="Too many covariate series.")
        for cov_name, cov_vals in req.past_only_covariates.items():
            if len(cov_vals) > _MAX_CONTEXT_POINTS or any(not math.isfinite(float(v)) for v in cov_vals):
                raise HTTPException(status_code=400, detail=f"Invalid or oversized covariate series '{cov_name}'.")
        cov_mat = build_past_only_covariates_matrix(req.past_only_covariates, int(arr.shape[-1]))

    future_cov_mat: Optional[np.ndarray] = None
    if req.past_future_covariates is not None:
        if len(req.past_future_covariates) > _MAX_COVARIATE_SERIES:
            raise HTTPException(status_code=400, detail="Too many past_future_covariates series.")
        if len(req.past_future_covariates) > 0:
            first_len = len(req.past_future_covariates[0])
            if first_len == 0 or first_len > _MAX_CONTEXT_POINTS:
                raise HTTPException(status_code=400, detail="Invalid past_future_covariates series length.")
            for row in req.past_future_covariates:
                if len(row) != first_len or any(not math.isfinite(float(v)) for v in row):
                    raise HTTPException(status_code=400, detail="Invalid or non-finite past_future_covariates.")
            future_cov_mat = np.asarray(req.past_future_covariates, dtype=np.float64)
    return arr, cov_mat, future_cov_mat


def _quantiles_array_to_dict(raw_q: Any) -> Dict[str, List[float]]:
    q_arr = np.asarray(raw_q, dtype=np.float64)
    if q_arr.ndim == 3:
        q_arr = q_arr[0]
    if q_arr.ndim == 2 and q_arr.shape[1] >= 9:
        return {f"q{d * 10}": [float(val) for val in q_arr[:, d - 1]] for d in range(1, 10)}
    raise ValueError(f"Unexpected quantiles shape: {q_arr.shape}")


def _extract_all_variate_quantiles(raw_q: Any, primary_q: Dict[str, List[float]]) -> List[Dict[str, List[float]]]:
    """Convert 3D (V, H, 9) model quantiles to per-variate dicts, or wrap 2D output."""
    q_arr = np.asarray(raw_q, dtype=np.float64)
    if q_arr.ndim == 3 and q_arr.shape[0] > 0:
        return [_quantiles_array_to_dict(q_arr[v]) for v in range(int(q_arr.shape[0]))]
    return [primary_q]


@app.post("/predict", response_model=PredictResponse, dependencies=[Depends(_verify_bearer_token)])
def predict(req: PredictRequest) -> PredictResponse:
    model = _ensure_model_ready()
    ctx_arr, cov_matrix, future_cov_matrix = _validate_predict_item(req, 0)
    t0 = time.perf_counter()
    all_variate_q: Optional[List[Dict[str, List[float]]]] = None

    try:
        with _model_lock:
            if hasattr(model, "predict"):
                inner = getattr(model, "model", None)
                orig_det = getattr(inner, "use_linear_detrending", None)
                if inner is not None and orig_det is not None:
                    inner.use_linear_detrending = bool(req.use_linear_detrending)
                try:
                    kwargs: Dict[str, Any] = {
                        "context": ctx_arr.astype(np.float64),
                        "horizon": req.horizon,
                        "return_quantiles": req.return_quantiles,
                    }
                    if cov_matrix is not None:
                        kwargs["past_only_covariates"] = cov_matrix
                    if future_cov_matrix is not None:
                        kwargs["past_future_covariates"] = future_cov_matrix
                    if req.use_znorm:
                        kwargs["use_znorm"] = True
                    if req.make_positive:
                        kwargs["make_positive"] = True
                    if req.use_symmetric_averaging:
                        kwargs["use_symmetric_averaging"] = True
                    if future_cov_matrix is not None or req.padding_mode == "edge":
                        kwargs["padding_mode"] = "edge"
                    try:
                        out = model.predict(**kwargs)
                    except TypeError as te:
                        logger.warning("[TimesFMServer] predict() TypeError fallback (kwargs=%s): %s", list(kwargs), te)
                        out = model.predict(
                            context=ctx_arr.astype(np.float64),
                            horizon=req.horizon,
                            return_quantiles=req.return_quantiles,
                        )
                finally:
                    if inner is not None and orig_det is not None:
                        inner.use_linear_detrending = orig_det

                if hasattr(out, "quantiles"):
                    quantiles = _quantiles_array_to_dict(out.quantiles)
                    if req.return_all_variates:
                        all_variate_q = _extract_all_variate_quantiles(out.quantiles, quantiles)
                else:
                    raise ValueError("Model output missing 'quantiles' attribute.")
            elif hasattr(model, "forecast"):
                preds = model.forecast([ctx_arr.astype(np.float64)], horizon=req.horizon)
                quantiles = _quantiles_array_to_dict(preds[1][0])
            else:
                raise RuntimeError("Unsupported TimesFM model interface.")

        inf_ms = (time.perf_counter() - t0) * 1000
        return PredictResponse(
            status="success",
            quantiles=quantiles,
            all_variate_quantiles=all_variate_q,
            inference_ms=round(inf_ms, 2),
            model_id=_model_id,
            device=_device,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Inference error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/predict_batch", response_model=BatchPredictResponse, dependencies=[Depends(_verify_bearer_token)])
def predict_batch(req: BatchPredictRequest) -> BatchPredictResponse:
    """Run grouped heterogeneous 1D/2D TimesFM batch inference in bounded micro-batches."""
    model = _ensure_model_ready()
    parsed = [_validate_predict_item(it, idx) for idx, it in enumerate(req.items)]
    groups: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for idx, (arr, cov, fcov) in enumerate(parsed):
        it = req.items[idx]
        key = (
            int(it.horizon),
            int(arr.ndim),
            int(arr.shape[0]) if arr.ndim == 2 else 1,
            int(arr.shape[-1]),
            int(cov.shape[0]) if cov is not None else 0,
            int(fcov.shape[0]) if fcov is not None else 0,
            int(fcov.shape[-1]) if fcov is not None else 0,
            bool(it.use_linear_detrending),
            bool(it.use_znorm),
            bool(it.make_positive),
            bool(it.use_symmetric_averaging),
            bool(it.return_all_variates),
            str(it.padding_mode),
        )
        groups[key].append(idx)

    results: list[Optional[Dict[str, List[float]]]] = [None] * len(parsed)
    all_var_res: list[Optional[List[Dict[str, List[float]]]]] = [None] * len(parsed)
    t0 = time.perf_counter()
    try:
        inner = getattr(model, "model", None)
        for (
            horizon,
            _ndim,
            _nc,
            _cl,
            n_cov,
            n_fcov,
            _fcl,
            det,
            znorm,
            mpos,
            sym_avg,
            ret_all,
            pad_mode,
        ), idxs in groups.items():
            for start in range(0, len(idxs), _SERVER_MICRO_BATCH_SIZE):
                chunk_idxs = idxs[start : start + _SERVER_MICRO_BATCH_SIZE]
                with _model_lock:
                    orig_det = getattr(inner, "use_linear_detrending", None)
                    try:
                        if inner is not None and orig_det is not None:
                            inner.use_linear_detrending = det
                        ctxs = [parsed[i][0] for i in chunk_idxs]
                        po = [parsed[i][1] for i in chunk_idxs] if n_cov > 0 else None
                        pf = [parsed[i][2] for i in chunk_idxs] if n_fcov > 0 else None
                        if hasattr(model, "predict_batch"):
                            batch_kwargs: Dict[str, Any] = {
                                "horizon": horizon,
                                "past_only_covariates": po,
                                "return_quantiles": True,
                                "use_znorm": znorm,
                                "make_positive": mpos,
                            }
                            if pf is not None:
                                batch_kwargs["past_future_covariates"] = pf
                            if sym_avg:
                                batch_kwargs["use_symmetric_averaging"] = True
                            if pf is not None or pad_mode == "edge":
                                batch_kwargs["padding_mode"] = "edge"
                            try:
                                outs = list(model.predict_batch(ctxs, **batch_kwargs))
                            except TypeError as te:
                                logger.warning(
                                    "[TimesFMServer] predict_batch() TypeError fallback (kwargs=%s): %s",
                                    list(batch_kwargs),
                                    te,
                                )
                                outs = list(
                                    model.predict_batch(
                                        ctxs,
                                        horizon=horizon,
                                        past_only_covariates=po,
                                        return_quantiles=True,
                                        use_znorm=znorm,
                                        make_positive=mpos,
                                    )
                                )
                            for i, out in zip(chunk_idxs, outs):
                                q_dict = _quantiles_array_to_dict(out.quantiles)
                                results[i] = q_dict
                                if ret_all:
                                    all_var_res[i] = _extract_all_variate_quantiles(out.quantiles, q_dict)
                        else:
                            for i in chunk_idxs:
                                out = model.predict(context=parsed[i][0], horizon=horizon, return_quantiles=True)
                                q_dict = _quantiles_array_to_dict(out.quantiles)
                                results[i] = q_dict
                                if ret_all:
                                    all_var_res[i] = _extract_all_variate_quantiles(out.quantiles, q_dict)
                    finally:
                        if inner is not None and orig_det is not None:
                            inner.use_linear_detrending = orig_det

        missing_idxs = [i for i, r in enumerate(results) if r is None]
        if missing_idxs:
            raise HTTPException(
                status_code=500,
                detail=f"Batch inference missing results for item indices {missing_idxs}",
            )
        final_results = [r for r in results if r is not None]
        final_all_var = all_var_res if any(it.return_all_variates for it in req.items) else None
        inf_ms = (time.perf_counter() - t0) * 1000
        return BatchPredictResponse(
            status="success",
            results=final_results,
            all_variate_results=final_all_var,
            inference_ms=round(inf_ms, 2),
            model_id=_model_id,
            device=_device,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Batch inference error: {e}", exc_info=True)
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

    from monika.core.primitives.file_lock import FileLockGuard

    run_dir = _resolve_run_dir()
    lock_guard = FileLockGuard(run_dir / ".sidecar.lock", timeout=1.0)
    try:
        lock_guard.__enter__()
    except TimeoutError:
        logger.error("Another TimesFM sidecar instance already holds %s", run_dir / ".sidecar.lock")
        return 3

    my_pid = str(os.getpid())
    try:
        _assert_port_available(str(args.host), int(args.port))
    except RuntimeError as bind_err:
        lock_guard.__exit__(None, None, None)
        logger.error(str(bind_err))
        return 3

    _SIDECAR_AUTH_TOKEN = _init_sidecar_auth_token(run_dir)
    pid_path = run_dir / ".sidecar.pid"
    pid_path.write_text(my_pid, encoding="utf-8")

    stop_event = threading.Event()

    def _cleanup() -> None:
        stop_event.set()
        try:
            owner_pid = pid_path.read_text(encoding="utf-8").strip() if pid_path.is_file() else ""
        except OSError:
            owner_pid = ""
        if owner_pid == my_pid:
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
        lock_guard.__exit__(None, None, None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
