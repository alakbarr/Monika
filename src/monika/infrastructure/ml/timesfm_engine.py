# ==============================================================================
# File: infrastructure/ml/timesfm_engine.py
# ==============================================================================

"""
TimesFM Multivariate Forecasting Engine facade.
Delegates engine, sidecar lifecycle, and quantile math to
`monika.infrastructure.ml.timesfm`.
"""

from monika.infrastructure.ml.timesfm import (
    TimesFMEngine,
    _ORIGINAL_GET_MODEL_FUNC,
    check_timesfm_sidecar_health,
    check_timesfm_sidecar_ready,
    ensure_timesfm_sidecar_running,
    get_timesfm_run_dir,
    get_timesfm_sidecar_log_path,
    get_timesfm_sidecar_token,
    is_sidecar_circuit_open,
    reset_sidecar_circuit,
    stop_timesfm_sidecar,
    trip_sidecar_circuit,
)

__all__ = [
    "TimesFMEngine",
    "_ORIGINAL_GET_MODEL_FUNC",
    "check_timesfm_sidecar_health",
    "check_timesfm_sidecar_ready",
    "ensure_timesfm_sidecar_running",
    "get_timesfm_run_dir",
    "get_timesfm_sidecar_log_path",
    "get_timesfm_sidecar_token",
    "is_sidecar_circuit_open",
    "reset_sidecar_circuit",
    "stop_timesfm_sidecar",
    "trip_sidecar_circuit",
]
