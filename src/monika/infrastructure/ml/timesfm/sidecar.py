# ==============================================================================
# File: infrastructure/ml/timesfm/sidecar.py
# ==============================================================================

"""TimesFM 3.0 out-of-process sidecar lifecycle, token management, and HTTP client."""

import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, List, Optional
import urllib.parse

import numpy as np
import pandas as pd

from monika.core.paths import get_data_dir
from monika.infrastructure.network.http_client_factory import HttpClientFactory, assert_loopback_url

logger = logging.getLogger("TradingAgent.TimesFMEngine")

_SIDECAR_SPAWN_LOCK = threading.Lock()
_LAST_SIDECAR_SPAWN_TS: float = 0.0
_SIDECAR_SPAWN_COOLDOWN_SECONDS: float = 60.0
_FACADE_MODULE = "monika.infrastructure.ml.timesfm_engine"


def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get(_FACADE_MODULE)
    return getattr(mod, name, default) if mod is not None else default


def get_timesfm_run_dir() -> Path:
    """Return runtime directory for TimesFM sidecar PID/token state."""
    return get_data_dir() / "run" / "timesfm"


def get_timesfm_sidecar_token() -> Optional[str]:
    """Read TimesFM sidecar per-boot bearer token from env override or 0o600 runtime file."""
    env_tok = os.environ.get("MONIKA_TIMESFM_TOKEN", "").strip()
    if env_tok:
        return env_tok
    token_path = get_timesfm_run_dir() / ".sidecar_token"
    try:
        if token_path.is_file():
            tok = token_path.read_text(encoding="utf-8").strip()
            return tok or None
    except OSError:
        return None
    return None


def check_timesfm_sidecar_health(sidecar_url: str = "http://127.0.0.1:8002", timeout: float = 1.0) -> bool:
    """Quick synchronous loopback-validated health check for TimesFM sidecar microservice."""
    try:
        import urllib.request

        assert_loopback_url(sidecar_url)
        url = sidecar_url.rstrip("/") + "/health"
        req = urllib.request.Request(url, headers={"User-Agent": "Monika-TimesFM-Probe/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_timesfm_sidecar_running(
    sidecar_url: str = "http://127.0.0.1:8002",
    wait_seconds: float = 15.0,
    device: str = "cpu",
    model_id: str = "google/timesfm-3.0-pytorch",
    force_in_test: bool = False,
    enabled: bool = True,
) -> bool:
    """
    Ensure the local TimesFM 3.0 Sidecar microservice is running.
    If offline, automatically spawns `scripts/timesfm_sidecar.py` in the background
    with --parent-pid to guarantee clean automatic lifecycle management.
    """
    import subprocess

    global _LAST_SIDECAR_SPAWN_TS

    if not enabled:
        return False

    try:
        assert_loopback_url(sidecar_url)
    except Exception as exc:
        logger.warning(f"[TimesFMEngine] Non-loopback sidecar URL rejected: {exc}")
        return False

    from monika.infrastructure.database.db import is_running_under_test_suite

    if not force_in_test and is_running_under_test_suite():
        return False

    health_fn = _facade_attr("check_timesfm_sidecar_health", check_timesfm_sidecar_health)
    observed_spawn_ts = _LAST_SIDECAR_SPAWN_TS
    if health_fn(sidecar_url, timeout=0.8):
        return True

    from monika.core.paths import get_repo_root

    repo_root = get_repo_root()
    parsed_url = urllib.parse.urlparse(sidecar_url)
    sidecar_host = parsed_url.hostname or "127.0.0.1"
    sidecar_port = str(parsed_url.port or 8002)

    python_exe = sys.executable or "python"
    current_pid = os.getpid()
    cmd = [
        python_exe,
        "-m",
        "monika.infrastructure.ml.timesfm.server",
        "--host",
        sidecar_host,
        "--port",
        sidecar_port,
        "--device",
        device,
        "--model-id",
        model_id,
        "--parent-pid",
        str(current_pid),
    ]

    with _SIDECAR_SPAWN_LOCK:
        if _LAST_SIDECAR_SPAWN_TS != observed_spawn_ts and health_fn(sidecar_url, timeout=0.5):
            return True
        now_mono = time.monotonic()
        if (
            not force_in_test
            and _LAST_SIDECAR_SPAWN_TS > 0.0
            and (now_mono - _LAST_SIDECAR_SPAWN_TS) < _SIDECAR_SPAWN_COOLDOWN_SECONDS
        ):
            logger.debug("[TimesFMEngine] Sidecar spawn throttled within cooldown window.")
            return False
        _LAST_SIDECAR_SPAWN_TS = now_mono

        logger.info(f"[TimesFMEngine] Auto-spawning TimesFM 3.0 Sidecar in background (parent_pid={current_pid})...")

        try:
            spawn_env = dict(os.environ)
            src_root = str(repo_root / "src")
            existing_pp = spawn_env.get("PYTHONPATH", "")
            spawn_env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
            spawn_env["PYTHONUTF8"] = "1"
            if os.name == "nt":
                create_new_process_group = 0x00000200
                detached_process = 0x00000008
                subprocess.Popen(
                    cmd,
                    creationflags=create_new_process_group | detached_process,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    cwd=str(repo_root),
                    env=spawn_env,
                )
            else:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    cwd=str(repo_root),
                    env=spawn_env,
                )

            start_wait = time.perf_counter()
            while time.perf_counter() - start_wait < wait_seconds:
                time.sleep(0.5)
                if health_fn(sidecar_url, timeout=0.5):
                    logger.info("[TimesFMEngine] TimesFM 3.0 Sidecar is alive and healthy.")
                    return True
        except Exception as e:
            logger.warning(f"[TimesFMEngine] Failed to auto-spawn TimesFM sidecar: {e}")

    return False


