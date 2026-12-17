# ==============================================================================
# Package: monika.application.agent.harness
# File: dynamic_tool_loader.py
# ==============================================================================

"""
Dynamic Tool Schema Registry Filter, Capacity Cap, & LRU Promotion Manager.
Handles role-based tool category gating, PromptCapacityTier schema caps,
and append-safe LRU eviction of dynamically loaded tools under compact models.
"""

from __future__ import annotations

from collections import deque
import logging
from typing import Any, Dict, List, Optional, Set

from monika.application.agent.harness.stream_relay import StreamRelay

logger = logging.getLogger("Monika.Application.Agent.DynamicToolLoader")

_PRIORITY_PROTECTED_ORDER: tuple[str, ...] = (
    "search_tools",
    "describe_tool",
    "load_tool_category",
    "read_file",
    "invoke_deferred_tool",
    "get_market_quote",
    "get_portfolio_state",
)

PROTECTED_DYNAMIC_EVICTION_TOOLS: frozenset[str] = frozenset(_PRIORITY_PROTECTED_ORDER)


class DynamicToolLoader:
    """Manages role capability filtering and LRU capacity caps for dynamically loaded tools."""

    @staticmethod
    def schema_tool_name(schema: Any) -> str:
        """Return canonical tool name from OpenAI or flat tool schema dicts."""
        if not isinstance(schema, dict):
            return ""
        return str(schema.get("name") or (schema.get("function") or {}).get("name") or "")

    @staticmethod
    def is_protected_from_dynamic_eviction(tool_name: str) -> bool:
        """Identify core discovery, read, and terminal submission tools never evicted under LRU."""
        if not tool_name:
            return True
        return tool_name in PROTECTED_DYNAMIC_EVICTION_TOOLS or tool_name.startswith("submit_")

    @staticmethod
    def resolve_registered_tool_category(tool_name: str) -> Optional[str]:
        """Resolve canonical ToolCategory for known registered tools; returns None for ad-hoc mock tools."""
        t_clean = (tool_name or "").strip()
        if not t_clean:
            return None
        from monika.core.security.tool_classification import CORE_META_TOOLS, normalize_tool_category

        if t_clean.lower() in CORE_META_TOOLS:
            return "CORE"
        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            unified_tool_registry._ensure_builtins_loaded()
            canon_name = unified_tool_registry.resolve_name(t_clean)
            entry = unified_tool_registry.get_tool(canon_name or t_clean)
            if entry is not None and entry.category:
                return normalize_tool_category(entry.category, tool_name=entry.name)
            if t_clean.lower().startswith("mcp_") or (canon_name and canon_name.lower().startswith("mcp_")):
                return "MCP"
        except Exception as exc:
            logger.debug("Dynamic tool registry category lookup skipped for %s: %s", t_clean, exc)
        if t_clean.lower().startswith("mcp_"):
            return "MCP"
        try:
            from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry

            t_lower = t_clean.lower()
            for cat_name, cat_tools in ProgressiveToolRegistry.CATEGORY_MAP.items():
                if any(tn.lower() == t_lower for tn in cat_tools):
                    return normalize_tool_category(cat_name, tool_name=t_clean)
        except Exception as exc:
            logger.debug("ProgressiveToolRegistry category fallback lookup skipped for %s: %s", t_clean, exc)
        return None

    @classmethod
    def filter_loaded_tools_for_role(
        cls,
        task_role: Optional[str],
        category: str,
        schemas: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Filter dynamically loaded category schemas against restricted RoleCapabilityProfile."""
        if not task_role:
            return schemas
        try:
            from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES, resolve_canonical_task_role
            from monika.core.security.tool_classification import is_tool_category_allowed, normalize_tool_category

            canon_role = resolve_canonical_task_role(task_role, warn=False)
            profile = ROLE_CAPABILITY_PROFILES.get(canon_role)
            if profile is not None:
                cat_upper = (category or "").strip().upper()
                if cat_upper and cat_upper != "DYNAMIC":
                    if not is_tool_category_allowed(cat_upper, profile.allowed_tool_categories):
                        logger.warning(
                            f"[UnifiedAgentLoop] Role '{canon_role}' blocked from loading disallowed tool category '{normalize_tool_category(cat_upper)}'."
                        )
                        return []
                filtered: List[Dict[str, Any]] = []
                for schema in schemas:
                    s_name = cls.schema_tool_name(schema)
                    tool_cat = cls.resolve_registered_tool_category(s_name) or "GENERAL"
                    if not is_tool_category_allowed(tool_cat, profile.allowed_tool_categories, tool_name=s_name):
                        continue
                    filtered.append(schema)
                return filtered
        except Exception as exc:
            logger.warning(f"[UnifiedAgentLoop] Role tool filter failed closed for '{category}': {exc}")
            return []
        return schemas

    @staticmethod
    def is_kv_cache_tool_freeze_enabled(
        llm_client: Any,
        settings: Optional[Dict[str, Any]] = None,
        *,
        active_tool_name_set: Optional[Set[str]] = None,
    ) -> bool:
        """Return True when active model supports KV prefix caching and deferred dispatch is available."""
        explicit_freeze: Any = None
        if isinstance(settings, dict) and isinstance(settings.get("llm"), dict):
            explicit_freeze = settings["llm"].get("freeze_cached_tool_array")
            if explicit_freeze is False:
                return False
        if active_tool_name_set is not None and "invoke_deferred_tool" not in active_tool_name_set:
            if explicit_freeze is not True:
                return False
        if llm_client is None:
            return False
        model_id = StreamRelay.get_client_str_attr(llm_client, "model_name", "model", default="")
        if not model_id:
            return False
        from monika.domain.ports.runtime_ports import get_model_capabilities

        return bool(getattr(get_model_capabilities(model_id), "supports_caching", False))

    @classmethod
    def ensure_deferred_dispatch_tool_if_caching(
        cls,
        tools: List[Dict[str, Any]],
        llm_client: Any,
        settings: Optional[Dict[str, Any]] = None,
        *,
        exclude_deferred: bool = False,
    ) -> List[Dict[str, Any]]:
        """Equip ``invoke_deferred_tool`` at Turn-0 when KV-caching freezes the active tool prefix."""
        raw_tools = list(tools or ())
        if exclude_deferred:
            raw_names = {cls.schema_tool_name(t) for t in raw_tools if isinstance(t, dict)}
            if raw_names & {"search_tools", "tool_search", "describe_tool", "load_tool_category"}:
                raw_tools = [t for t in raw_tools if not (isinstance(t, dict) and t.get("defer_loading") is True)]
        base = raw_tools
        if not base or not cls.is_kv_cache_tool_freeze_enabled(llm_client, settings):
            return base
        names = {cls.schema_tool_name(t) for t in base if isinstance(t, dict)}
        has_discovery = bool(names & {"search_tools", "tool_search", "describe_tool", "load_tool_category"})
        if not has_discovery or "invoke_deferred_tool" in names:
            return base
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        unified_tool_registry._ensure_builtins_loaded()
        entry = unified_tool_registry.get_tool("invoke_deferred_tool")
        if entry is None:
            return base
        return [*base, entry.get_anthropic_schema()]

    @staticmethod
    def resolve_compact_tool_cap(llm_client: Any, settings: Optional[Dict[str, Any]]) -> Optional[int]:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        model_name_cap = StreamRelay.get_client_str_attr(llm_client, "model", default="")
        provider_name_cap = StreamRelay.get_client_str_attr(llm_client, "provider", default="")
        explicit_cfg = settings.get("max_compact_tools") if isinstance(settings, dict) else None
        return resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).resolve_compact_tool_budget_if_needed(
            model_name=model_name_cap,
            provider_name=provider_name_cap,
            settings=settings,
            explicit_cap=int(explicit_cfg) if explicit_cfg is not None else None,
        )

    @classmethod
    def cap_dynamic_tools_for_capacity(
        cls,
        llm_client: Any,
        settings: Optional[Dict[str, Any]],
        candidates: List[Dict[str, Any]],
        *,
        current_active_count: int,
    ) -> List[Dict[str, Any]]:
        """Respect PromptCapacityTier budget when injecting dynamically loaded schemas into active_tools."""
        if not candidates:
            return []
        try:
            max_compact = cls.resolve_compact_tool_cap(llm_client, settings)
            if max_compact is not None:
                slots_left = max(0, max_compact - current_active_count)
                return candidates[:slots_left]
        except Exception as exc:
            logger.debug(f"[UnifiedAgentLoop] Dynamic tool capacity cap skipped: {exc}")
        return candidates

    @classmethod
    def promote_dynamic_tools_with_lru(
        cls,
        llm_client: Any,
        settings: Optional[Dict[str, Any]],
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        candidates: List[Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
    ) -> List[Dict[str, Any]]:
        """Promote newly loaded schemas into active_tools, evicting oldest LRU tools under COMPACT caps."""
        if not candidates:
            return []

        deduped_candidates: List[Dict[str, Any]] = []
        seen_names: Set[str] = set()
        for item in candidates:
            t_name = cls.schema_tool_name(item)
            if t_name and t_name not in active_tool_name_set and t_name not in seen_names:
                seen_names.add(t_name)
                deduped_candidates.append(item)
        if not deduped_candidates:
            return []

        max_cap: Optional[int] = None
        try:
            max_cap = cls.resolve_compact_tool_cap(llm_client, settings)
        except Exception as exc:
            logger.debug(f"[UnifiedAgentLoop] Dynamic LRU tier resolution skipped: {exc}")

        if max_cap is None:
            for item in deduped_candidates:
                t_name = cls.schema_tool_name(item)
                active_tools.append(item)
                active_tool_name_set.add(t_name)
                if t_name in dynamic_promoted_lru:
                    dynamic_promoted_lru.remove(t_name)
                dynamic_promoted_lru.append(t_name)
            return deduped_candidates

        def _remove_active_tool(evict_name: str) -> bool:
            for idx in range(len(active_tools) - 1, -1, -1):
                if cls.schema_tool_name(active_tools[idx]) == evict_name:
                    active_tools.pop(idx)
                    active_tool_name_set.discard(evict_name)
                    return True
            return False

        protected_limit = min(len(_PRIORITY_PROTECTED_ORDER), max(4, max_cap - 2))
        cap_protected = frozenset(_PRIORITY_PROTECTED_ORDER[:protected_limit])

        def _is_cap_protected(name: str) -> bool:
            return not name or name in cap_protected or name.startswith("submit_")

        promoted: List[Dict[str, Any]] = []
        for item in deduped_candidates:
            t_name = cls.schema_tool_name(item)
            if len(active_tools) >= max_cap:
                evicted = False
                for _ in range(len(dynamic_promoted_lru)):
                    oldest = dynamic_promoted_lru.popleft()
                    if oldest in seen_names or _is_cap_protected(oldest):
                        dynamic_promoted_lru.append(oldest)
                        continue
                    if _remove_active_tool(oldest):
                        evicted = True
                        break
                if not evicted:
                    for idx in range(len(active_tools) - 1, -1, -1):
                        cand_name = cls.schema_tool_name(active_tools[idx])
                        if _is_cap_protected(cand_name) or cand_name in seen_names:
                            continue
                        active_tools.pop(idx)
                        active_tool_name_set.discard(cand_name)
                        evicted = True
                        break
                if not evicted and t_name == "retrieve_spilled_context":
                    # Break LRU capacity deadlock for retrieve_spilled_context without evicting protected tools for normal calls
                    for idx in range(len(active_tools) - 1, -1, -1):
                        cand_name = cls.schema_tool_name(active_tools[idx])
                        if (
                            not cand_name
                            or cand_name in seen_names
                            or cand_name.startswith("submit_")
                            or cand_name in ("retrieve_spilled_context", "load_tool_category")
                        ):
                            continue
                        active_tools.pop(idx)
                        active_tool_name_set.discard(cand_name)
                        evicted = True
                        break
                if not evicted and t_name != "retrieve_spilled_context":
                    break

            active_tools.append(item)
            active_tool_name_set.add(t_name)
            if t_name in dynamic_promoted_lru:
                dynamic_promoted_lru.remove(t_name)
            dynamic_promoted_lru.append(t_name)
            promoted.append(item)

        return promoted


__all__ = ["DynamicToolLoader", "PROTECTED_DYNAMIC_EVICTION_TOOLS"]
