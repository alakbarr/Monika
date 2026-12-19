"""Modular TimesFM 3.0 forecasting package."""

from monika.infrastructure.ml.timesfm.engine import TimesFMEngine, _ORIGINAL_GET_MODEL_FUNC
from monika.infrastructure.ml.timesfm.quantiles import (
    compute_metrics_from_quantiles,
    generate_statistical_quantiles,
)
from monika.infrastructure.ml.timesfm.repository import (
    fetch_latest_neural_forecast,
    fetch_multivariate_series,
    get_baseline_atr,
    save_neural_forecast,
)
from monika.infrastructure.ml.timesfm.sidecar import (
    check_timesfm_sidecar_health,
    check_timesfm_sidecar_ready,
    ensure_timesfm_sidecar_running,
    get_timesfm_run_dir,
    get_timesfm_sidecar_log_path,
    get_timesfm_sidecar_token,
    is_sidecar_circuit_open,
    predict_via_sidecar_http,
    reset_sidecar_circuit,
    stop_timesfm_sidecar,
    trip_sidecar_circuit,
)

__all__ = [
    "TimesFMEngine",
    "_ORIGINAL_GET_MODEL_FUNC",
    "check_timesfm_sidecar_health",
    "check_timesfm_sidecar_ready",
    "compute_metrics_from_quantiles",
    "ensure_timesfm_sidecar_running",
    "fetch_latest_neural_forecast",
    "fetch_multivariate_series",
    "generate_statistical_quantiles",
    "get_baseline_atr",
    "get_timesfm_run_dir",
    "get_timesfm_sidecar_log_path",
    "get_timesfm_sidecar_token",
    "is_sidecar_circuit_open",
    "predict_via_sidecar_http",
    "reset_sidecar_circuit",
    "save_neural_forecast",
    "stop_timesfm_sidecar",
    "trip_sidecar_circuit",
]