async def predict_via_sidecar_http(
    sidecar_url: str,
    sidecar_timeout: float,
    context: np.ndarray,
    horizon_steps: int,
    covariates: Optional[Dict[str, pd.Series]] = None,
) -> Optional[Dict[str, List[float]]]:
    """Call isolated out-of-process TimesFM 3.0 HTTP microservice."""
    import aiohttp

    url = sidecar_url.rstrip("/") + "/predict"
    try:
        assert_loopback_url(url)
    except Exception as exc:
        logger.warning(f"[TimesFMEngine] Refusing non-loopback sidecar URL: {exc}")
        return None

    payload: Dict[str, Any] = {
        "context": [float(v) for v in context],
        "horizon": horizon_steps,
        "return_quantiles": True,
    }
    if covariates:
        covar_dict = {
            col: [float(v) for v in s.astype(float).ffill().bfill().dropna()]
            for col, s in covariates.items()
            if col != "timestamp"
        }
        covar_dict = {col: vals for col, vals in covar_dict.items() if vals}
        if covar_dict:
            payload["past_only_covariates"] = covar_dict

    headers: Dict[str, str] = {}
    token_fn = _facade_attr("get_timesfm_sidecar_token", get_timesfm_sidecar_token)
    token = token_fn()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        timeout = aiohttp.ClientTimeout(total=sidecar_timeout)
        client = await HttpClientFactory.get_instance().get_local_session()
        async with client.post(url, json=payload, headers=headers, timeout=timeout) as resp:
            if resp.status == 200:
                data = await resp.json()
                raw_q = data.get("quantiles")
                if isinstance(raw_q, dict) and "q50" in raw_q:
                    return raw_q
                elif isinstance(raw_q, list):
                    q_arr = np.asarray(raw_q)
                    shape = getattr(q_arr, "shape", ())
                    if len(shape) == 2 and shape[1] >= 9:
                        return {f"q{d * 10}": [float(val) for val in q_arr[:, d - 1]] for d in range(1, 10)}
            else:
                text_err = await resp.text()
                logger.warning(f"[TimesFMEngine] Sidecar returned status {resp.status}: {text_err}")
    except TimeoutError:
        logger.warning(f"[TimesFMEngine] Sidecar request timed out after {sidecar_timeout:.1f}s ({url}).")
    except Exception as e:
        logger.warning(f"[TimesFMEngine] Sidecar request failed ({type(e).__name__}: {e}) [{url}].")
    return None


__all__ = [
    "check_timesfm_sidecar_health",
    "ensure_timesfm_sidecar_running",
    "get_timesfm_run_dir",
    "get_timesfm_sidecar_token",
    "predict_via_sidecar_http",
]
