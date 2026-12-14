# ==============================================================================
# File: domain/ports/agent_runtime_ops_port.py
# ==============================================================================

"""
Typed Domain Operations Port for Agent Runtime, Harness, Monitors, and Startup Checks
(PR R3.5 Slice D4).

Container key: `"agent_runtime_ops_port"`.
"""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.ports.notifier import NotifierPort
from monika.domain.ports.runtime_ports import PromptCapacityTier


@runtime_checkable
class AgentRuntimeOpsPort(Protocol):
    """Typed non-DB runtime operations port for agent startup checks, harness, and monitors."""

    def resolve_prompt_capacity_tier(
        self,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
    ) -> PromptCapacityTier:
        """Resolve COMPACT / STANDARD / FULL prompt capacity tier for a model."""
        ...

    def resolve_compact_tool_budget_if_needed(
        self,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
        explicit_cap: Optional[int] = None,
    ) -> Optional[int]:
        """Return adaptive compact tool ceiling if the model requires compact capping, else None."""
        ...

    def compile_system_prompt_for_capacity(
        self,
        system_prompt: str,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
        tier: Optional[PromptCapacityTier] = None,
    ) -> str:
        """Compile a system prompt to fit the target model capacity tier."""
        ...

    def filter_tool_schemas_for_capacity(
        self,
        tools: Sequence[Mapping[str, object]],
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
        priority_names: Optional[Sequence[str]] = None,
        task_role: Optional[str] = None,
        domain_profile: Optional[str] = None,
    ) -> list[dict[str, object]]:
        """Filter and prioritize tool schemas for the target model capacity tier."""
        ...

    def create_context_compaction_engine(
        self,
        *,
        settings: Mapping[str, object],
        domain_profile: str,
    ) -> object:
        """Instantiate a runtime context compaction engine for the given domain profile."""
        ...

    def get_adaptive_thinking_role_sets(self) -> tuple[frozenset[str], frozenset[str]]:
        """Return `(budgeted_roles, zero_thinking_roles)` from the adaptive thinking allocator."""
        ...

    def resolve_turn_thinking_budget(
        self,
        *,
        turn: int,
        called_tools: object,
        base_thinking: str,
        is_agentic: bool = True,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
    ) -> int:
        """Compute per-turn adaptive thinking token budget."""
        ...

    def resolve_effective_max_tokens(
        self,
        *,
        model_name: str,
        provider_name: str,
        requested_max_tokens: Optional[int],
        thinking_budget: int,
        thinking_level: str,
        settings: Optional[Mapping[str, object]] = None,
        min_answer_headroom: int = 1024,
        max_tokens_includes_thinking: bool = False,
    ) -> int:
        """Resolve effective max output tokens preserving answer completion headroom."""
        ...

    def clamp_thinking_budget_to_answer_room(
        self,
        budget: int,
        max_tokens: int,
        *,
        min_answer_tokens: int = 1024,
    ) -> int:
        """Clamp thinking budget so visible answer headroom is preserved."""
        ...

    def validate_role_token_headroom(self, settings: Mapping[str, object]) -> dict[str, object]:
        """Validate `max_tokens >= thinking_budget + min_output_reserve` across configured task roles."""
        ...

    def create_llm_factory(self, settings: Mapping[str, object]) -> object:
        """Instantiate the configured LLM client factory for startup diagnostics."""
        ...

    def resolve_model_provider(
        self,
        *,
        settings: Mapping[str, object],
        model_name: str,
        role_cfg: Mapping[str, object],
        slot: str,
    ) -> str:
        """Resolve the effective provider name for a configured role/slot model."""
        ...

    def ensure_ninerouter_running(self) -> bool:
        """Ensure the local 9Router gateway process is running."""
        ...

    def ensure_antigravity_bridge_running(self) -> object:
        """Ensure the Antigravity ACP bridge sidecar is running."""
        ...

    def check_antigravity_bridge_health(self) -> dict[str, object]:
        """Probe Antigravity ACP bridge health and return status mapping."""
        ...

    def get_groq_model_aliases(self) -> dict[str, str]:
        """Return configured Groq model alias mapping."""
        ...

    def probe_broker_library_mode(self) -> str:
        """Verify broker runtime library availability and return mode description."""
        ...

    def create_broker_client(self, settings: Mapping[str, object]) -> object:
        """Instantiate a broker client for startup connectivity probing."""
        ...

    def prune_browser_profile_caches(self) -> None:
        """Prune stale browser scraper profile caches."""
        ...

    async def aclose_browser_runtime(self) -> None:
        """Gracefully close any active Playwright browser controller on shutdown."""
        ...

    async def arecycle_idle_browser_runtime(self) -> bool:
        """Close the shared browser process tree if idle, returning True when recycled."""
        ...

    def configure_browser_runtime(self, scraping_config: Mapping[str, object]) -> None:
        """Apply scraping browser/quarantine settings to runtime singletons."""
        ...

    def create_notifier(self) -> NotifierPort:
        """Construct a fresh concrete outbound notifier instance."""
        ...

    def get_spill_store_symbol(self, name: str) -> object:
        """Resolve a canonical spill-store class or helper (`SpillRef`, `SpillStore`, etc.)."""
        ...

    def create_spill_ref(
        self,
        *,
        locator: str,
        bytes_total: int,
        omitted_bytes: int,
        retrieval_hint: str,
    ) -> object:
        """Construct a canonical SpillRef instance for a spilled tool output."""
        ...

    def note_cache_compaction(self, caller_id: str) -> None:
        """Notify KV-cache miss telemetry that compaction replaced messages on `caller_id`."""
        ...


__all__ = ["AgentRuntimeOpsPort"]
