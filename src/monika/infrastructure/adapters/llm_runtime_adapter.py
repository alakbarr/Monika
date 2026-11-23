# ==============================================================================
# File: infrastructure/adapters/llm_runtime_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #6 (LlmRuntimePort)."""

from __future__ import annotations

from typing import Mapping, Optional

from monika.domain.ports.llm_runtime_port import (
    CondensedObservation,
    ContextUsageSnapshot,
    CreditBalanceReport,
    EmbeddingVector,
    LlmRuntimePort,
)
from monika.infrastructure.llm.context_tracker import ContextTracker, get_context_tracker
from monika.infrastructure.llm.embedding import DEFAULT_EMBEDDING_MODEL, generate_gemini_embedding
from monika.infrastructure.llm.rate_limiting.credit_balance_tracker import CreditBalanceTracker
from monika.infrastructure.llm.tool_condenser import ToolObservationCondenser


class InfrastructureLlmRuntimeAdapter(LlmRuntimePort):
    """Concrete typed LlmRuntimePort wrapping remote embeddings, quota checks, spill condensation, and context tracking."""

    def __init__(self, context_tracker: Optional[ContextTracker] = None) -> None:
        self._tracker = context_tracker

    async def generate_embedding(
        self,
        text: str,
        *,
        model: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
        output_dimensionality: Optional[int] = 768,
    ) -> Optional[EmbeddingVector]:
        vec = await generate_gemini_embedding(
            text=text,
            model=model,
            settings=dict(settings) if settings is not None else None,
            output_dimensionality=output_dimensionality,
        )
        if not vec:
            return None
        values = tuple(float(v) for v in vec)
        return EmbeddingVector(
            model=model or DEFAULT_EMBEDDING_MODEL,
            values=values,
            dimensions=len(values),
        )

    async def get_credit_balance_report(self) -> CreditBalanceReport:
        raw = await CreditBalanceTracker.get_full_credit_report()
        providers: dict[str, dict[str, object]] = {}
        healthy = True
        if isinstance(raw, dict):
            for key, val in raw.items():
                if isinstance(val, dict):
                    providers[str(key)] = {str(k): v for k, v in val.items()}
                    if val.get("error"):
                        healthy = False
        return CreditBalanceReport(providers=providers, healthy=healthy)

    async def condense_tool_observation(
        self,
        tool_name: str,
        raw_output: str,
        *,
        symbol: Optional[str] = None,
        session_id: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> CondensedObservation:
        condenser = ToolObservationCondenser(settings=dict(settings) if settings is not None else None)
        condensed = await condenser.condense_observation(
            tool_name=tool_name,
            tool_output=raw_output,
            symbol=symbol,
            session=None,
            cycle_id=session_id,
        )
        text = str(condensed)
        return CondensedObservation(
            content=text,
            original_chars=len(raw_output),
            condensed_chars=len(text),
            was_spilled=len(text) < len(raw_output),
        )

    def get_context_usage(self) -> ContextUsageSnapshot:
        tracker = self._tracker or get_context_tracker()
        return ContextUsageSnapshot(
            used_tokens=int(tracker.get_used_tokens()),
            max_context_window=int(tracker.max_context_window),
            utilization_ratio=float(tracker.get_utilization_ratio()),
            cache_hit_rate=float(tracker.get_cache_hit_rate()),
            approaching_limit=bool(tracker.is_approaching_limit()),
        )

    def reset_context_tracker(self, *, cycle_id: str) -> None:
        tracker = self._tracker or get_context_tracker()
        tracker.reset(cycle_id=cycle_id)

    def create_cache_warmer(self, settings: Mapping[str, object]) -> object:
        from monika.infrastructure.llm.cache_warmer import CacheWarmer

        cfg = settings if isinstance(settings, dict) else dict(settings)
        return CacheWarmer(cfg)

    def create_graph_checkpoint_saver(self, db_path: str) -> object:
        from monika.infrastructure.graph.checkpointers.sqlite_checkpointer import SqliteCheckpointSaver

        return SqliteCheckpointSaver(db_path=db_path)

    async def get_gemini_rate_usage(self, *, tx: object) -> dict[str, dict[str, object]]:
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

        limiter = GeminiRateLimiter(tx)
        await GeminiRateLimiter._ensure_initialized(tx)
        flash_usage = await limiter.get_usage("flash")
        lite_usage = await limiter.get_usage("flash_lite")
        return {
            "flash": dict(flash_usage) if isinstance(flash_usage, Mapping) else {},
            "flash_lite": dict(lite_usage) if isinstance(lite_usage, Mapping) else {},
        }

    async def run_timesfm_universe_forecasts(
        self,
        *,
        settings: Mapping[str, object],
        symbols: list[str],
        tx: object,
        timeframe: str = "H1",
        horizon_steps: int = 24,
    ) -> None:
        from sqlalchemy.ext.asyncio import AsyncSession

        from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

        if not isinstance(tx, AsyncSession):
            return
        cfg = settings if isinstance(settings, dict) else dict(settings)
        tfm_engine = TimesFMEngine(cfg)
        if tfm_engine.enabled:
            await tfm_engine.generate_and_store_universe_forecasts(
                tx,
                symbols,
                timeframe=timeframe,
                horizon_steps=horizon_steps,
            )


__all__ = ["InfrastructureLlmRuntimeAdapter"]
