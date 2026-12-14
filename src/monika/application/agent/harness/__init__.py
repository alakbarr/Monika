"""Unified agentic execution harness package (lazy UnifiedAgentLoop export for cycle-safe startup)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .unified_agent_loop import AgentExecutionResult, UnifiedAgentLoop


def __getattr__(name: str) -> Any:
    if name in {"AgentExecutionResult", "UnifiedAgentLoop"}:
        from . import unified_agent_loop

        return getattr(unified_agent_loop, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["AgentExecutionResult", "UnifiedAgentLoop"]
