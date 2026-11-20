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
    ensure_timesfm_sidecar_running,
    get_timesfm_run_dir,
    get_timesfm_sidecar_token,
)

__all__ = [
    "TimesFMEngine",
    "_ORIGINAL_GET_MODEL_FUNC",
    "check_timesfm_sidecar_health",
    "ensure_timesfm_sidecar_running",
    "get_timesfm_run_dir",
    "get_timesfm_sidecar_token",
]
