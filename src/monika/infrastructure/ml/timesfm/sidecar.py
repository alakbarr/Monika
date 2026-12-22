# ==============================================================================
# File: infrastructure/ml/timesfm/sidecar.py
# ==============================================================================

"""TimesFM 3.0 out-of-process sidecar lifecycle, token management, and HTTP client."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, List, Optional, TextIO
import urllib.parse

import numpy as np
import pandas as pd

from monika.core.paths import get_data_dir
from monika.core.primitives.memory_guard import has_sufficient_host_memory
from monika.infrastructure.network.http_client_factory import HttpClientFactory, assert_loopback_url

logger = logging.getLogger("TradingAgent.TimesFMEngine")

_SIDECAR_SPAWN_LOCK = threading.Lock()
_OWNED_SIDECAR_TARGET: Optional[tuple[str, Optional[int]]] = None
_LAST_SIDECAR_SPAWN_TS: float = 0.0
_SIDECAR_SPAWN_COOLDOWN_SECONDS: float = 60.0
_SIDECAR_MAX_SPAWN_COOLDOWN_SECONDS: float = 1800.0
_CONSECUTIVE_SPAWN_FAILURES: int = 0
_SIDECAR_CIRCUIT_LOCK = threading.Lock()
_SIDECAR_UNAVAILABLE_UNTIL: dict[str, float] = {}
_SIDECAR_CIRCUIT_COOLDOWN_SECONDS: float = 60.0
_SIDECAR_MAX_LOG_BYTES: int = 5 * 1024 * 1024
_DEFAULT_MIN_AVAILABLE_RAM_MB: float = 768.0
_DEFAULT_MIN_COMMIT_FREE_MB: float = 3584.0
_FACADE_MODULE = "monika.infrastructure.ml.timesfm_engine"


def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get(_FACADE_MODULE)
    return getattr(mod, name, default) if mod is not None else default


def _normalize_sidecar_key(sidecar_url: str) -> str:
    return sidecar_url.strip().rstrip("/").lower()


def is_sidecar_circuit_open(sidecar_url: str = "http://127.0.0.1:8002") -> bool:
    """Return True while sidecar HTTP circuit breaker is cooling after connection/load failures."""
    key = _normalize_sidecar_key(sidecar_url)
    with _SIDECAR_CIRCUIT_LOCK:
        until = _SIDECAR_UNAVAILABLE_UNTIL.get(key, 0.0)
        if until <= time.monotonic():
            _SIDECAR_UNAVAILABLE_UNTIL.pop(key, None)
            return False
        return True


def trip_sidecar_circuit(
    sidecar_url: str = "http://127.0.0.1:8002",
    cooldown_seconds: float = _SIDECAR_CIRCUIT_COOLDOWN_SECONDS,
) -> None:
    """Open the sidecar circuit breaker for `cooldown_seconds` to prevent request storms."""
    key = _normalize_sidecar_key(sidecar_url)
    with _SIDECAR_CIRCUIT_LOCK:
        _SIDECAR_UNAVAILABLE_UNTIL[key] = max(
            _SIDECAR_UNAVAILABLE_UNTIL.get(key, 0.0),
            time.monotonic() + max(1.0, float(cooldown_seconds)),
        )


def reset_sidecar_circuit(sidecar_url: Optional[str] = None) -> None:
    """Reset sidecar circuit breaker (and spawn failure counter when resetting globally)."""
    global _CONSECUTIVE_SPAWN_FAILURES
    with _SIDECAR_CIRCUIT_LOCK:
        if sidecar_url is None:
            _SIDECAR_UNAVAILABLE_UNTIL.clear()
        else:
            _SIDECAR_UNAVAILABLE_UNTIL.pop(_normalize_sidecar_key(sidecar_url), None)
    if sidecar_url is None:
        with _SIDECAR_SPAWN_LOCK:
            _CONSECUTIVE_SPAWN_FAILURES = 0


def get_timesfm_run_dir() -> Path:
    """Return runtime directory for TimesFM sidecar PID/token state."""
    return get_data_dir() / "run" / "timesfm"


def get_timesfm_sidecar_log_path() -> Path:
    """Return bounded log path for TimesFM sidecar stdout/stderr diagnostics."""
    return get_timesfm_run_dir() / "sidecar.log"


def _open_sidecar_log_handle(in_test_suite: bool) -> tuple[Optional[TextIO], Optional[Path]]:
    """Open bounded append handle for sidecar logs (returns `(None, None)` when unredirected in tests)."""
    if in_test_suite and not os.environ.get("MONIKA_DATA_DIR", "").strip():
        return None, None
    try:
        log_path = get_timesfm_sidecar_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if (log_path.is_file() and log_path.stat().st_size > _SIDECAR_MAX_LOG_BYTES) else "a"
        handle = open(log_path, mode, encoding="utf-8", errors="replace")
        return handle, log_path
    except OSError, NotImplementedError:
        return None, None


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


def check_timesfm_sidecar_ready(sidecar_url: str = "http://127.0.0.1:8002", timeout: float = 1.0) -> tuple[bool, str]:
    """Probe sidecar `/health` and report `(ready_for_predict, state_label)`."""
    try:
        import urllib.request

        assert_loopback_url(sidecar_url)
        url = sidecar_url.rstrip("/") + "/health"
        req = urllib.request.Request(url, headers={"User-Agent": "Monika-TimesFM-Probe/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False, f"http_{resp.status}"
            raw_body = resp.read()
            if not raw_body:
                return True, "ok"
            payload = json.loads(raw_body.decode("utf-8", errors="replace"))
            if isinstance(payload, dict) and payload.get("model_loaded") is False:
                status = str(payload.get("status") or "loading")
                return False, status
            return True, "ok"
    except Exception:
        return False, "unreachable"


def _compute_spawn_cooldown(consecutive_failures: int) -> float:
    """Compute exponential crash-loop backoff in seconds (60s -> 1800s)."""
    if consecutive_failures <= 1:
        return _SIDECAR_SPAWN_COOLDOWN_SECONDS
    exp = min(consecutive_failures - 1, 5)
    return min(_SIDECAR_SPAWN_COOLDOWN_SECONDS * (2**exp), _SIDECAR_MAX_SPAWN_COOLDOWN_SECONDS)


def ensure_timesfm_sidecar_running(
    sidecar_url: str = "http://127.0.0.1:8002",
    wait_seconds: float = 15.0,
    device: str = "cpu",
    model_id: str = "google/timesfm-3.0-pytorch",
    force_in_test: bool = False,
    enabled: bool = True,
    min_available_ram_mb: float = _DEFAULT_MIN_AVAILABLE_RAM_MB,
    min_commit_free_mb: float = _DEFAULT_MIN_COMMIT_FREE_MB,
) -> bool:
    """
    Ensure the local TimesFM 3.0 Sidecar microservice is running.
    Guards against host OOM/commit exhaustion, captures sidecar stderr/stdout to a
    bounded log file, detects early process crashes via `proc.poll()`, and applies
    exponential backoff on repeated spawn failures.
    """
    import subprocess

    global _LAST_SIDECAR_SPAWN_TS, _CONSECUTIVE_SPAWN_FAILURES

    if not enabled:
        return False

    try:
        assert_loopback_url(sidecar_url)
    except Exception as exc:
        logger.warning(f"[TimesFMEngine] Non-loopback sidecar URL rejected: {exc}")
        return False

    from monika.infrastructure.database.db import is_running_under_test_suite

    in_test_suite = is_running_under_test_suite()
    if not force_in_test and in_test_suite:
        return False

    health_fn = _facade_attr("check_timesfm_sidecar_health", check_timesfm_sidecar_health)
    observed_spawn_ts = _LAST_SIDECAR_SPAWN_TS
    if health_fn(sidecar_url, timeout=0.8):
        with _SIDECAR_SPAWN_LOCK:
            _CONSECUTIVE_SPAWN_FAILURES = 0
        reset_sidecar_circuit(sidecar_url)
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
            _CONSECUTIVE_SPAWN_FAILURES = 0
            reset_sidecar_circuit(sidecar_url)
            return True
        now_mono = time.monotonic()
        effective_cooldown = _compute_spawn_cooldown(_CONSECUTIVE_SPAWN_FAILURES)
        if (
            not force_in_test
            and _LAST_SIDECAR_SPAWN_TS > 0.0
            and (now_mono - _LAST_SIDECAR_SPAWN_TS) < effective_cooldown
        ):
            logger.debug(f"[TimesFMEngine] Sidecar spawn throttled within cooldown window ({effective_cooldown:.0f}s).")
            return False

        mem_ok, mem_snap = has_sufficient_host_memory(
            min_available_ram_mb=min_available_ram_mb,
            min_commit_free_mb=min_commit_free_mb,
        )
        if not mem_ok:
            _LAST_SIDECAR_SPAWN_TS = now_mono
            _CONSECUTIVE_SPAWN_FAILURES += 1
            next_cd = _compute_spawn_cooldown(_CONSECUTIVE_SPAWN_FAILURES)
            trip_sidecar_circuit(sidecar_url, cooldown_seconds=next_cd)
            logger.warning(
                "[TimesFMEngine] Deferring TimesFM 3.0 Sidecar auto-spawn due to low host memory headroom "
                f"(avail_ram={mem_snap.available_ram_mb:.0f} MB < {min_available_ram_mb:.0f} MB or "
                f"commit_free={mem_snap.commit_free_mb:.0f} MB < {min_commit_free_mb:.0f} MB, "
                f"commit_used={mem_snap.commit_percent:.0f}%; retry after {next_cd:.0f}s)."
            )
            return False

        _LAST_SIDECAR_SPAWN_TS = now_mono
        logger.info(f"[TimesFMEngine] Auto-spawning TimesFM 3.0 Sidecar in background (parent_pid={current_pid})...")

        log_handle, log_path = _open_sidecar_log_handle(in_test_suite)
        io_target: Any = log_handle if log_handle is not None else subprocess.DEVNULL
        try:
            spawn_env = dict(os.environ)
            src_root = str(repo_root / "src")
            existing_pp = spawn_env.get("PYTHONPATH", "")
            spawn_env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
            spawn_env["PYTHONUTF8"] = "1"
            if os.name == "nt":
                create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                create_new_process_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                proc = subprocess.Popen(
                    cmd,
                    creationflags=create_no_window | create_new_process_group,
                    stdout=io_target,
                    stderr=io_target,
                    stdin=subprocess.DEVNULL,
                    cwd=str(repo_root),
                    env=spawn_env,
                )
            else:
                proc = subprocess.Popen(
                    cmd,
                    stdout=io_target,
                    stderr=io_target,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    cwd=str(repo_root),
                    env=spawn_env,
                )

            spawned_pid = getattr(proc, "pid", None)
            global _OWNED_SIDECAR_TARGET
            _OWNED_SIDECAR_TARGET = (
                sidecar_url.strip().rstrip("/"),
                spawned_pid if isinstance(spawned_pid, int) else None,
            )

            start_wait = time.perf_counter()
            while time.perf_counter() - start_wait < wait_seconds:
                time.sleep(0.5)
                if health_fn(sidecar_url, timeout=0.5):
                    _CONSECUTIVE_SPAWN_FAILURES = 0
                    reset_sidecar_circuit(sidecar_url)
                    logger.info("[TimesFMEngine] TimesFM 3.0 Sidecar is alive and healthy.")
                    return True
                exit_code = proc.poll()
                if isinstance(exit_code, int):
                    _CONSECUTIVE_SPAWN_FAILURES += 1
                    next_cd = _compute_spawn_cooldown(_CONSECUTIVE_SPAWN_FAILURES)
                    trip_sidecar_circuit(sidecar_url, cooldown_seconds=next_cd)
                    log_hint = f" (see {log_path})" if log_path is not None else ""
                    logger.error(
                        f"[TimesFMEngine] TimesFM 3.0 Sidecar exited prematurely during startup "
                        f"(exit_code={exit_code}, failure #{_CONSECUTIVE_SPAWN_FAILURES}, "
                        f"backoff={next_cd:.0f}s){log_hint}."
                    )
                    return False

            _CONSECUTIVE_SPAWN_FAILURES += 1
            next_cd = _compute_spawn_cooldown(_CONSECUTIVE_SPAWN_FAILURES)
            trip_sidecar_circuit(sidecar_url, cooldown_seconds=min(next_cd, 60.0))
        except Exception as e:
            _CONSECUTIVE_SPAWN_FAILURES += 1
            next_cd = _compute_spawn_cooldown(_CONSECUTIVE_SPAWN_FAILURES)
            trip_sidecar_circuit(sidecar_url, cooldown_seconds=next_cd)
            logger.warning(f"[TimesFMEngine] Failed to auto-spawn TimesFM sidecar: {e}")
        finally:
            if log_handle is not None:
                try:
                    log_handle.close()
                except OSError as exc:
                    logger.debug("[TimesFM] Sidecar log handle close skipped: %s", exc)

    return False


def _terminate_timesfm_pid(owned_pid: Optional[int]) -> bool:
    """Terminate a verified TimesFM sidecar process tree using psutil (no console flash)."""
    run_dir = get_timesfm_run_dir()
    pid_path = run_dir / ".sidecar.pid"
    token_path = run_dir / ".sidecar_token"
    candidate_pid: Optional[int] = None
    if pid_path.is_file():
        try:
            candidate_pid = int(pid_path.read_text(encoding="utf-8").strip())
        except OSError, ValueError:
            candidate_pid = None
    if candidate_pid is None:
        candidate_pid = owned_pid

    killed = False
    if candidate_pid is not None and candidate_pid > 0 and candidate_pid != os.getpid():
        try:
            import psutil

            proc = psutil.Process(candidate_pid)
            cmdline = " ".join(proc.cmdline()).lower()
            if "timesfm" in cmdline:
                for child in proc.children(recursive=True):
                    try:
                        child.terminate()
                    except psutil.Error:
                        continue
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except psutil.TimeoutExpired:
                    proc.kill()
                killed = True
            else:
                logger.warning(
                    "[TimesFMEngine] Refusing PID %d cleanup: cmdline is not TimesFM sidecar.",
                    candidate_pid,
                )
        except Exception as exc:
            logger.debug("[TimesFMEngine] Sidecar PID %s cleanup skipped: %s", candidate_pid, exc)

    if killed:
        pid_path.unlink(missing_ok=True)
        token_path.unlink(missing_ok=True)
    return killed


def stop_timesfm_sidecar(
    sidecar_url: Optional[str] = None,
    *,
    only_if_owned: bool = True,
    timeout: float = 3.0,
) -> bool:
    """Gracefully stop the local TimesFM 3.0 Sidecar (HTTP shutdown -> verified PID fallback)."""
    global _OWNED_SIDECAR_TARGET

    with _SIDECAR_SPAWN_LOCK:
        owned = _OWNED_SIDECAR_TARGET
        if only_if_owned and owned is None:
            return False
        target_url = (sidecar_url or (owned[0] if owned is not None else "http://127.0.0.1:8002")).strip().rstrip("/")
        owned_pid = owned[1] if owned is not None and target_url == owned[0] else None

    try:
        assert_loopback_url(target_url)
    except Exception as exc:
        logger.warning(f"[TimesFMEngine] Refusing non-loopback sidecar shutdown URL: {exc}")
        return False

    import urllib.request

    token_fn = _facade_attr("get_timesfm_sidecar_token", get_timesfm_sidecar_token)
    token = token_fn()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    shutdown_url = f"{target_url}/shutdown"

    try:
        req = urllib.request.Request(shutdown_url, method="POST", headers=headers, data=b"")
        with urllib.request.urlopen(req, timeout=min(max(timeout, 0.5), 3.0)):
            pass
    except Exception as exc:
        logger.debug("[TimesFMEngine] Sidecar HTTP shutdown notice for %s: %s", target_url, exc)

    health_fn = _facade_attr("check_timesfm_sidecar_health", check_timesfm_sidecar_health)
    deadline = time.monotonic() + max(timeout, 0.0)
    stopped = not health_fn(target_url, timeout=0.5)
    while not stopped and time.monotonic() < deadline:
        time.sleep(0.15)
        stopped = not health_fn(target_url, timeout=0.5)

    if not stopped:
        stopped = _terminate_timesfm_pid(owned_pid)

    if owned is not None and owned[0] == target_url:
        with _SIDECAR_SPAWN_LOCK:
            if _OWNED_SIDECAR_TARGET == owned:
                _OWNED_SIDECAR_TARGET = None
    return stopped


def _serialize_causal_covariates(covariates: Optional[Dict[str, pd.Series]]) -> Optional[Dict[str, List[float]]]:
    """Serialize covariates using forward-fill ONLY (zero backward fill / leading lookahead)."""
    if not covariates:
        return None
    covar_dict: Dict[str, List[float]] = {}
    for col, s in covariates.items():
        if col == "timestamp":
            continue
        filled = s.astype(float).ffill()
        if filled.isna().any():
            continue
        vals = [float(v) for v in filled]
        if vals and all(np.isfinite(vals)):
            covar_dict[col] = vals
    return covar_dict or None


def _should_block_live_http_in_test(force_in_test: bool) -> bool:
    if force_in_test:
        return False
    from monika.infrastructure.database.db import is_running_under_test_suite

    if not is_running_under_test_suite():
        return False
    return type(HttpClientFactory.get_instance()) is HttpClientFactory


_MAX_CLIENT_BATCH_ITEMS = 32


async def predict_via_sidecar_http(
    sidecar_url: str,
    sidecar_timeout: float,
    context: np.ndarray,
    horizon_steps: int,
    covariates: Optional[Dict[str, pd.Series]] = None,
    *,
    past_only_covariates: Optional[Dict[str, List[float]]] = None,
    past_future_covariates: Optional[List[List[float]]] = None,
    padding_mode: str = "none",
    use_linear_detrending: bool = False,
    use_znorm: bool = False,
    make_positive: bool = False,
    use_symmetric_averaging: bool = False,
    force_in_test: bool = False,
) -> Optional[Dict[str, List[float]]]:
    """Call isolated out-of-process TimesFM 3.0 HTTP microservice with 401 token-refresh retry."""
    import aiohttp

    url = sidecar_url.rstrip("/") + "/predict"
    try:
        assert_loopback_url(url)
    except Exception as exc:
        logger.warning(f"[TimesFMEngine] Refusing non-loopback sidecar URL: {exc}")
        return None

    if _should_block_live_http_in_test(force_in_test):
        return None

    ctx_arr = np.asarray(context, dtype=np.float64)
    if ctx_arr.size < 10 or not bool(np.all(np.isfinite(ctx_arr))):
        logger.warning("[TimesFMEngine] Rejecting invalid or non-finite context before sidecar HTTP POST.")
        return None

    payload: Dict[str, Any] = {
        "context": [float(v) for v in ctx_arr],
        "horizon": horizon_steps,
        "return_quantiles": True,
        "use_linear_detrending": bool(use_linear_detrending),
        "use_znorm": bool(use_znorm),
        "make_positive": bool(make_positive),
        "use_symmetric_averaging": bool(use_symmetric_averaging),
    }
    covar_dict = past_only_covariates if past_only_covariates is not None else _serialize_causal_covariates(covariates)
    if covar_dict:
        payload["past_only_covariates"] = covar_dict
    if padding_mode == "edge":
        payload["padding_mode"] = "edge"
    if past_future_covariates:
        pf_rows: List[List[float]] = []
        for row in past_future_covariates:
            arr_r = np.asarray(row, dtype=np.float64)
            if arr_r.size == 0 or not bool(np.all(np.isfinite(arr_r))):
                logger.warning("[TimesFMEngine] Rejecting non-finite past_future_covariates before sidecar POST.")
                return None
            pf_rows.append([float(v) for v in arr_r])
        payload["past_future_covariates"] = pf_rows

    token_fn = _facade_attr("get_timesfm_sidecar_token", get_timesfm_sidecar_token)
    token = token_fn()
    try:
        timeout = aiohttp.ClientTimeout(total=sidecar_timeout)
        client = await HttpClientFactory.get_instance().get_local_session()
        token_retried = False
        while True:
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            async with client.post(url, json=payload, headers=headers, timeout=timeout) as resp:
                if resp.status == 200:
                    reset_sidecar_circuit(sidecar_url)
                    data = await resp.json()
                    raw_q = data.get("quantiles")
                    if isinstance(raw_q, dict) and "q50" in raw_q:
                        return raw_q
                    if isinstance(raw_q, list):
                        q_arr = np.asarray(raw_q)
                        shape = getattr(q_arr, "shape", ())
                        if len(shape) == 2 and shape[1] >= 9:
                            return {f"q{d * 10}": [float(val) for val in q_arr[:, d - 1]] for d in range(1, 10)}
                    return None
                if resp.status == 401 and not token_retried:
                    refreshed = token_fn()
                    if refreshed and refreshed != token:
                        token = refreshed
                        token_retried = True
                        continue
                text_err = await resp.text()
                if resp.status in (401, 503):
                    trip_sidecar_circuit(sidecar_url, cooldown_seconds=30.0 if resp.status == 401 else 15.0)
                logger.warning(f"[TimesFMEngine] Sidecar returned status {resp.status}: {text_err}")
                return None
    except TimeoutError:
        trip_sidecar_circuit(sidecar_url, cooldown_seconds=30.0)
        logger.warning(f"[TimesFMEngine] Sidecar request timed out after {sidecar_timeout:.1f}s ({url}).")
    except Exception as e:
        trip_sidecar_circuit(sidecar_url)
        logger.warning(f"[TimesFMEngine] Sidecar request failed ({type(e).__name__}: {e}) [{url}].")
    return None


async def predict_batch_via_sidecar_http(
    sidecar_url: str,
    sidecar_timeout: float,
    items: List[Dict[str, Any]],
    *,
    force_in_test: bool = False,
) -> Optional[List[Dict[str, List[float]]]]:
    """Call TimesFM sidecar `/predict_batch` in bounded <=32-item chunks, with clean 404 fallback."""
    import aiohttp

    if not items:
        return []
    url = sidecar_url.rstrip("/") + "/predict_batch"
    try:
        assert_loopback_url(url)
    except Exception as exc:
        logger.warning(f"[TimesFMEngine] Refusing non-loopback sidecar batch URL: {exc}")
        return None
    if _should_block_live_http_in_test(force_in_test):
        return None

    token_fn = _facade_attr("get_timesfm_sidecar_token", get_timesfm_sidecar_token)
    token = token_fn()
    assembled: List[Dict[str, List[float]]] = []
    use_fallback_predict = False
    try:
        timeout = aiohttp.ClientTimeout(total=sidecar_timeout)
        client = await HttpClientFactory.get_instance().get_local_session()
        for start in range(0, len(items), _MAX_CLIENT_BATCH_ITEMS):
            chunk = items[start : start + _MAX_CLIENT_BATCH_ITEMS]
            chunk_results: List[Dict[str, List[float]]] = []
            token_retried = False
            while True:
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                async with client.post(url, json={"items": chunk}, headers=headers, timeout=timeout) as resp:
                    if resp.status == 200:
                        reset_sidecar_circuit(sidecar_url)
                        data = await resp.json()
                        raw_results = data.get("results")
                        if isinstance(raw_results, list) and len(raw_results) == len(chunk):
                            chunk_results = raw_results
                            break
                        return None
                    if resp.status == 401 and not token_retried:
                        refreshed = token_fn()
                        if refreshed and refreshed != token:
                            token = refreshed
                            token_retried = True
                            continue
                    if resp.status == 404:
                        use_fallback_predict = True
                        break
                    text_err = await resp.text()
                    if resp.status in (401, 503):
                        trip_sidecar_circuit(sidecar_url, cooldown_seconds=30.0 if resp.status == 401 else 15.0)
                    logger.warning(f"[TimesFMEngine] Sidecar batch returned status {resp.status}: {text_err}")
                    return None
            if use_fallback_predict:
                break
            assembled.extend(chunk_results)
    except TimeoutError:
        trip_sidecar_circuit(sidecar_url, cooldown_seconds=30.0)
        logger.warning(f"[TimesFMEngine] Sidecar batch timed out after {sidecar_timeout:.1f}s ({url}).")
        return None
    except Exception as e:
        trip_sidecar_circuit(sidecar_url)
        logger.warning(f"[TimesFMEngine] Sidecar batch failed ({type(e).__name__}: {e}) [{url}].")
        return None

    if not use_fallback_predict:
        return assembled

    fallback_out: List[Dict[str, List[float]]] = []
    for item in items:
        if "context" not in item:
            return None
        res_q = await predict_via_sidecar_http(
            sidecar_url,
            sidecar_timeout,
            np.asarray(item["context"], dtype=np.float64),
            int(item.get("horizon", 24)),
            past_only_covariates=item.get("past_only_covariates"),
            past_future_covariates=item.get("past_future_covariates"),
            padding_mode=str(item.get("padding_mode", "none")),
            use_linear_detrending=bool(item.get("use_linear_detrending", False)),
            use_znorm=bool(item.get("use_znorm", False)),
            make_positive=bool(item.get("make_positive", False)),
            use_symmetric_averaging=bool(item.get("use_symmetric_averaging", False)),
            force_in_test=force_in_test,
        )
        if res_q is None:
            return None
        fallback_out.append(res_q)
    return fallback_out


__all__ = [
    "check_timesfm_sidecar_health",
    "check_timesfm_sidecar_ready",
    "ensure_timesfm_sidecar_running",
    "get_timesfm_run_dir",
    "get_timesfm_sidecar_log_path",
    "get_timesfm_sidecar_token",
    "is_sidecar_circuit_open",
    "predict_batch_via_sidecar_http",
    "predict_via_sidecar_http",
    "reset_sidecar_circuit",
    "stop_timesfm_sidecar",
    "trip_sidecar_circuit",
]
