# ==============================================================================
# File: infrastructure/adapters/llm_runtime_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #6 (LlmRuntimePort)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from monika.domain.ports.llm_runtime_port import LlmRuntimePort
from monika.infrastructure.llm import (
    adaptive_thinking,
    cache_breakpoint_manager,
    caveman_compressor,
    context_tracker,
    data_dedup,
    embedding,
    instruction_budgeter,
    prompt_compressor,
    prompt_disciplines,
    prompt_tiers,
    tool_condenser,
)
from monika.infrastructure.llm.compaction import spill as compaction_spill
from monika.infrastructure.llm.rate_limiting import (
    claude_rate_limiter,
    credit_balance_tracker,
    gemini_rate_limiter,
    groq_rate_limiter,
    openrouter_rate_limiter,
)


class InfrastructureLlmRuntimeAdapter(LlmRuntimePort):
    """Concrete LlmRuntimePort exposing context engineering, compression, caching, and rate-limiter facades."""

    def get_cache_breakpoint_manager(self) -> Any:
        return cache_breakpoint_manager.CacheBreakpointManager

    def get_prompt_compressor(self) -> Any:
        return prompt_compressor

    def get_prompt_tiers(self) -> Any:
        return prompt_tiers

    def get_prompt_disciplines(self) -> Any:
        return prompt_disciplines

    def get_adaptive_thinking(self) -> Any:
        return adaptive_thinking

    def get_instruction_budgeter(self) -> Any:
        return instruction_budgeter.InstructionBudgeter

    def get_tool_condenser(self) -> Any:
        return SimpleNamespace(
            ToolObservationCondenser=tool_condenser.ToolObservationCondenser,
            compress_tool_payload=caveman_compressor.compress_tool_payload,
        )

    def get_compaction_spill(self) -> Any:
        return compaction_spill

    def get_data_deduplicator(self) -> Any:
        return data_dedup.DataFetchDeduplicator

    def get_embedding_facade(self) -> Any:
        return embedding

    def get_rate_limiters(self) -> Any:
        return SimpleNamespace(
            claude=claude_rate_limiter,
            gemini=gemini_rate_limiter,
            groq=groq_rate_limiter,
            openrouter=openrouter_rate_limiter,
            credit_balance=credit_balance_tracker,
        )

    def get_context_tracker(self) -> Any:
        return context_tracker


__all__ = ["InfrastructureLlmRuntimeAdapter"]
