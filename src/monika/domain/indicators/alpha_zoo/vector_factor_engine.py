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

import concurrent.futures
import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    get_container_singleton,
    resolve_container_singleton,
)
import pandas as pd

from monika.domain.indicators.alpha_zoo.meta import AlphaCategory, AlphaMeta
from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

logger = logging.getLogger(__name__)


@dataclass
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


@dataclass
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
        self._executor: Optional[concurrent.futures.ThreadPoolExecutor] = None

    @classmethod
    def get_instance(cls) -> VectorFactorEngine:
        """Thread-safe singleton accessor via ServiceContainer."""
        return resolve_container_singleton("singleton:vector_factor_engine", cls, lock=cls._LOCK)

    @classmethod
    def reset(cls) -> None:
        with cls._LOCK:
            existing = get_container_singleton("singleton:vector_factor_engine")
            if existing is not None and existing._executor is not None:
                existing._executor.shutdown(wait=False)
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

        base_panel = {c: pd.DataFrame({"asset": df_eval[c]}) for c in df_eval.columns}

        def _eval_single(meta: AlphaMeta) -> Optional[FactorSignal]:
            if len(df_eval) < meta.min_warmup_bars:
                return None
            if not all(col in df_eval.columns for col in meta.columns_required):
                return None
            try:
                series = FactorRegistry.compute(
                    meta.name,
                    df_eval,
                    strict_masking=True,
                    precomputed_panel=base_panel,
                )
                if series.empty:
                    return None
                latest_raw = series.iloc[-1]
                # Fail closed on stale/NaN latest bar: never carry over older bars
                if pd.isna(latest_raw) or not np.isfinite(float(latest_raw)):
                    return None
                latest_val = float(latest_raw)

                recent_window = series.tail(lookback_window).dropna()
                if len(recent_window) < 3:
                    return None

                mean_raw = recent_window.mean()
                std_raw = recent_window.std(ddof=1)
                mean_val = float(mean_raw.iloc[0]) if isinstance(mean_raw, pd.Series) else float(mean_raw)
                std_val = float(std_raw.iloc[0]) if isinstance(std_raw, pd.Series) else float(std_raw)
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
            except Exception as exc:
                logger.debug("Factor %s evaluation failed: %s", meta.name, exc)
                return None

        max_workers = min(os.cpu_count() or 4, 8)
        if len(candidate_metas) > 4:
            if self._executor is None:
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=max_workers,
                    thread_name_prefix="AlphaZooWorker",
                )
            chunksize = max(1, len(candidate_metas) // (max_workers * 2))
            factor_signals = [
                sig for sig in self._executor.map(_eval_single, candidate_metas, chunksize=chunksize) if sig is not None
            ]
        else:
            factor_signals = [sig for sig in (_eval_single(m) for m in candidate_metas) if sig is not None]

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
