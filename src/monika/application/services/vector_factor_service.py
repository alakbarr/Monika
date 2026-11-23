# ==============================================================================
# Package: monika.application.services
# File: vector_factor_service.py
# ==============================================================================

"""Application orchestration service for VectorFactorEngine (hydrates catalog + async thread offloading)."""

from __future__ import annotations

import asyncio
import threading
from typing import Optional

import pandas as pd

from monika.application.bootstrap import resolve_port
from monika.domain.indicators.alpha_zoo.vector_factor_engine import (
    VectorFactorEngine,
    VectorFactorResult,
    get_vector_factor_engine,
)
from monika.domain.ports.auth_mcp_port import AlphaCatalogPort


class VectorFactorService:
    """Application service coordinating AlphaCatalogPort hydration and non-blocking evaluation."""

    _HYDRATED: bool = False
    _LOCK = threading.Lock()

    @classmethod
    def ensure_hydrated(cls) -> VectorFactorEngine:
        """Hydrate FactorRegistry from JSON catalog once and return the VectorFactorEngine singleton."""
        with cls._LOCK:
            if not cls._HYDRATED:
                resolve_port("alpha_catalog_port", AlphaCatalogPort).hydrate_factor_registry()
                cls._HYDRATED = True
        return get_vector_factor_engine()

    @classmethod
    def evaluate_sync(
        cls,
        df: pd.DataFrame,
        symbol: str = "UNKNOWN",
        regime: str = "trending",
        top_k: int = 5,
        lookback_window: int = 30,
    ) -> VectorFactorResult:
        """Synchronous evaluation entry point after catalog hydration."""
        engine = cls.ensure_hydrated()
        return engine.evaluate(
            df=df,
            symbol=symbol,
            regime=regime,
            top_k=top_k,
            lookback_window=lookback_window,
        )

    @classmethod
    async def evaluate_async(
        cls,
        df: pd.DataFrame,
        symbol: str = "UNKNOWN",
        regime: str = "trending",
        top_k: int = 5,
        lookback_window: int = 30,
        timeout_seconds: float = 5.0,
    ) -> Optional[VectorFactorResult]:
        """Run factor evaluation on a worker thread with timeout to keep the async event loop unblocked."""
        async with asyncio.timeout(timeout_seconds):
            return await asyncio.to_thread(
                cls.evaluate_sync,
                df,
                symbol,
                regime,
                top_k,
                lookback_window,
            )
