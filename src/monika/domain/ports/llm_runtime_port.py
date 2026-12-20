# ==============================================================================
# File: domain/ports/llm_runtime_port.py
# ==============================================================================

"""
Canonical Domain Port #6: LLM Runtime I/O Port.

Encapsulates ONLY genuine I/O and stateful runtime boundaries for LLM execution:
remote vector embeddings, live provider credit/quota probes, persistence-backed
tool observation condensation, and active context-span telemetry. Pure stateless
prompt/compression/dedup utilities live in `monika.core.llm`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class EmbeddingVector:
    """Typed dense vector embedding returned by an external embedding model."""

    model: str
    values: tuple[float, ...]
    dimensions: int


@dataclass(frozen=True)
class CreditBalanceReport:
    """Typed snapshot of live LLM provider credit balances and quota health."""

    providers: dict[str, dict[str, object]] = field(default_factory=dict)
    healthy: bool = True


@dataclass(frozen=True)
class CondensedObservation:
    """Typed result of condensing and optionally spilling a large tool output."""

    content: str
    original_chars: int
    condensed_chars: int
    was_spilled: bool = False


@dataclass(frozen=True)
class ContextUsageSnapshot:
    """Typed active context window utilization metrics."""

    used_tokens: int
    max_context_window: int
    utilization_ratio: float
    cache_hit_rate: float
    approaching_limit: bool


@runtime_checkable
class LlmRuntimePort(Protocol):
    """Canonical typed gateway for remote embeddings, quota checks, spill condensation, and context tracking."""

    async def generate_embedding(
        self,
        text: str,
        *,
        model: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
        output_dimensionality: Optional[int] = 768,
    ) -> Optional[EmbeddingVector]:
        """Generate a dense vector embedding via remote embedding API."""
        ...

    async def get_credit_balance_report(self) -> CreditBalanceReport:
        """Query external provider APIs for remaining credit/quota status."""
        ...

    async def condense_tool_observation(
        self,
        tool_name: str,
        raw_output: str,
        *,
        symbol: Optional[str] = None,
        session_id: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> CondensedObservation:
        """Condense a large tool observation, spilling full payload to storage when needed."""
        ...

    def get_context_usage(self) -> ContextUsageSnapshot:
        """Return active context token utilization and cache-hit metrics."""
        ...

    def reset_context_tracker(self, *, cycle_id: str) -> None:
        """Reset active context tracker state for a new analysis cycle."""
        ...

    def create_cache_warmer(self, settings: Mapping[str, object]) -> object:
        """Construct a runtime prompt-cache warmer bound to `settings`."""
        ...

    def create_graph_checkpoint_saver(self, db_path: str) -> object:
        """Construct a durable local graph checkpoint saver at `db_path`."""
        ...

    async def get_llm_quota_usage(self, *, tx: object) -> dict[str, object]:
        """Return provider-agnostic active LLM provider status and daily rate-limit usage snapshots."""
        ...

    async def run_timesfm_universe_forecasts(
        self,
        *,
        settings: Mapping[str, object],
        symbols: list[str],
        tx: object,
        timeframe: str = "H1",
        horizon_steps: int = 24,
        respect_cache_ttl_hours: Optional[float] = None,
        context_length: Optional[int] = None,
    ) -> None:
        """Generate and persist TimesFM forecasts for `symbols` when enabled."""
        ...


__all__ = [
    "CondensedObservation",
    "ContextUsageSnapshot",
    "CreditBalanceReport",
    "EmbeddingVector",
    "LlmRuntimePort",
]
