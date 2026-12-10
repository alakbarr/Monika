# ==============================================================================
# Package: monika.application.agent.harness
# File: context_budget_manager.py
# ==============================================================================

"""
Context Budget, Pricing, Thinking-Budget Clamping, Capacity Adaptation, and Fallback Manager.
Coordinates domain turn cost/wall-clock ceilings, dynamic tool schema loading,
truncation guardrails, client fallback swapping, and adaptive thinking budget clamping.
"""

from __future__ import annotations

from collections import deque
from contextlib import asynccontextmanager
from decimal import Decimal
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from monika.application.agent.harness.dynamic_tool_loader import (
    PROTECTED_DYNAMIC_EVICTION_TOOLS,
    DynamicToolLoader,
)
from monika.application.agent.harness.stream_relay import StreamRelay
from monika.application.agent.harness.turn_budget import (
    DEFAULT_MAX_PARALLEL_TOOL_CALLS,
    DEFAULT_MAX_STEPS_PER_TURN,
    DEFAULT_MAX_TURN_COST_USD,
    DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS,
    DEFAULT_TURN_TIMEOUT_SECONDS,
    _DOMAIN_BUDGET_FALLBACKS,
    calculate_turn_cost_usd,
    resolve_domain_turn_budgets,
)
from monika.application.analysis.tools.tool_guardrails import DATA_READ_TOOLS
from monika.core.analytics.pricing import CanonicalUsage, cost_decimal_from_canonical, is_free_tier

logger = logging.getLogger("Monika.Application.Agent.ContextBudgetManager")


