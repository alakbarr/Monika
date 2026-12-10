# ==============================================================================
# File: infrastructure/adapters/agent_chat_runtime_adapter.py
# ==============================================================================

"""
Concrete Infrastructure Adapter for AgentChatRuntimePort (PR R3.5 Slice D3).

Wraps non-DB infrastructure helpers required by `monika.application.agent.chat.*`
using dynamic module lookups so existing monkeypatch/patch test seams remain
intact, and optionally delegating client resolution to `ModelProviderGatewayPort`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping, Optional, Sequence

from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.domain.ports.agent_chat_runtime_port import (
    AgentChatRuntimePort,
    ChatWorkspaceJournalResult,
)
from monika.domain.ports.llm import LlmPort
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.runtime_ports import PromptCapacityTier
from monika.infrastructure.llm import prompt_tiers as prompt_tiers_mod
from monika.infrastructure.mcp import client as mcp_client_mod
from monika.infrastructure.providers import llm_factory as llm_factory_mod
from monika.infrastructure.storage import journal_helper as journal_helper_mod


class InfrastructureAgentChatRuntimeAdapter(AgentChatRuntimePort):
    """Concrete runtime adapter backing `monika.application.agent.chat`."""

    def __init__(
        self,
        *,
        model_provider: Optional[ModelProviderGatewayPort] = None,
    ) -> None:
        self._model_provider = model_provider

    def get_client_for_task(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[LlmPort]:
        cfg: Optional[dict[str, Any]] = dict(settings) if settings is not None else None
        if self._model_provider is not None:
            try:
                return self._model_provider.resolve_client_for_role(task_role, cfg)
            except RuntimeError as exc:
                if "No LLM client configured" in str(exc):
                    return None
                raise
        return llm_factory_mod.get_client_for_task(task_role, cfg)

    async def record_trade_to_workspace(
        self,
        settings: Optional[Mapping[str, object]],
        trade_data: Mapping[str, object],
    ) -> ChatWorkspaceJournalResult:
        cfg: dict[str, Any] = dict(settings) if settings is not None else {}
        payload: dict[str, Any] = dict(trade_data)
        raw = await asyncio.to_thread(journal_helper_mod.record_trade_to_workspace, cfg, payload)
        if not isinstance(raw, dict):
            return ChatWorkspaceJournalResult()
        obs = raw.get("obsidian_path")
        xls = raw.get("excel_path")
        err = raw.get("error")
        return ChatWorkspaceJournalResult(
            obsidian_path=str(obs) if obs else None,
            excel_path=str(xls) if xls else None,
            error=str(err) if err else None,
        )

    async def initialize_mcp_servers(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> None:
        cfg: Optional[dict[str, Any]] = dict(settings) if settings is not None else None
        mgr = mcp_client_mod.McpClientManager.get_instance(cfg)
        await mgr.initialize_servers()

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
        tool_dicts: list[dict[str, Any]] = [dict(t) for t in tools]
        cfg: Optional[dict[str, Any]] = dict(settings) if settings is not None else None
        filtered = prompt_tiers_mod.filter_tool_schemas_for_capacity(
            tool_dicts,
            model_name=model_name,
            provider_name=provider_name,
            settings=cfg,
            priority_names=priority_names,
            domain_profile=domain_profile,
        )
        return [{str(k): v for k, v in item.items()} for item in filtered]

    def resolve_prompt_capacity_tier(
        self,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
    ) -> PromptCapacityTier:
        cfg: Optional[dict[str, Any]] = dict(settings) if settings is not None else None
        return prompt_tiers_mod.resolve_prompt_capacity_tier(
            model_name=model_name,
            provider_name=provider_name,
            settings=cfg,
        )

    def pad_system_prompt_to_threshold(
        self,
        system_prompt: str,
        *,
        model_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        task_role: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> str:
        cfg: Optional[dict[str, Any]] = dict(settings) if settings is not None else None
        return CacheBreakpointManager.pad_system_prompt_to_threshold(
            system_prompt,
            model_name=model_name,
            provider_name=provider_name,
            task_role=task_role,
            settings=cfg,
        )


__all__ = ["InfrastructureAgentChatRuntimeAdapter"]
