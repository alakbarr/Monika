# ==============================================================================
# Package: monika.application.agent
# File: chat_tool_router.py
# ==============================================================================

"""
Chat Tool Router — Progressive Tool Loading for Cognitive Chat Agent.

Reduces 70-90% input token overhead by loading only the relevant tool subset matching
the user's query intent, backed by an automated fail-safe fallback bundle.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

from monika.application.agent.chat_tool_dispatcher import ChatToolDispatcher
from monika.application.agent.chat_tool_policy import ChatToolPolicy

logger = logging.getLogger("Monika.Application.ChatToolRouter")


class ChatToolRouter:
    """Routes operator queries to a bounded, domain-isolated tool subset."""

    TRADE_KEYWORDS = ChatToolPolicy.TRADE_KEYWORDS
    DIAGNOSTIC_PATTERNS = ChatToolPolicy.DIAGNOSTIC_PATTERNS
    CONDITIONAL_ANALYSIS_PATTERNS = ChatToolPolicy.CONDITIONAL_ANALYSIS_PATTERNS
    PRE_EVENT_PATTERNS = ChatToolPolicy.PRE_EVENT_PATTERNS
    DAILY_PLAYBOOK_PATTERNS = ChatToolPolicy.DAILY_PLAYBOOK_PATTERNS
    SCRIPTING_PATTERNS = ChatToolPolicy.SCRIPTING_PATTERNS
    CODING_PATTERNS = ChatToolPolicy.CODING_PATTERNS
    CODING_TOOL_NAMES = ChatToolPolicy.CODING_TOOL_NAMES
    DEVOPS_PATTERNS = ChatToolPolicy.DEVOPS_PATTERNS
    DEVOPS_TOOL_NAMES = ChatToolPolicy.DEVOPS_TOOL_NAMES
    UNIVERSAL_CORE_TOOLS = ChatToolPolicy.UNIVERSAL_CORE_TOOLS
    PACK_TRADING_DEEP = ChatToolPolicy.PACK_TRADING_DEEP
    PACK_TRADING_PROPOSAL = ChatToolPolicy.PACK_TRADING_PROPOSAL
    PACK_CODING_OPS = ChatToolPolicy.PACK_CODING_OPS
    PACK_DELIVERABLES = ChatToolPolicy.PACK_DELIVERABLES
    PACK_POWER_TOOLS = ChatToolPolicy.PACK_POWER_TOOLS
    POWER_TOOL_PATTERNS = ChatToolPolicy.POWER_TOOL_PATTERNS
    MEMORY_PATTERNS = ChatToolPolicy.MEMORY_PATTERNS
    PACK_MODEL_CATALOG_MANAGEMENT = ChatToolPolicy.PACK_MODEL_CATALOG_MANAGEMENT
    MODEL_CATALOG_PATTERNS = ChatToolPolicy.MODEL_CATALOG_PATTERNS
    GENERAL_TOOL_NAMES = ChatToolPolicy.GENERAL_TOOL_NAMES
    CUA_PATTERNS = ChatToolPolicy.CUA_PATTERNS
    CUA_TOOL_NAMES = ChatToolPolicy.CUA_TOOL_NAMES
    GENERAL_RESEARCH_TOOL_NAMES = ChatToolPolicy.GENERAL_RESEARCH_TOOL_NAMES
    MAX_ROUTED_TOOLS = ChatToolPolicy.MAX_ROUTED_TOOLS
    DOMAIN_BASELINES = ChatToolPolicy.DOMAIN_BASELINES
    GREETING_PATTERNS = ChatToolPolicy.GREETING_PATTERNS
    PORTFOLIO_PATTERNS = ChatToolPolicy.PORTFOLIO_PATTERNS
    MACRO_PATTERNS = ChatToolPolicy.MACRO_PATTERNS
    TECHNICAL_PATTERNS = ChatToolPolicy.TECHNICAL_PATTERNS
    SYMBOL_PATTERNS = ChatToolPolicy.SYMBOL_PATTERNS
    SYSTEM_PATTERNS = ChatToolPolicy.SYSTEM_PATTERNS
    RESEARCH_PATTERNS = ChatToolPolicy.RESEARCH_PATTERNS
    INTEL_PATTERNS = ChatToolPolicy.INTEL_PATTERNS
    SKILL_PATTERNS = ChatToolPolicy.SKILL_PATTERNS
    LEARNING_PATTERNS = ChatToolPolicy.LEARNING_PATTERNS
    BACKTEST_PATTERNS = ChatToolPolicy.BACKTEST_PATTERNS
    TIMESFM_PATTERNS = ChatToolPolicy.TIMESFM_PATTERNS
    SENTIMENT_PATTERNS = ChatToolPolicy.SENTIMENT_PATTERNS
    REPORT_PATTERNS = ChatToolPolicy.REPORT_PATTERNS
    DATABASE_PATTERNS = ChatToolPolicy.DATABASE_PATTERNS
    WORKSPACE_PATTERNS = ChatToolPolicy.WORKSPACE_PATTERNS
    COMMAND_PATTERNS = ChatToolPolicy.COMMAND_PATTERNS
    _STOPWORDS = ChatToolPolicy.STOPWORDS
    DANGEROUS_DEV_TOOLS = ChatToolPolicy.DANGEROUS_DEV_TOOLS

    def __init__(self, all_tools: List[Dict[str, Any]]):
        self.all_tools = all_tools
        self.tool_map: Dict[str, Dict[str, Any]] = {t.get("name", ""): t for t in all_tools if t.get("name")}
        self._idf: Dict[str, float] = {}
        self._dispatcher = ChatToolDispatcher(self)
        self._semantic_index: Dict[str, Dict[str, float]] = self._build_semantic_index()

    def _tokenize(self, text: str) -> List[str]:
        return self._dispatcher.tokenize(text)

    def _build_semantic_index(self) -> Dict[str, Dict[str, float]]:
        """Build normalized TF-IDF vector index for all tools."""
        return self._dispatcher.build_semantic_index()

    def _semantic_vector_search(self, query: str, top_k: int = 10, min_score: float = 0.04) -> List[str]:
        """Run TF-IDF semantic search between query and tool profiles."""
        return self._dispatcher.semantic_vector_search(query, top_k=top_k, min_score=min_score)

    def update_tools(self, tools: List[Dict[str, Any]]) -> None:
        """Update or add new tools (e.g. dynamically loaded MCP tools) to the router."""
        changed = False
        for t in tools:
            name = t.get("name")
            if name and name not in self.tool_map:
                self.all_tools.append(t)
                self.tool_map[name] = t
                changed = True
        if changed:
            self._semantic_index = self._build_semantic_index()

    def _resolve_tool_entry(self, name: str) -> Optional[Dict[str, Any]]:
        """Resolve a tool name directly or via canonical aliases against `self.tool_map`."""
        return self._dispatcher.resolve_tool_entry(name)

    def _get_tools_by_names(self, names: List[str]) -> List[Dict[str, Any]]:
        return self._dispatcher.get_tools_by_names(names)

    def find_missing_referenced_tools(self) -> List[str]:
        """Audit static tool name lists on this router and return any unmapped names."""
        candidates: List[str] = [
            *self.CODING_TOOL_NAMES,
            *self.CUA_TOOL_NAMES,
            *self.GENERAL_RESEARCH_TOOL_NAMES,
        ]
        for group in self.DOMAIN_BASELINES.values():
            candidates.extend(group)
        missing: List[str] = []
        seen: set[str] = set()
        for name in candidates:
            if name in seen:
                continue
            seen.add(name)
            if self._resolve_tool_entry(name) is None:
                missing.append(name)
        return missing

    def _finalize_selected(
        self,
        selected: List[Dict[str, Any]],
        *,
        intent_domain: str = "trading",
        max_tools: int = MAX_ROUTED_TOOLS,
    ) -> List[Dict[str, Any]]:
        """Deduplicate, inject domain-appropriate progressive baseline, and enforce hard cap <= 16 tools."""
        return self._dispatcher.finalize_selected(selected, intent_domain=intent_domain, max_tools=max_tools)

    def _infer_intent_domain(self, tools: List[Dict[str, Any]], explicit_domain: Optional[str] = None) -> str:
        return self._dispatcher.infer_intent_domain(tools, explicit_domain=explicit_domain)

    def route_tools_for_query(
        self,
        query: str,
        *,
        domain: Optional[str] = None,
        model_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        max_tools: Optional[int] = None,
        is_admin: Optional[bool] = None,
        allow_developer_tools: Optional[bool] = None,
        intent_signals: Optional[Mapping[str, Any]] = None,
        prior_tools: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Hybrid Semantic Router with strict domain isolation, Decision-Model intent fusion,
        and adaptive tool budget (<=16 default; <=8 for COMPACT models).
        """
        strip_dangerous_tools = (is_admin is False) or (allow_developer_tools is False)
        effective_domain = domain
        routed_from_restricted_dev = False
        if strip_dangerous_tools and effective_domain in ("coding", "devops", "cua"):
            effective_domain = "trading"
            routed_from_restricted_dev = True

        selected = self._route_tools_core(query, domain=effective_domain, intent_signals=intent_signals)
        if not selected and not (prior_tools and query):
            return selected

        from monika.application.agent.chat_intent_fusion import strip_internal_routing_wrappers

        q_clean = strip_internal_routing_wrappers(str(query or ""))
        if (
            routed_from_restricted_dev
            and q_clean
            and re.search(
                r"\b(?:read_file|search_files|prd|agents\.md|readme|dokumen|file|fungsi|kode|arsitektur|cara\s+kerja)\b",
                q_clean,
                re.IGNORECASE,
            )
        ):
            ro_tools = self._get_tools_by_names(["read_file", "search_files"])
            if ro_tools:
                selected = [*ro_tools, *(selected or [])]

        if (
            prior_tools
            and q_clean
            and len(q_clean) <= 100
            and re.search(
                r"\b(?:lengkap|semua|semuanya|seluruh|hasilnya|detailnya|rinciannya|beserta|lanjut\w*|"
                r"yang\s+tadi|sebelumnya|bagaimana|maksudku|coba|complete|full|all\s+of\s+them|show\s+all|details?|more)\b",
                q_clean,
                re.IGNORECASE,
            )
        ):
            boosted = self._get_tools_by_names([str(t) for t in prior_tools if t])
            if boosted:
                eff_dom = effective_domain or self._infer_intent_domain(boosted, explicit_domain=domain)
                selected = self._finalize_selected(
                    [*boosted, *(selected or [])],
                    intent_domain=eff_dom,
                    max_tools=self.MAX_ROUTED_TOOLS,
                )

        if not selected:
            return selected

        if strip_dangerous_tools:
            selected = [
                td for td in selected if isinstance(td, dict) and td.get("name") not in self.DANGEROUS_DEV_TOOLS
            ]
            if not selected:
                return []

        adaptive_cap: Optional[int] = max(1, int(max_tools)) if max_tools is not None else None
        if adaptive_cap is None and (model_name or provider_name):
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

            settings_obj = getattr(self, "settings", None)
            adaptive_cap = resolve_port(
                "agent_runtime_ops_port", AgentRuntimeOpsPort
            ).resolve_compact_tool_budget_if_needed(
                model_name=model_name or "",
                provider_name=provider_name or "",
                settings=settings_obj if isinstance(settings_obj, dict) else None,
            )

        if adaptive_cap is not None:
            eff_domain = self._infer_intent_domain(selected, explicit_domain=domain)
            # Reserve >=2 dynamic LRU slots on compact tiers so describe_tool can always promote tools
            target_cap = (
                min(adaptive_cap, max(4, adaptive_cap - 2))
                if (adaptive_cap <= 10 and eff_domain in ("trading", "general"))
                else adaptive_cap
            )
            if len(selected) > target_cap:
                return self._finalize_selected(selected, intent_domain=eff_domain, max_tools=target_cap)
        return selected

    async def route_tools_for_query_async(
        self,
        query: str,
        *,
        domain: Optional[str] = None,
        model_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        max_tools: Optional[int] = None,
        is_admin: Optional[bool] = None,
        allow_developer_tools: Optional[bool] = None,
        intent_signals: Optional[Mapping[str, Any]] = None,
        prior_tools: Optional[Sequence[str]] = None,
        decision_clients: Optional[Sequence[Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Two-stage async routing: Stage-1 candidate pool + Decision Model Stage-2 rerank."""
        from monika.application.agent.chat_intent_fusion import strip_internal_routing_wrappers
        from monika.application.agent.routing.decision_tool_router import invoke_stage2_rerank

        q_clean = strip_internal_routing_wrappers(str(query or ""))
        eff_cap = max(1, int(max_tools)) if max_tools is not None else self.MAX_ROUTED_TOOLS
        if model_name or provider_name:
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

            settings_obj = getattr(self, "settings", None)
            compact_cap = resolve_port(
                "agent_runtime_ops_port", AgentRuntimeOpsPort
            ).resolve_compact_tool_budget_if_needed(
                model_name=model_name or "",
                provider_name=provider_name or "",
                settings=settings_obj if isinstance(settings_obj, dict) else None,
            )
            if compact_cap is not None:
                eff_cap = min(eff_cap, max(4, compact_cap - 2) if compact_cap <= 10 else compact_cap)

        candidates = list(
            self.route_tools_for_query(
                query,
                domain=domain,
                model_name=model_name,
                provider_name=provider_name,
                max_tools=max(eff_cap, self.MAX_ROUTED_TOOLS),
                is_admin=is_admin,
                allow_developer_tools=allow_developer_tools,
                intent_signals=intent_signals,
                prior_tools=prior_tools,
            )
        )
        if len(candidates) <= eff_cap or not decision_clients:
            return candidates[:eff_cap]

        eff_domain = self._infer_intent_domain(candidates, explicit_domain=domain)
        reranked = await invoke_stage2_rerank(
            q_clean,
            candidates,
            decision_clients=decision_clients,
            target_cap=eff_cap,
            fallback_scorer=lambda _q, cands, cap: self._finalize_selected(
                list(cands), intent_domain=eff_domain, max_tools=cap
            ),
        )
        return self._finalize_selected(reranked, intent_domain=eff_domain, max_tools=eff_cap)

    def _route_tools_core(
        self,
        query: str,
        *,
        domain: Optional[str] = None,
        intent_signals: Optional[Mapping[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Execute ordered explicit-domain, intent-fusion, and bounded semantic routing."""
        from monika.application.agent.chat_intent_fusion import (
            fuse_intent_and_semantic_tools,
            strip_internal_routing_wrappers,
        )

        if not query or not isinstance(query, str) or not query.strip():
            return self.all_tools

        q_clean = strip_internal_routing_wrappers(query)
        if not q_clean:
            return self.all_tools

        if (
            (not domain or str(domain).strip().lower() == "trading")
            and self.GREETING_PATTERNS.search(q_clean)
            and not self._dispatcher._has_functional_intent(q_clean)
        ):
            logger.info("ChatToolRouter: Selected ZERO-TOOL mode for conversational greeting")
            return []

        is_slash_cmd = q_clean.startswith("/")
        if is_slash_cmd:
            special_slash = self._dispatcher.route_special_intents(q_clean)
            if special_slash is not None:
                return special_slash

        if intent_signals and not is_slash_cmd:
            intent_val = str(intent_signals.get("intent") or "").strip().lower()
            is_greeting = bool(
                self.GREETING_PATTERNS.search(q_clean) and not self._dispatcher._has_functional_intent(q_clean)
            )
            if not is_greeting:
                fused = fuse_intent_and_semantic_tools(
                    self,
                    q_clean,
                    intent_signals=intent_signals,
                    explicit_domain=domain,
                )
                if fused is not None:
                    logger.info(
                        f"ChatToolRouter: Two-stage Decision routing selected {len(fused)} tools (intent={intent_val})"
                    )
                    return fused

        if domain:
            explicit = self._dispatcher.route_explicit_domain(q_clean, domain)
            if explicit is not None:
                return explicit

        special = self._dispatcher.route_special_intents(q_clean)
        if special is not None:
            return special

        return self._dispatcher.route_multi_domain_fallback(q_clean, domain=domain)