class ContextBudgetManager:
    """Manages turn budgets, capacity adaptation, dynamic tool LRU, thinking budget, and fallback swap."""

    _PROTECTED_DYNAMIC_EVICTION_TOOLS = PROTECTED_DYNAMIC_EVICTION_TOOLS

    @staticmethod
    def stub_exploration_tools(
        tools: List[Dict[str, Any]],
        called_tools: Set[str],
        *,
        cache_enabled: Optional[bool] = None,
        client: Any = None,
        settings: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Compress descriptions of called exploration tools when KV prefix caching is inactive."""
        freeze_for_cache = cache_enabled is True or (
            cache_enabled is None
            and client is not None
            and DynamicToolLoader.is_kv_cache_tool_freeze_enabled(client, settings)
        )
        if freeze_for_cache:
            # Keep every tool schema byte-identical across turns so provider KV-cache prefix hash stays 100% invariant.
            return list(tools)

        non_stubbed = {
            "propose_action",
            "exit_plan_mode",
            "read_file",
            "edit_file",
            "write_file",
            "patch_source_file",
            "apply_file_patch",
            "file_tools",
            "run_command",
            "run_terminal_command",
            "execute_code",
            "calculate_position_size",
            "validate_trade_risk",
            "load_tool_category",
            "invoke_deferred_tool",
        }
        stubbed: List[Dict[str, Any]] = []
        for tool in tools:
            if not isinstance(tool, dict):
                stubbed.append(tool)
                continue
            name = tool.get("name") or tool.get("function", {}).get("name", "")
            if name in called_tools and not str(name).startswith("submit_") and name not in non_stubbed:
                cloned = dict(tool)
                short_desc = (
                    "Previously executed exploration tool (previously executed exploration tool; reuse prior data)."
                )
                if "function" in cloned and isinstance(cloned["function"], dict):
                    fn = dict(cloned["function"])
                    fn["description"] = short_desc
                    cloned["function"] = fn
                else:
                    cloned["description"] = short_desc
                stubbed.append(cloned)
            else:
                stubbed.append(tool)
        return stubbed

    @staticmethod
    def apply_truncation_guardrail(
        messages: List[Dict[str, Any]],
        system_prompt: Any = "",
        stage_name: str = "general",
    ) -> List[Dict[str, Any]]:
        """Preserve first user message and extract 8 cross-domain working state sections before trimming."""
        if not messages:
            return []

        facts: List[str] = []
        sections: Dict[str, List[str]] = {
            "research_sources": [],
            "indicator_code_version": [],
            "oos_metrics": [],
            "user_chart_drawings": [],
            "active_mission_id": [],
            "pending_goals": [],
            "quant_facts": [],
            "constraints": [],
        }

        def _append_unique(bucket: str, val: str) -> None:
            clean = str(val or "").strip()[:160]
            if clean and clean not in sections[bucket] and len(sections[bucket]) < 4:
                sections[bucket].append(clean)

        section_key_map: Dict[str, tuple[str, ...]] = {
            "research_sources": ("url", "source", "sources", "citations"),
            "indicator_code_version": ("script_name", "file_path", "path", "version"),
            "oos_metrics": ("profit_factor", "sharpe", "oos_pf", "win_rate", "max_drawdown_pct"),
            "user_chart_drawings": ("drawings", "zones", "chart_annotations", "symbol"),
            "active_mission_id": ("mission_id", "active_mission_id"),
            "pending_goals": ("goal", "pending_todos", "next_step"),
            "constraints": ("negative_constraints", "risk_verdict", "constraint", "max_risk_pct"),
        }

        def _ingest_dict(data: Dict[str, Any]) -> None:
            if "atr_14" in data:
                facts.append(f"ATR_14={data['atr_14']}")
                _append_unique("quant_facts", f"ATR_14={data['atr_14']}")
            latest = data.get("latest")
            if isinstance(latest, dict) and "close" in latest and "date" in latest:
                facts.append(f"Latest_Close={latest['close']} on {latest['date']}")
                _append_unique("quant_facts", f"Latest_Close={latest['close']} on {latest['date']}")
            if "trend_5d" in data:
                facts.append(f"Trend_5d={data['trend_5d']}")
                _append_unique("quant_facts", f"Trend_5d={data['trend_5d']}")
            if "risk_sentiment" in data:
                facts.append(f"Risk_Sentiment={data['risk_sentiment']}")
                _append_unique("quant_facts", f"Risk_Sentiment={data['risk_sentiment']}")
            for sec_name, keys in section_key_map.items():
                for k in keys:
                    if k in data and data[k] not in (None, "", [], {}):
                        _append_unique(sec_name, f"{k}={data[k]}")

        for m in messages:
            content = m.get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        raw = str(b.get("content", ""))
                        try:
                            parsed = json.loads(raw)
                            if isinstance(parsed, dict):
                                _ingest_dict(parsed)
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")

        section_parts = [f"{sec}: " + "; ".join(items) for sec, items in sections.items() if items]
        all_parts = facts + [p for p in section_parts if p not in facts]
        summary = "CONTEXT WINDOW STATE SUMMARY: " + (", ".join(all_parts) if all_parts else "prior turns compacted")
        first = dict(messages[0])
        tail = [dict(m) for m in messages[-2:]] if len(messages) > 2 else []
        return [first, {"role": "user", "content": summary}, *tail]

    @staticmethod
    def schema_tool_name(schema: Any) -> str:
        return DynamicToolLoader.schema_tool_name(schema)

    @staticmethod
    def is_protected_from_dynamic_eviction(tool_name: str) -> bool:
        return DynamicToolLoader.is_protected_from_dynamic_eviction(tool_name)

    @staticmethod
    def resolve_registered_tool_category(tool_name: str) -> Optional[str]:
        return DynamicToolLoader.resolve_registered_tool_category(tool_name)

    @staticmethod
    def filter_loaded_tools_for_role(
        task_role: Optional[str],
        category: str,
        schemas: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        return DynamicToolLoader.filter_loaded_tools_for_role(task_role, category, schemas)

    @staticmethod
    def cap_dynamic_tools_for_capacity(
        llm_client: Any,
        settings: Optional[Dict[str, Any]],
        candidates: List[Dict[str, Any]],
        *,
        current_active_count: int,
    ) -> List[Dict[str, Any]]:
        return DynamicToolLoader.cap_dynamic_tools_for_capacity(
            llm_client,
            settings,
            candidates,
            current_active_count=current_active_count,
        )

    @staticmethod
    def promote_dynamic_tools_with_lru(
        llm_client: Any,
        settings: Optional[Dict[str, Any]],
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        candidates: List[Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
    ) -> List[Dict[str, Any]]:
        return DynamicToolLoader.promote_dynamic_tools_with_lru(
            llm_client,
            settings,
            active_tools,
            active_tool_name_set,
            candidates,
            dynamic_promoted_lru,
        )

    @classmethod
    def prune_tools_for_recovery(
        cls,
        tools: List[Dict[str, Any]],
        *,
        stage_name: str,
        mandatory_tool_fn: Callable[[str], Optional[str]],
    ) -> List[Dict[str, Any]]:
        """Keep mandatory and core read tools when EmptyResponseGuard requests recovery pruning."""
        if len(tools) <= 1:
            return list(tools)
        mandatory = mandatory_tool_fn(stage_name)
        target_cap = max(1, min(3, len(tools) - 1))

        selected: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        if mandatory:
            for t in tools:
                n = cls.schema_tool_name(t)
                if n == mandatory and n not in seen:
                    selected.append(t)
                    seen.add(n)
                    break
        for t in tools:
            if len(selected) >= target_cap:
                break
            n = cls.schema_tool_name(t)
            if not n or n in seen:
                continue
            if n in DATA_READ_TOOLS or n.startswith(("get_", "read_", "fetch_")):
                selected.append(t)
                seen.add(n)
        if not selected:
            selected.append(tools[0])
        return selected

    @staticmethod
    async def maybe_proactively_compact_surface(
        harness: Any,
        ctx: Any,
        system_prompt: Any = "",
    ) -> List[Dict[str, Any]]:
        """Proactively compact SessionSurface before context overflow when compactor triggers."""
        current_messages = ctx.active_surface.derive_messages(include_system=False)
        compactor = getattr(harness, "compactor", None)
        if compactor is None or not current_messages:
            return current_messages
        try:
            raw_h_cw = getattr(harness, "context_window", 0)
            ctx_win = (
                int(raw_h_cw)
                if isinstance(raw_h_cw, (int, float)) and not isinstance(raw_h_cw, bool) and raw_h_cw > 0
                else 0
            )
            if ctx_win <= 0:
                client = getattr(harness, "llm_client", None)
                raw_c_cw = getattr(client, "context_window", 0)
                ctx_win = (
                    int(raw_c_cw)
                    if isinstance(raw_c_cw, (int, float)) and not isinstance(raw_c_cw, bool) and raw_c_cw > 0
                    else 0
                )
            if ctx_win <= 0:
                from monika.domain.ports.runtime_ports import get_model_capabilities

                client = getattr(harness, "llm_client", None)
                m_id = str(getattr(client, "model_name", None) or getattr(client, "model", None) or "")
                ctx_win = int(getattr(get_model_capabilities(m_id), "context_window", 128000) or 128000)
            # Fast char pre-check before touching compactor on short interactive turns
            est_chars = sum(len(str(m.get("content", ""))) for m in current_messages)
            if est_chars < int(ctx_win * 2.4):
                return current_messages
            domain_profile = getattr(harness, "domain_profile", None)
            if hasattr(compactor, "check_and_compact_async"):
                compacted = await compactor.check_and_compact_async(
                    current_messages,
                    context_window=ctx_win,
                    system_prompt=system_prompt,
                    tools=ctx.active_tools,
                    settings=getattr(harness, "settings", None),
                    domain_profile=domain_profile,
                )
            elif hasattr(compactor, "check_and_compact"):
                compacted = compactor.check_and_compact(
                    current_messages,
                    context_window=ctx_win,
                    domain_profile=domain_profile,
                )
            else:
                return current_messages
            if (
                isinstance(compacted, list)
                and compacted is not current_messages
                and len(compacted) <= len(current_messages)
            ):
                from monika.application.agent.harness.message_repair import repair_message_history

                repaired = repair_message_history(compacted)
                ctx.active_surface.replace_non_system_messages(repaired, event_type="compaction/summary")
                return ctx.active_surface.derive_messages(include_system=False)
        except Exception as exc:
            logger.debug(f"[ContextBudgetManager] Proactive compaction check skipped: {exc}")
        return current_messages

    @staticmethod
    def capture_client_thinking_state(client: Any) -> Dict[str, Any]:
        """Snapshot mutable thinking attributes on client so run_loop restores them on exit."""
        return {
            "has_budget": hasattr(client, "thinking_budget"),
            "thinking_budget": getattr(client, "thinking_budget", None),
            "has_level": hasattr(client, "thinking_level"),
            "thinking_level": getattr(client, "thinking_level", None),
            "has_resolved": hasattr(client, "resolved_thinking_level"),
            "resolved_thinking_level": getattr(client, "resolved_thinking_level", None),
        }

    @staticmethod
    def restore_client_thinking_state(client: Any, snapshot: Dict[str, Any]) -> None:
        """Restore thinking attributes saved at loop entry."""
        if client is None or not snapshot:
            return
        if snapshot.get("has_budget"):
            client.thinking_budget = snapshot["thinking_budget"]
        if snapshot.get("has_level"):
            client.thinking_level = snapshot["thinking_level"]
        if snapshot.get("has_resolved"):
            client.resolved_thinking_level = snapshot["resolved_thinking_level"]

    @classmethod
    def apply_turn_thinking_budget(
        cls,
        harness: Any,
        *,
        turns: int,
        called_tools: Set[str],
        base_thinking_level: str,
        escalation_steps: int,
        touched_snapshots: Dict[int, Tuple[Any, Dict[str, Any]]],
    ) -> Optional[int]:
        """Compute and apply turn-phase adaptive thinking budget with answer-headroom clamping."""
        client = harness.llm_client
        set_fn = harness._get_real_client_method(client, "set_thinking_budget")
        if client is None or set_fn is None:
            return None

        lvl_clean = (base_thinking_level or "none").strip().lower()
        if lvl_clean in ("none", "off") and escalation_steps <= 0:
            return None

        if id(client) not in touched_snapshots:
            touched_snapshots[id(client)] = (client, cls.capture_client_thinking_state(client))

        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
        eff_base = (
            "none"
            if lvl_clean in ("none", "off") and not escalation_steps
            else ("medium" if lvl_clean in ("none", "off") else lvl_clean)
        )
        raw_budget = runtime_ops.resolve_turn_thinking_budget(
            turn=turns,
            called_tools=called_tools,
            base_thinking=eff_base,
            is_agentic=True,
            domain_profile=harness.domain_profile,
            task_role=harness.task_role,
        )
        if raw_budget <= 0:
            set_fn(0)
            return 0
        if escalation_steps > 0:
            ladder = (1024, 4096, 10000, 16000)
            idx = min(len(ladder) - 1, next((i for i, v in enumerate(ladder) if v >= raw_budget), 0) + escalation_steps)
            raw_budget = max(raw_budget, ladder[idx])

        prov_name = StreamRelay.get_client_str_attr(client, "provider_name", "provider", default="")
        model_name = StreamRelay.get_client_str_attr(client, "model_name", "model", default="")
        if harness.task_role:
            from monika.core.config.role_profiles import get_role_capability_profile

            min_reserve = get_role_capability_profile(harness.task_role).min_answer_tokens
        else:
            min_reserve = 2048 if harness.domain_profile in ("coding", "research", "cua") else 1024
        active_max = getattr(harness, "_active_max_tokens", None)
        base_client_max = getattr(client, "_base_max_tokens", None)
        has_active_max = isinstance(active_max, int) and not isinstance(active_max, bool)
        has_base_client_max = isinstance(base_client_max, int) and not isinstance(base_client_max, bool)
        raw_req_max = (
            active_max
            if has_active_max
            else (base_client_max if has_base_client_max else getattr(client, "max_tokens", None))
        )
        req_max_tok = raw_req_max if isinstance(raw_req_max, int) and not isinstance(raw_req_max, bool) else None
        client_tb = getattr(client, "thinking_budget", 0)
        includes_thinking = bool(
            not has_active_max
            and not has_base_client_max
            and req_max_tok is not None
            and isinstance(client_tb, int)
            and not isinstance(client_tb, bool)
            and client_tb > 0
        )
        max_tok = runtime_ops.resolve_effective_max_tokens(
            model_name=model_name,
            provider_name=prov_name,
            requested_max_tokens=req_max_tok,
            thinking_budget=raw_budget,
            thinking_level=eff_base,
            settings=harness.settings,
            min_answer_headroom=min_reserve,
            max_tokens_includes_thinking=includes_thinking,
        )
        clamped = runtime_ops.clamp_thinking_budget_to_answer_room(raw_budget, max_tok, min_answer_tokens=min_reserve)
        if clamped > 0 or lvl_clean not in ("none", "off"):
            set_fn(clamped)
            return clamped
        return None

    @staticmethod
    def adapt_surface_and_tools_for_client(
        harness: Any,
        *,
        stage_name: str,
        target_client: Any,
        active_tools: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Recompile system prompt and prune active tools to match swapped client capacity."""
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
        tgt_prov = StreamRelay.get_client_str_attr(target_client, "provider", "provider_name", default="")
        tgt_model = StreamRelay.get_client_str_attr(target_client, "model", "model_name", default="")
        target_tier = runtime_ops.resolve_prompt_capacity_tier(
            model_name=tgt_model,
            provider_name=tgt_prov,
            settings=harness.settings,
        )

        if isinstance(harness._surface_node_0, str) and harness._surface_node_0.strip():
            harness._surface_node_0 = runtime_ops.compile_system_prompt_for_capacity(
                harness._surface_node_0,
                model_name=tgt_model,
                provider_name=tgt_prov,
                settings=harness.settings,
                tier=target_tier,
            )

        if harness._active_surface is not None:
            for evt in harness._active_surface._event_by_seq.values():
                if evt.event_type == "system/message" and isinstance(evt.message, dict):
                    sys_txt = evt.message.get("content")
                    if isinstance(sys_txt, str) and sys_txt.strip():
                        compacted = runtime_ops.compile_system_prompt_for_capacity(
                            sys_txt,
                            model_name=tgt_model,
                            provider_name=tgt_prov,
                            settings=harness.settings,
                            tier=target_tier,
                        )
                        evt.message["content"] = compacted
                        if harness._surface_node_0 is None:
                            harness._surface_node_0 = compacted

        tools_target = active_tools if active_tools is not None else getattr(harness, "_active_tools_ref", None)
        if isinstance(tools_target, list) and tools_target:
            preserved_priority = [n for n in (ContextBudgetManager.schema_tool_name(t) for t in tools_target) if n]
            pruned = runtime_ops.filter_tool_schemas_for_capacity(
                tools_target,
                model_name=tgt_model,
                provider_name=tgt_prov,
                settings=harness.settings,
                priority_names=preserved_priority or None,
                task_role=harness.task_role or stage_name,
                domain_profile=harness.domain_profile,
            )
            if len(pruned) != len(tools_target) or pruned != tools_target:
                tools_target[:] = pruned

    @classmethod
    def try_fallback_swap(
        cls,
        harness: Any,
        stage_name: str,
        exc: Optional[Exception] = None,
        active_tools: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """Swap primary client to configured fallback_client or next FallbackClientWrapper slot."""
        if harness._fallback_used:
            return False

        target_client: Any = None
        if harness.fallback_client is not None and harness.llm_client is not harness.fallback_client:
            target_client = harness.fallback_client
        else:
            fallbacks = getattr(harness.llm_client, "fallbacks", None)
            get_slot_client = getattr(harness.llm_client, "_get_client", None)
            if isinstance(fallbacks, (list, tuple)) and fallbacks and callable(get_slot_client):
                active_slot = str(getattr(harness.llm_client, "_active_slot", "primary") or "primary")
                if active_slot == "primary":
                    next_slot = "fallback_1"
                elif active_slot.startswith("fallback_"):
                    try:
                        next_idx = int(active_slot.split("_", 1)[1]) + 1
                        next_slot = f"fallback_{next_idx}" if next_idx <= len(fallbacks) else ""
                    except ValueError:
                        next_slot = ""
                else:
                    next_slot = ""
                if next_slot:
                    candidate = get_slot_client(next_slot)
                    if candidate is not None and candidate is not harness.llm_client:
                        target_client = candidate

        if target_client is None or harness.llm_client is target_client:
            return False

        from monika.application.agent.harness.message_repair import transform_messages_for_target_model
        from monika.application.agent.harness.turn_liveness import get_active_turn_watchdog

        harness._fallback_used = True
        active_wd = get_active_turn_watchdog(harness.llm_client)
        harness.llm_client = target_client
        if active_wd is not None:
            set_wd_fn = StreamRelay.get_real_client_method(target_client, "set_active_watchdog")
            if set_wd_fn is not None:
                set_wd_fn(active_wd)
        tgt_prov = StreamRelay.get_client_str_attr(harness.llm_client, "provider", "provider_name", default="")
        tgt_model = StreamRelay.get_client_str_attr(harness.llm_client, "model", "model_name", default="")
        if harness._active_surface is not None:
            for evt in harness._active_surface._event_by_seq.values():
                if evt.message and evt.message.get("role") in ("assistant", "model"):
                    transformed = transform_messages_for_target_model(
                        [evt.message],
                        target_provider=tgt_prov,
                        target_model=tgt_model,
                    )
                    evt.message.clear()
                    evt.message.update(transformed[0])
        harness._adapt_surface_and_tools_for_client(
            stage_name=stage_name,
            target_client=target_client,
            active_tools=active_tools,
        )
        logger.warning(
            f"[UnifiedAgentLoop] Stage '{stage_name}' swapped to fallback client "
            f"(provider={tgt_prov or 'unknown'}, model={tgt_model or 'unknown'}): {exc}"
        )
        return True

    @staticmethod
    def resolve_is_free_tier(client: Any) -> bool:
        entry_model_id = StreamRelay.get_client_str_attr(client, "model_name", "model", default="")
        entry_prov_name = StreamRelay.get_client_str_attr(client, "provider_name", "provider", default="")
        has_free_pool = bool(getattr(client, "free_api_keys", None))
        return (
            is_free_tier(
                entry_model_id,
                provider=entry_prov_name,
                is_direct_free_tier=(True if has_free_pool else None),
            )
            if (entry_model_id or has_free_pool)
            else False
        )

    @staticmethod
    def compute_step_cost_decimal(model_id: str, in_tok: int, out_tok: int, cached_tok: int) -> Decimal:
        step_usage = CanonicalUsage(
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=cached_tok,
        )
        step_cost_dec = cost_decimal_from_canonical(model_id, step_usage)
        if step_cost_dec <= Decimal("0") and (in_tok > 0 or out_tok > 0):
            step_cost_dec = (Decimal(str(in_tok)) * Decimal("1.0") + Decimal(str(out_tok)) * Decimal("3.0")) / Decimal(
                "1000000"
            )
        return step_cost_dec

    @staticmethod
    def maybe_extend_elastic_turns(
        todo_state: Optional[Any],
        *,
        is_stalled: bool,
        base_max_turns: int,
        turns: int,
        effective_max_turns: int,
        elastic_max_turns_ceiling: int,
        max_total_steps: int,
        unpersisted_validation_failures: Set[str],
        has_unverified_edits: bool = False,
    ) -> Tuple[int, int]:
        """Extend turn horizon by +2 when making non-stalled progress near the turn boundary."""
        if (
            is_stalled
            or base_max_turns < 4
            or turns < effective_max_turns - 1
            or effective_max_turns >= elastic_max_turns_ceiling
        ):
            return effective_max_turns, max_total_steps
        has_pending_todos = bool(todo_state and todo_state.has_items() and not todo_state.audit_completion()[0])
        if unpersisted_validation_failures or has_unverified_edits or has_pending_todos:
            new_turns = min(effective_max_turns + 2, elastic_max_turns_ceiling)
            return new_turns, max(max_total_steps, new_turns * 3)
        return effective_max_turns, max_total_steps

    @staticmethod
    @asynccontextmanager
    async def acquire_optional_transport_slot(llm_client: Any):
        """Acquire a provider's optional transport slot outside per-turn execution timeouts."""
        if getattr(llm_client, "supports_transport_slot", False) is True:
            async with llm_client.acquire_transport_slot():
                yield
        else:
            yield

    @staticmethod
    def is_timeout_exception(exc: Exception) -> bool:
        """Identify TimeoutError, HTTP 504, and OpenAI/httpx timeout exceptions uniformly."""
        return (
            isinstance(exc, TimeoutError)
            or type(exc).__name__ in ("APITimeoutError", "ReadTimeout", "ConnectTimeout", "TimeoutException")
            or getattr(exc, "status_code", None) == 504
        )

    @staticmethod
    def clamp_step_timeout(effective_timeout: float, deadline: Optional[float]) -> float:
        """Clamp an individual LLM step timeout to the remaining loop deadline."""
        base = max(0.05, float(effective_timeout))
        if deadline is None:
            return base
        return min(base, max(min(base, 10.0), deadline - time.monotonic()))

    @staticmethod
    def compute_loop_deadline_budget(
        effective_timeout: float,
        effective_wall_clock_limit: Optional[float],
        effective_max_turns: int,
    ) -> float:
        """Compute outer loop safety deadline budget without truncating wall-clock multi-turn runs."""
        if effective_wall_clock_limit is not None:
            return max(effective_wall_clock_limit + 180.0, effective_timeout)
        return max(effective_timeout * max(1, min(effective_max_turns, 4)), effective_timeout)

    @staticmethod
    def maybe_inject_wall_clock_wrapup(
        harness: Any,
        ctx: Any,
        wall_clock_mgr: Any,
        stage_name: str,
    ) -> bool:
        """Inject a one-time 80% wall-clock wrap-up notice (mandatory-tool-aware when applicable)."""
        if wall_clock_mgr is None or stage_name in ("offline", "test") or not wall_clock_mgr.should_inject_wrapup():
            return False
        wall_clock_mgr.mark_wrapup_injected()
        m_tool = harness.get_mandatory_tool_for_stage(stage_name)
        pending_m = (
            m_tool
            if (m_tool and (m_tool not in ctx.called_tools or m_tool in ctx.unpersisted_validation_failures))
            else None
        )
        ctx.active_surface.append_event(
            event_type="user/message",
            message={"role": "user", "content": wall_clock_mgr.get_wrapup_notice(pending_m)},
            surface_op="append",
        )
        return True

    @staticmethod
    def prepare_mandatory_grace_turn(
        harness: Any,
        ctx: Any,
        stage_name: str,
        deadline: float,
        now: float,
        *,
        reason: str = "wall_clock",
    ) -> Optional[Tuple[List[Dict[str, Any]], float, str]]:
        """Prepare and announce a single mandatory-tool-only grace submission turn."""
        mandatory_tool = harness.get_mandatory_tool_for_stage(stage_name)
        is_unpersisted = bool(
            mandatory_tool
            and mandatory_tool in ctx.active_tool_name_set
            and (mandatory_tool not in ctx.called_tools or mandatory_tool in ctx.unpersisted_validation_failures)
        )
        remaining = deadline - now
        if not is_unpersisted or remaining < 45.0:
            return None
        grace_tools = [t for t in ctx.active_tools if harness._schema_tool_name(t) == mandatory_tool]
        if not grace_tools:
            return None
        grace_timeout = min(180.0, max(30.0, remaining - 15.0))
        grace_tool_name = str(mandatory_tool)
        harness._next_turn_tool_choice = {"type": "function", "function": {"name": grace_tool_name}}
        reason_text = "Maximum tool turn budget reached" if reason == "turn_budget" else "Wall-clock budget expired"
        ctx.active_surface.append_event(
            event_type="user/message",
            message={
                "role": "user",
                "content": (
                    f"[SYSTEM GRACE SUBMISSION TURN]: {reason_text}. All read tools are disabled. "
                    f"Immediately call `{grace_tool_name}` now using your gathered findings."
                ),
            },
            surface_op="append",
        )
        return grace_tools, grace_timeout, grace_tool_name

    @staticmethod
    def check_turn_budget_limits(
        *,
        now: float,
        start_time: float,
        deadline: float,
        effective_timeout: float,
        turns: int,
        effective_turn_cost_limit: Optional[float],
        is_currently_free_tier: bool,
        turn_cost_usd: float,
        effective_wall_clock_limit: Optional[float],
        stage_name: str,
        loop_budget: Optional[float] = None,
    ) -> Optional[Tuple[str, Optional[str]]]:
        """Evaluate turn timeout, USD cost governor, and wall-clock governor limits."""
        if now >= deadline:
            reported = loop_budget if loop_budget is not None else effective_timeout
            return "timeout", f"Turn loop timed out after {reported:.1f}s at turn {turns}"
        if (
            effective_turn_cost_limit is not None
            and not is_currently_free_tier
            and turn_cost_usd >= effective_turn_cost_limit
        ):
            logger.warning(
                f"[UnifiedAgentLoop] Turn {turns} hit financial governor limit "
                f"(${turn_cost_usd:.4f} >= ${effective_turn_cost_limit:.2f}). Halting micro-steps."
            )
            return "cost_governor", None
        if (
            effective_wall_clock_limit is not None
            and (now - start_time) >= effective_wall_clock_limit
            and stage_name not in ("offline", "test")
        ):
            logger.warning(
                f"[UnifiedAgentLoop] Turn {turns} hit freshness wall-clock limit "
                f"({now - start_time:.1f}s >= {effective_wall_clock_limit:.1f}s). Halting micro-steps."
            )
            return "wall_clock_governor", None
        return None


__all__ = [
    "ContextBudgetManager",
    "DEFAULT_MAX_PARALLEL_TOOL_CALLS",
    "DEFAULT_MAX_STEPS_PER_TURN",
    "DEFAULT_MAX_TURN_COST_USD",
    "DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS",
    "DEFAULT_TURN_TIMEOUT_SECONDS",
    "DynamicToolLoader",
    "PROTECTED_DYNAMIC_EVICTION_TOOLS",
    "_DOMAIN_BUDGET_FALLBACKS",
    "calculate_turn_cost_usd",
    "resolve_domain_turn_budgets",
]
