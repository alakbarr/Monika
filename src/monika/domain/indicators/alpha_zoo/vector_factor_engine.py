# ==============================================================================
# File: indicators/alpha_zoo/vector_factor_engine.py
# Pure Domain Vectorized Alpha Factor Evaluation Engine
# ==============================================================================

"""
Pure Domain Vectorized Alpha Factor Engine.

Evaluates strictly causal, 1D-compatible alpha factors on single-asset OHLCV
bars using ``FactorRegistry`` with strict NaN/warmup enforcement. Preserves
separation between directional alpha signals and unsigned volatility regime
signals, and contains zero filesystem JSON or database I/O.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.native.rust_bridge import QLIB158_FACTOR_INDEX, qlib158_batch_f64
import pandas as pd

from monika.domain.indicators.alpha_zoo.meta import AlphaCategory, AlphaMeta
from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class FactorSignal:
    """Individual alpha factor evaluation result."""

    factor_id: str
    name: str
    category: str
    raw_value: float
    z_score: float
    signal: float  # Directional signal in [-1.0, 1.0], or unsigned magnitude in [0, 1] for volatility factors
    direction: str  # "positive_bullish", "positive_bearish", "neutral_volatility"
    formula_latex: str = ""
    description: str = ""


@dataclass(slots=True)
class VectorFactorResult:
    """Aggregated multi-factor consensus output for an asset bar."""

    symbol: str
    regime: str
    composite_alpha_score: float  # Calibrated directional consensus in [-1.0, 1.0]
    factor_count: int
    top_factors: List[FactorSignal] = field(default_factory=list)
    volatility_regime_score: float = 0.0  # Separate unsigned volatility intensity in [0.0, 1.0]
    calculated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_prompt_context(self) -> str:
        """Format balanced, non-biased quantitative telemetry for LLM reasoning."""
        if not self.top_factors and self.factor_count == 0:
            return f"Quantitative Alpha Consensus for {self.symbol}: Insufficient data for factor evaluation."

        sentiment = (
            "BULLISH"
            if self.composite_alpha_score > 0.15
            else ("BEARISH" if self.composite_alpha_score < -0.15 else "NEUTRAL")
        )
        lines = [
            f"--- [QUANTITATIVE ALPHA FACTOR ENGINE: {self.symbol}] ---",
            (
                f"Market Regime: {self.regime.upper()} | Directional Consensus: "
                f"{self.composite_alpha_score:+.3f} ({sentiment}) | Volatility Intensity: {self.volatility_regime_score:.3f}"
            ),
            f"Evaluated Causal 1D Factors ({self.factor_count} active; showing top {len(self.top_factors)} by |z|):",
        ]
        for f in self.top_factors:
            sig_str = f"{f.signal:+.2f}" if f.direction != "neutral_volatility" else f"{f.signal:.2f} [vol]"
            lines.append(f"  * {f.name} ({f.category}): z-score={f.z_score:+.2f}, signal={sig_str} | {f.description}")
        lines.append(
            f"Statistical Calibration: Directional mean across {self.factor_count} valid causal factors = "
            f"{self.composite_alpha_score:+.3f} (no directional bonus applied)."
        )
        lines.append("-------------------------------------------------------------")
        return "\n".join(lines)


class VectorFactorEngine(metaclass=ContainerSingletonMeta):
    """In-memory batch execution engine for strictly causal 1D alpha factors."""

    REGIME_CATEGORY_MAP: Dict[str, List[AlphaCategory]] = {
        "trending": ["momentum", "trend", "structural"],
        "trend": ["momentum", "trend", "structural"],
        "ranging": ["mean_reversion", "liquidity"],
        "mean_reversion": ["mean_reversion", "liquidity"],
        "volatile": ["volatility", "volume", "microstructure"],
        "volatility": ["volatility", "volume", "microstructure"],
        "breakout": ["momentum", "volatility", "structural"],
    }

    _LOCK = threading.Lock()
    _singleton_key = "singleton:vector_factor_engine"

    def __init__(self, catalog: Optional[Dict[str, Any]] = None) -> None:
        self._catalog: Dict[str, Any] = dict(catalog) if catalog else {}

    @classmethod
    def get_instance(cls) -> VectorFactorEngine:
        """Thread-safe singleton accessor via ServiceContainer."""
        return resolve_container_singleton("singleton:vector_factor_engine", cls, lock=cls._LOCK)

    @classmethod
    def reset(cls) -> None:
        with cls._LOCK:
            clear_container_singleton("singleton:vector_factor_engine")

    def get_available_factors(
        self,
        category: Optional[str] = None,
        *,
        include_cross_sectional: bool = False,
    ) -> List[str]:
        """Return registered factor IDs filtered by category and cross-sectional compatibility."""
        cs_filter = None if include_cross_sectional else False
        return [m.name for m in FactorRegistry.list_factors(category=category, requires_cross_section=cs_filter)]

    def evaluate(
        self,
        df: pd.DataFrame,
        symbol: str = "UNKNOWN",
        regime: str = "trending",
        top_k: int = 5,
        lookback_window: int = 30,
    ) -> VectorFactorResult:
        """Evaluate strictly causal 1D alpha factors on a single-asset OHLCV DataFrame."""
        if df.empty or len(df) < 10:
            return VectorFactorResult(
                symbol=symbol,
                regime=regime,
                composite_alpha_score=0.0,
                factor_count=0,
                top_factors=[],
                volatility_regime_score=0.0,
            )

        cols_lower = [str(c).lower() for c in df.columns]
        df_eval = df.copy() if cols_lower != list(df.columns) else df.copy(deep=False)
        if cols_lower != list(df.columns):
            df_eval.columns = cols_lower

        if "amount" not in df_eval.columns and "volume" in df_eval.columns and "close" in df_eval.columns:
            df_eval["amount"] = df_eval["close"] * df_eval["volume"]
        if (
            "vwap" not in df_eval.columns
            and "high" in df_eval.columns
            and "low" in df_eval.columns
            and "close" in df_eval.columns
        ):
            df_eval["vwap"] = (df_eval["high"] + df_eval["low"] + df_eval["close"]) / 3.0

        # Ensure registry manifest is loaded once before dispatching workers
        FactorRegistry.ensure_zoo_loaded()

        # Only evaluate 1D causal factors for single-asset panels (zero axis=0 look-ahead)
        registered_metas = FactorRegistry.list_factors(requires_cross_section=False)
        target_cats = set(self.REGIME_CATEGORY_MAP.get(regime.lower(), ["momentum", "volatility", "mean_reversion"]))
        candidate_metas = [m for m in registered_metas if m.category in target_cats]
        if len(candidate_metas) < top_k:
            candidate_metas = registered_metas

        eligible_metas = [
            m
            for m in candidate_metas
            if len(df_eval) >= m.min_warmup_bars and all(col in df_eval.columns for col in m.columns_required)
        ]

        qlib_row_map: Dict[str, np.ndarray] = {}
        from monika.core.native.rust_bridge import ALPHA1D_FACTOR_INDEX, alpha_1d_batch_f64

        n_rows = len(df_eval)
        nan_placeholder: Optional[np.ndarray] = None

        def _col_array(col: str) -> np.ndarray:
            nonlocal nan_placeholder
            if col in df_eval.columns:
                return df_eval[col].to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
            if nan_placeholder is None:
                nan_placeholder = np.full(n_rows, np.nan, dtype=np.float64)
            return nan_placeholder

        qlib_metas = [m for m in eligible_metas if m.name in QLIB158_FACTOR_INDEX]
        if qlib_metas:
            batch_res = qlib158_batch_f64(
                _col_array("open"),
                _col_array("high"),
                _col_array("low"),
                _col_array("close"),
                _col_array("volume"),
                [m.name for m in qlib_metas],
            )
            if batch_res is not None:
                ordered_names, batch_matrix = batch_res
                qlib_row_map = {name: batch_matrix[idx] for idx, name in enumerate(ordered_names)}

        alpha1d_metas = [m for m in eligible_metas if m.name in ALPHA1D_FACTOR_INDEX]
        if alpha1d_metas:
            vwap_arr = _col_array("vwap") if "vwap" in df_eval.columns else None
            a1d_res = alpha_1d_batch_f64(
                _col_array("open"),
                _col_array("high"),
                _col_array("low"),
                _col_array("close"),
                _col_array("volume"),
                [m.name for m in alpha1d_metas],
                vwap=vwap_arr,
            )
            if a1d_res is not None:
                a_names, a_mat = a1d_res
                for idx, name in enumerate(a_names):
                    qlib_row_map[name] = a_mat[idx]

        base_panel: Optional[Dict[str, pd.DataFrame]] = None

        def _build_signal_from_array(meta: AlphaMeta, series_vals: np.ndarray) -> Optional[FactorSignal]:
            if len(series_vals) == 0:
                return None
            latest_val = float(series_vals[-1])
            # Fail closed on stale/NaN latest bar: never carry over older bars
            if not np.isfinite(latest_val):
                return None

            tail = series_vals[-lookback_window:] if lookback_window > 0 else series_vals[:0]
            finite_recent = tail[np.isfinite(tail)]
            if len(finite_recent) < 3:
                return None

            mean_val = float(np.mean(finite_recent))
            std_val = float(np.std(finite_recent, ddof=1))
            if not np.isfinite(std_val) or std_val <= 1e-12:
                return None

            z_score = float(np.clip((latest_val - mean_val) / std_val, -3.0, 3.0))

            if meta.direction == "positive_bearish":
                signal = float(-np.tanh(z_score / 1.5))
            elif meta.direction == "neutral_volatility":
                signal = float(np.abs(np.tanh(z_score / 1.5)))
            else:
                signal = float(np.tanh(z_score / 1.5))

            return FactorSignal(
                factor_id=meta.name,
                name=meta.name,
                category=meta.category,
                raw_value=latest_val,
                z_score=z_score,
                signal=signal,
                direction=meta.direction,
                formula_latex=meta.formula_latex,
                description=meta.description,
            )

        def _eval_single(meta: AlphaMeta) -> Optional[FactorSignal]:
            nonlocal base_panel
            batched = qlib_row_map.get(meta.name)
            if batched is not None:
                return _build_signal_from_array(meta, batched)
            if base_panel is None:
                base_panel = {c: pd.DataFrame({"asset": df_eval[c]}) for c in df_eval.columns}
            try:
                series = FactorRegistry.compute(
                    meta.name,
                    df_eval,
                    strict_masking=True,
                    precomputed_panel=base_panel,
                )
                return _build_signal_from_array(meta, series.to_numpy(dtype=np.float64, na_value=np.nan, copy=False))
            except Exception as exc:
                logger.debug("Factor %s evaluation failed: %s", meta.name, exc)
                return None

        factor_signals = [sig for sig in (_eval_single(m) for m in eligible_metas) if sig is not None]

        # Separate directional signals from unsigned volatility signals
        directional_signals = [s for s in factor_signals if s.direction != "neutral_volatility"]
        vol_signals = [s for s in factor_signals if s.direction == "neutral_volatility"]

        # Equal-weighted cluster consensus by theme category across ALL valid directional factors (no top-k bias)
        if directional_signals:
            by_cat: Dict[str, List[float]] = {}
            for s in directional_signals:
                by_cat.setdefault(s.category, []).append(s.signal)
            cat_means = [float(np.mean(vals)) for vals in by_cat.values()]
            composite_score = float(np.clip(np.mean(cat_means), -1.0, 1.0))
        else:
            composite_score = 0.0

        vol_intensity = float(np.clip(np.mean([s.signal for s in vol_signals]), 0.0, 1.0)) if vol_signals else 0.0

        factor_signals.sort(key=lambda s: abs(s.signal), reverse=True)
        top_factors = factor_signals[:top_k]

        return VectorFactorResult(
            symbol=symbol,
            regime=regime,
            composite_alpha_score=composite_score,
            factor_count=len(factor_signals),
            top_factors=top_factors,
            volatility_regime_score=vol_intensity,
        )


def get_vector_factor_engine() -> VectorFactorEngine:
    """Return process singleton VectorFactorEngine."""
    return VectorFactorEngine.get_instance()
