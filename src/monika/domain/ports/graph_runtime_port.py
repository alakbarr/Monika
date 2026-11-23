# ==============================================================================
# File: domain/ports/graph_runtime_port.py
# ==============================================================================

"""
Typed Domain Runtime Port for LangGraph Trading & Reactive Workflows
(PR R3.5 Slice D2).

Encapsulates non-database infrastructure boundaries consumed by `application/graph/**`:
task-role LLM client resolution, model capability/headroom parameter resolution,
context usage telemetry recording, durable local checkpoint savers, and operator
notification dispatch.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Protocol, runtime_checkable

from monika.domain.ports.llm import LlmPort


@dataclass(frozen=True)
class GraphEffectiveRoleParams:
    """Resolved token budget and thinking parameters for a graph agent role."""

    raw_max_tokens: int
    effective_max_tokens: int
    thinking_level: str
    thinking_budget: int
    canonical_role: str


@runtime_checkable
class GraphRuntimePort(Protocol):
    """Canonical runtime port backing non-DB infrastructure operations in `application/graph/**`."""

    def get_client_for_task(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[LlmPort]:
        """Resolve an optional LlmPort client configured for `task_role`."""
        ...

    def resolve_effective_role_params(
        self,
        *,
        task_role: Optional[str],
        model_name: str,
        provider_name: str,
        role_config: Mapping[str, object],
        thinking_level: Optional[str],
        settings: Optional[Mapping[str, object]] = None,
        min_answer_tokens: int = 1024,
    ) -> GraphEffectiveRoleParams:
        """Resolve canonical thinking level, budget, and effective max_tokens for a role."""
        ...

    def resolve_stale_timeout_floor(
        self,
        *,
        model_name: Optional[str] = None,
        default_timeout: float = 30.0,
        thinking_level: Optional[str] = None,
        thinking_budget: Optional[int] = None,
        supports_native_thinking: Optional[bool] = None,
    ) -> float:
        """Compute minimum timeout floor for reasoning/thinking LLM calls."""
        ...

    def record_context_usage(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        step: str,
    ) -> None:
        """Record graph node token usage in the active context tracker."""
        ...

    def create_checkpoint_saver(self, db_path: str) -> object:
        """Construct a durable local graph checkpoint saver bound to `db_path`."""
        ...

    async def send_info(self, message: str) -> None:
        """Dispatch an informational operator notification."""
        ...

    async def send_warning(self, message: str) -> None:
        """Dispatch a warning operator notification."""
        ...

    async def send_critical(self, message: str) -> None:
        """Dispatch a critical emergency operator notification."""
        ...

    async def send_trade_proposal(
        self,
        message: str,
        *,
        analysis_id: int,
    ) -> None:
        """Dispatch a trade proposal card with interactive approval controls."""
        ...


__all__ = [
    "GraphEffectiveRoleParams",
    "GraphRuntimePort",
]
