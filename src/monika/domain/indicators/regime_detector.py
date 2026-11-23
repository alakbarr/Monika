"""
Schmitt-Trigger Regime Detector: Stateful hysteresis-based market regime classification.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime
from enum import Enum
from typing import Optional

import numpy as np
import pandas as pd

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger(__name__)


class RegimeState(str, Enum):
    DIVERSIFIED = "diversified"  # Normal market: full position sizing & multi-pair diversification
    FUSED = "fused"  # Systemic crisis/high contagion: reduce heat, widen SL, limit concurrent


class SchmittRegimeDetector(metaclass=ContainerSingletonMeta):
    """
    Hysteresis-based regime detector preventing classification whipsaw.

    Uses dual-threshold Schmitt trigger on directional cross-asset positive
    correlation edge density:
    - DIVERSIFIED -> FUSED: density crosses UP through enter_fused (default 0.65).
    - FUSED -> DIVERSIFIED: density crosses DOWN through exit_fused (default 0.45).
    - Between 0.45 and 0.65: maintains current state (hysteresis band).

    Fail-closed contract:
    - Missing, insufficient, constant/frozen, or non-finite returns matrices yield
      NaN edge density and NEVER disarm an active FUSED crisis state.
    """

    def __init__(
        self,
        enter_fused: float = 0.65,
        exit_fused: float = 0.45,
        correlation_window: int = 60,
        pair_threshold: float = 0.70,
    ):
        self.enter_fused = enter_fused
        self.exit_fused = exit_fused
        self.corr_window = correlation_window
        self.pair_threshold = pair_threshold
        self._state: RegimeState = RegimeState.DIVERSIFIED
        self._last_density: float = 0.0
        self._last_updated_at: Optional[datetime] = None

    @property
    def state(self) -> RegimeState:
        return self._state

    @property
    def last_density(self) -> float:
        return self._last_density

    @property
    def last_updated_at(self) -> Optional[datetime]:
        return self._last_updated_at

    def is_stale(self, now: Optional[datetime] = None, max_age_seconds: float = 14400.0) -> bool:
        """Return True when regime detector has no recent valid observation or explicit `now` is absent."""
        if self._last_updated_at is None or now is None:
            return True
        age = (now - self._last_updated_at).total_seconds()
        return age > max_age_seconds

    def compute_edge_density(self, returns_matrix: pd.DataFrame) -> float:
        """
        Compute proportion of unique asset pairs with directional positive
        correlation >= pair_threshold.

        Returns NaN (fail-closed signal) if input is empty, has insufficient
        observations, < 2 assets, contains non-finite values, or has frozen zero-variance
        assets.
        """
        min_obs = min(10, self.corr_window)
        if returns_matrix is None or not isinstance(returns_matrix, pd.DataFrame):
            return float("nan")
        if returns_matrix.shape[1] < 2:
            return float("nan")

        recent = returns_matrix.iloc[-self.corr_window :]
        mat_arr = recent.to_numpy(dtype=float)
        if len(mat_arr) < min_obs or not np.all(np.isfinite(mat_arr)):
            # Drop leading NaN rows cleanly (e.g. row 0 from pct_change), then re-verify
            recent_clean = recent.dropna(how="any")
            if len(recent_clean) < min_obs or recent_clean.shape[1] < 2:
                return float("nan")
            mat_arr = recent_clean.to_numpy(dtype=float)
            if not np.all(np.isfinite(mat_arr)):
                return float("nan")
        else:
            recent_clean = recent

        # Fast path: Native Rust correlation edge density kernel
        try:
            from monika.core.native.rust_bridge import correlation_edge_density_f64

            rust_dens = correlation_edge_density_f64(mat_arr, threshold=self.pair_threshold)
            if rust_dens is not None and math.isfinite(rust_dens):
                return float(rust_dens)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            logger.debug(f"[SchmittRegime] Rust correlation kernel unavailable, using NumPy: {exc}")

        # Exact NumPy fallback matching directional Rust kernel
        stds = np.std(mat_arr, axis=0, ddof=1)
        if np.any(stds <= 1e-12):
            return float("nan")

        corr_matrix = np.corrcoef(mat_arr, rowvar=False)
        n_assets = mat_arr.shape[1]
        mask = np.triu(np.ones((n_assets, n_assets), dtype=bool), k=1)
        pair_corrs = corr_matrix[mask]

        if len(pair_corrs) == 0 or not np.all(np.isfinite(pair_corrs)):
            return float("nan")

        high_corr_count = int(np.sum(pair_corrs >= self.pair_threshold))
        return float(high_corr_count / len(pair_corrs))

    def update(
        self,
        returns_matrix: pd.DataFrame,
        as_of: Optional[datetime] = None,
    ) -> RegimeState:
        """
        Update regime state from returns matrix via Schmitt trigger.

        Fail-closed: when edge density cannot be computed (NaN), preserves the
        current state so data dropouts NEVER disarm an active FUSED crisis state.
        """
        density = self.compute_edge_density(returns_matrix)
        if not math.isfinite(density):
            logger.warning(
                f"[SchmittRegime] Invalid/insufficient returns matrix during update; "
                f"preserving state={self._state.value} (fail-closed)"
            )
            return self._state

        self._last_density = density
        if as_of is not None:
            self._last_updated_at = as_of

        if self._state == RegimeState.DIVERSIFIED and density >= self.enter_fused:
            self._state = RegimeState.FUSED
            logger.warning(
                f"[SchmittRegime] Regime transition: DIVERSIFIED -> FUSED (density={density:.2f} >= {self.enter_fused})"
            )
        elif self._state == RegimeState.FUSED and density <= self.exit_fused:
            self._state = RegimeState.DIVERSIFIED
            logger.info(
                f"[SchmittRegime] Regime transition: FUSED -> DIVERSIFIED (density={density:.2f} <= {self.exit_fused})"
            )

        return self._state

    _singleton_key = "singleton:regime_detector"

    @classmethod
    def get_instance(cls) -> "SchmittRegimeDetector":
        return resolve_container_singleton("singleton:regime_detector", cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton("singleton:regime_detector")


def get_schmitt_regime_detector() -> SchmittRegimeDetector:
    return SchmittRegimeDetector.get_instance()
