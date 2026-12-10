# ==============================================================================
# File: domain/ports/agent_chat_runtime_port.py
# ==============================================================================

"""
Typed Domain Runtime Port for Conversational Chat Agent (PR R3.5 Slice D3).

Encapsulates non-database infrastructure boundaries required by
`monika.application.agent.chat.*`: LLM task-role client resolution,
workspace trade journaling, MCP server bootstrap, prompt capacity tiering,
tool schema capacity filtering, and cache-threshold prompt padding.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.ports.llm import LlmPort
from monika.domain.ports.runtime_ports import PromptCapacityTier


@dataclass(frozen=True)
class ChatWorkspaceJournalResult:
    """Typed outcome of writing a trade record to the operator workspace journal."""

    obsidian_path: Optional[str] = None
    excel_path: Optional[str] = None
    error: Optional[str] = None


@runtime_checkable
class AgentChatRuntimePort(Protocol):
    """Typed non-DB runtime boundary backing `monika.application.agent.chat`."""

    def get_client_for_task(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[LlmPort]:
        """Resolve an LLM client configured for `task_role`."""
        ...

    async def record_trade_to_workspace(
        self,
        settings: Optional[Mapping[str, object]],
        trade_data: Mapping[str, object],
    ) -> ChatWorkspaceJournalResult:
        """Persist a trade journal entry to configured workspace files off the event loop."""
        ...

    async def initialize_mcp_servers(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> None:
        """Ensure active MCP servers are initialized and bridged."""
        ...

    def filter_tool_schemas_for_capacity(
        self,
        tools: Sequence[Mapping[str, object]],
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
        priority_names: Optional[Sequence[str]] = None,
        domain_profile: Optional[str] = None,
    ) -> list[dict[str, object]]:
        """Filter tool schemas to match model context/tool capacity bounds."""
        ...

    def resolve_prompt_capacity_tier(
        self,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
    ) -> PromptCapacityTier:
        """Resolve COMPACT / STANDARD / FULL prompt capacity tier for a model."""
        ...

    def pad_system_prompt_to_threshold(
        self,
        system_prompt: str,
        *,
        model_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        task_role: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> str:
        """Pad a lean system prompt to provider KV-cache prefix thresholds when applicable."""
        ...


__all__ = [
    "AgentChatRuntimePort",
    "ChatWorkspaceJournalResult",
]
