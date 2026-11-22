# ==============================================================================
# File: domain/ports/llm_runtime_port.py
# ==============================================================================

"""
Canonical Domain Port #6: LLM Runtime & Context Engineering Port.

Encapsulates prompt caching, token estimation/budgeting, context compression,
tool observation condensation, adaptive thinking allocation, prompt tiers,
execution disciplines, embeddings, and rate-limiter credit/key inspection.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, runtime_checkable


@runtime_checkable
class LlmRuntimePort(Protocol):
    """Canonical gateway for LLM context engineering, compression, caching, and rate limiters."""

    def get_cache_breakpoint_manager(self) -> Any:
        """Return CacheBreakpointManager class/facade."""
        ...

    def get_prompt_compressor(self) -> Any:
        """Return prompt compression helpers (PromptBundleCompressor, estimate_tokens, truncate_to_budget)."""
        ...

    def get_prompt_tiers(self) -> Any:
        """Return prompt capacity tier compilation facade."""
        ...

    def get_prompt_disciplines(self) -> Any:
        """Return canonical prompt/model execution disciplines facade."""
        ...

    def get_adaptive_thinking(self) -> Any:
        """Return adaptive thinking budget allocators facade."""
        ...

    def get_instruction_budgeter(self) -> Any:
        """Return InstructionBudgeter class."""
        ...

    def get_tool_condenser(self) -> Any:
        """Return ToolObservationCondenser / caveman compression facade."""
        ...

    def get_compaction_spill(self) -> Any:
        """Return compaction spill helper facade."""
        ...

    def get_data_deduplicator(self) -> Any:
        """Return DataFetchDeduplicator class."""
        ...

    def get_embedding_facade(self) -> Any:
        """Return embedding generation helper facade."""
        ...

    def get_rate_limiters(self) -> Any:
        """Return rate limiter & credit balance tracker facade."""
        ...

    def get_context_tracker(self) -> Any:
        """Return LLM context span tracker facade."""
        ...


_LLM_RUNTIME_PORT: Optional[LlmRuntimePort] = None


def register_llm_runtime_port(port: LlmRuntimePort) -> None:
    """Register the canonical LlmRuntimePort from bootstrap."""
    global _LLM_RUNTIME_PORT
    _LLM_RUNTIME_PORT = port


def get_llm_runtime_port() -> LlmRuntimePort:
    """Return the registered LlmRuntimePort (fail-closed if unregistered)."""
    if _LLM_RUNTIME_PORT is None:
        raise RuntimeError("LlmRuntimePort is not registered in domain.ports.llm_runtime_port")
    return _LLM_RUNTIME_PORT


__all__ = [
    "LlmRuntimePort",
    "register_llm_runtime_port",
    "get_llm_runtime_port",
]
