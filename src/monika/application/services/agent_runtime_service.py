# ==============================================================================
# File: application/services/agent_runtime_service.py
# Description: Application Facade Decoupling Interfaces from Infrastructure LLM/DB
# ==============================================================================

from __future__ import annotations

import inspect
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.config.settings import load_settings
from monika.core.security.tool_classification import is_broker_write_tool

if TYPE_CHECKING:
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop

logger = logging.getLogger("TradingAgent.Application.AgentRuntimeFacade")


class _WorkspaceScopedRegistryExecutor:
    """Workspace-scoped tool executor for IDE/ACP turns (forbids broker-write tools)."""

    def __init__(self, workspace_cwd: str) -> None:
        self._ctx = {"workspace_cwd": workspace_cwd, "allow_broker_write": False}

    def get_tool_schema(self, tool_name: str) -> Optional[Dict[str, Any]]:
        entry = unified_tool_registry.get_tool(tool_name)
        return entry.get_openai_schema() if entry is not None else None

    async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> str:
        if is_broker_write_tool(tool_name):
            return f"[BLOCKED] Broker-write tool '{tool_name}' is forbidden in ACP IDE sessions."
        return await unified_tool_registry.dispatch(
            tool_name,
            arguments,
            context=self._ctx,
            session=session,
        )


class AgentRuntimeFacade:
    """Application facade isolating interface layers from infrastructure LLM/DB wiring."""

    @staticmethod
    def resolve_llm_client(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
        from monika.core.container import resolve_port
        from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

        resolved_settings = settings if isinstance(settings, dict) else load_settings()
        return resolve_port("model_provider_port", ModelProviderGatewayPort).resolve_client_for_role(
            task_role,
            resolved_settings,
        )

    @staticmethod
    def create_acp_default_loop(settings: Optional[Dict[str, Any]] = None) -> UnifiedAgentLoop:
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
        from monika.core.config.role_profiles import get_role_capability_profile

        loaded_settings = dict(settings) if isinstance(settings, dict) else load_settings()
        return UnifiedAgentLoop(
            llm_client=None,
            settings=loaded_settings,
            max_tool_turns=get_role_capability_profile("coding_agent").max_turns,
            domain_profile="coding",
            task_role="coding_agent",
            guard_context={"allow_broker_write": False, "domain_profile": "coding"},
        )

    @classmethod
    async def run_acp_turn(
        cls,
        *,
        unified_loop: Any,
        prompt: str,
        workspace_cwd: str,
        prior_history: List[Dict[str, Any]],
        settings: Dict[str, Any],
        plan_mode: bool = False,
        enable_permission_prompts: bool = True,
        on_text_delta: Optional[Callable[[str], Any]] = None,
        approval_callback: Optional[Callable[[str, str, Dict[str, Any]], Any]] = None,
        cancel_event: Any = None,
    ) -> str:
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop

        acp_role = "plan_architect" if plan_mode else "coding_agent"
        eff_settings = dict(settings or getattr(unified_loop, "settings", {}) or {})

        llm_client = getattr(unified_loop, "llm_client", None)
        if llm_client is None:
            try:
                llm_client = cls.resolve_llm_client(acp_role, eff_settings)
            except Exception as cli_err:
                logger.warning("[AgentRuntimeFacade] Failed resolving LLM client for '%s': %s", acp_role, cli_err)

        session_executor = getattr(unified_loop, "tool_executor", None) or _WorkspaceScopedRegistryExecutor(
            workspace_cwd
        )

        if isinstance(unified_loop, UnifiedAgentLoop):
            from monika.core.config.role_profiles import get_role_capability_profile

            role_max_turns = int(get_role_capability_profile(acp_role).max_turns)
            base_turns = int(getattr(unified_loop, "max_tool_turns", role_max_turns) or role_max_turns)
            run_target = UnifiedAgentLoop(
                llm_client=llm_client,
                tool_executor=session_executor,
                fallback_client=getattr(unified_loop, "fallback_client", None),
                max_tool_turns=max(base_turns, role_max_turns),
                max_steps_per_turn=int(getattr(unified_loop, "max_steps_per_turn", 12) or 12),
                per_turn_timeout_seconds=getattr(unified_loop, "per_turn_timeout_seconds", None),
                settings=eff_settings,
                execution_service=getattr(unified_loop, "execution_service", None),
                guardrail_controller=getattr(unified_loop, "guardrail_controller", None),
                order_reconciler=getattr(unified_loop, "order_reconciler", None),
                domain_profile="coding",
                task_role=acp_role,
            )
        else:
            run_target = unified_loop

        raw_model = getattr(llm_client, "model_name", None) or getattr(llm_client, "model", None)
        raw_prov = getattr(llm_client, "provider_name", None) or getattr(llm_client, "provider", None)
        model_str = raw_model if isinstance(raw_model, str) else ""
        prov_str = raw_prov if isinstance(raw_prov, str) else ""

        compiled = compile_four_block_prompt(
            task_role=acp_role,
            domain_profile="coding",
            task_prompt=prompt,
            extra_volatile=[f"Workspace CWD: {workspace_cwd}"],
            settings=eff_settings,
            model_name=model_str,
            provider_name=prov_str,
            include_skills_index=True,
            include_workspace_instructions=True,
            workspace_cwd=Path(workspace_cwd),
        )
        from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

        acp_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
            list(
                ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS)).route_tools_for_query(
                    prompt,
                    domain="coding",
                    model_name=model_str or None,
                    provider_name=prov_str or None,
                )
            ),
            llm_client,
            eff_settings,
        )
        messages_payload = compiled.apply_to_messages(prior_history, task_text=prompt)
        run_kwargs: Dict[str, Any] = {
            "session": None,
            "system_prompt": compiled.system_prompt,
            "messages": messages_payload,
            "tools": acp_tools,
            "stage_name": "acp_ide",
            "guard_context": {
                "allow_broker_write": False,
                "interactive_chat": True,
                "task_role": acp_role,
                "domain_profile": "coding",
                "is_plan_mode": bool(acp_role == "plan_architect"),
                "plan_mode": bool(acp_role == "plan_architect"),
                "workspace_cwd": workspace_cwd,
            },
            "on_text_delta": on_text_delta,
            "cancel_event": cancel_event,
        }
        if enable_permission_prompts and approval_callback is not None:
            run_kwargs["require_approval"] = True
            run_kwargs["approval_callback"] = approval_callback

        res = await run_target.run_loop(**run_kwargs)
        if isinstance(res, dict):
            return str(res.get("final_text") or "")
        return str(getattr(res, "final_text", "") or "")

    @staticmethod
    async def run_gateway_unified_turn(
        *,
        agent: Any,
        session_id: str,
        user_text: str,
        metadata: Dict[str, Any],
        on_text_delta: Optional[Callable[[str], Any]] = None,
    ) -> tuple[str, Dict[str, int]]:
        """Execute a gateway OpenAI chat-completions turn cleanly inside application layer."""
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
        from monika.application.analysis.tools.tool_executor import ToolExecutor
        from monika.core.container import resolve_port
        from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)

        settings = getattr(agent, "settings", {}) or {}
        is_admin = bool((metadata or {}).get("is_admin", False) or getattr(agent, "is_admin", False))
        raw_msgs_obj = metadata.get("messages")
        raw_messages: List[Dict[str, Any]] = (
            [m for m in raw_msgs_obj if isinstance(m, dict)] if isinstance(raw_msgs_obj, list) else []
        )
        system_notes = [
            str(m.get("content", "")).strip()
            for m in raw_messages
            if str(m.get("role", "")).lower() == "system" and m.get("content")
        ]
        conversation_msgs: List[Dict[str, Any]] = [
            {"role": str(m.get("role", "user")).lower(), "content": m.get("content", "")}
            for m in raw_messages
            if str(m.get("role", "")).lower() in ("user", "assistant", "tool")
        ]
        if not conversation_msgs:
            conversation_msgs = [{"role": "user", "content": user_text}]

        plan_mode = bool((metadata or {}).get("plan_mode", False))
        raw_explicit_dom = (metadata or {}).get("explicit_domain")
        explicit_domain = str(raw_explicit_dom).strip().lower() if isinstance(raw_explicit_dom, str) else None
        requested_tier = str((metadata or {}).get("requested_tier") or "").strip().lower()
        domain_profile, resolved_role = agent._resolve_domain_intent(
            user_text, explicit_domain=explicit_domain, plan_mode=plan_mode
        )
        if requested_tier == "tier_lite" and domain_profile in ("trading", "general"):
            resolved_role = "chat_fast"
        elif requested_tier == "tier_deep" and domain_profile in ("trading", "general"):
            resolved_role = "chat_deep"
        elif requested_tier == "tier_medium" and domain_profile in ("trading", "general"):
            resolved_role = "chat_medium"
        client = agent.get_domain_client(resolved_role, plan_mode=plan_mode)
        model_str = str(metadata.get("model") or getattr(client, "model", "") or "")
        prov_str = str(getattr(client, "provider_name", "") or "")

        sync_mcp = getattr(agent, "_ensure_mcp_tools_synced", None)
        if callable(sync_mcp):
            sync_res = sync_mcp()
            if inspect.isawaitable(sync_res):
                await sync_res

        dec_client = getattr(agent, "_client_intent", None)
        dec_fallbacks = list(getattr(agent, "_client_intent_fallbacks", None) or ())
        dec_clients = [c for c in (dec_client, *dec_fallbacks) if c is not None]
        intent_signals: Optional[dict[str, Any]] = None
        if dec_clients:
            from monika.application.agent.chat._interactive_prompt_blocks import invoke_and_cache_intent_signals

            try:
                intent_signals = await invoke_and_cache_intent_signals(agent, user_text, domain_hint=domain_profile)
            except Exception as exc:
                logger.debug("AgentRuntimeService Stage-1 intent prefetch skipped: %s", exc)

        requested_tools = metadata.get("tools")
        if isinstance(requested_tools, list) and requested_tools:
            routed_tools = [dict(t) for t in requested_tools if isinstance(t, dict)]
        else:
            router = getattr(agent, "_tool_router", None) or ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
            async_route = getattr(router, "route_tools_for_query_async", None)
            if callable(async_route):
                maybe_routed = async_route(
                    user_text,
                    domain=domain_profile,
                    model_name=model_str,
                    provider_name=prov_str,
                    is_admin=is_admin,
                    intent_signals=intent_signals,
                    decision_clients=dec_clients or None,
                )
                raw_routed = await maybe_routed if inspect.isawaitable(maybe_routed) else maybe_routed
                routed_tools = list(raw_routed) if isinstance(raw_routed, (list, tuple)) else []
            else:
                routed_tools = list(
                    router.route_tools_for_query(
                        user_text,
                        domain=domain_profile,
                        model_name=model_str,
                        provider_name=prov_str,
                        is_admin=is_admin,
                        intent_signals=intent_signals,
                    )
                )

        from monika.application.agent.chat._interactive_prompt_blocks import resolve_matched_skill_hints_block

        skill_hint_block = await resolve_matched_skill_hints_block(
            user_text,
            domain_profile=domain_profile,
            decision_client=dec_client,
            settings=settings,
        )
        volatile_extra = [skill_hint_block] if skill_hint_block else []
        compiled = compile_four_block_prompt(
            task_role=resolved_role,
            domain_profile=domain_profile,
            task_prompt=user_text,
            extra_static_sections=tuple(system_notes),
            extra_volatile=volatile_extra or None,
            settings=settings,
            model_name=model_str,
            provider_name=prov_str,
            include_skills_index=True,
            include_workspace_instructions=True,
        )
        from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

        routed_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(routed_tools, client, settings)
        messages_payload = compiled.apply_to_messages(conversation_msgs[:-1], task_text=user_text)

        async with order_store.open_transaction() as raw_session:
            db_session: Any = raw_session
            tool_exec = ToolExecutor(
                db_session,
                settings=settings,
                model_name=model_str or None,
                user_id=str((metadata or {}).get("user_id") or getattr(agent, "user_id", "") or "") or None,
                session_id=str(session_id) if session_id else None,
            )
            tool_exec.is_admin = is_admin
            if hasattr(agent, "_instrument_executor"):
                agent._instrument_executor(tool_exec)

            loop = UnifiedAgentLoop(
                llm_client=client,
                tool_executor=tool_exec,
                settings=settings,
                domain_profile=domain_profile,
                task_role=resolved_role,
                db_session=db_session,
                guard_context={
                    "allow_broker_write": False,
                    "gateway_api": True,
                    "interactive_chat": True,
                    "hitl_interceptor_active": bool(getattr(tool_exec, "_monika_hitl_instrumented", False)),
                    "allow_unprompted_screenshot": bool(
                        ((settings.get("cua") or {}) if isinstance(settings, dict) else {}).get(
                            "allow_unprompted_screenshot", False
                        )
                    ),
                    "is_plan_mode": plan_mode,
                    "plan_mode": plan_mode,
                    "domain_profile": domain_profile,
                    "task_role": resolved_role,
                    "is_admin": is_admin,
                    "session_id": session_id,
                },
            )
            loop_res = await loop.run_loop(
                session=db_session,
                system_prompt=compiled.system_prompt,
                messages=messages_payload,
                tools=routed_tools,
                stage_name=f"gateway_{domain_profile}",
                temperature=metadata.get("temperature"),
                max_tokens=metadata.get("max_tokens"),
                tool_choice=metadata.get("tool_choice"),
                on_text_delta=on_text_delta,
            )

        res_dict = loop_res if isinstance(loop_res, dict) else {}
        reply = str(
            res_dict.get("final_text") if isinstance(loop_res, dict) else getattr(loop_res, "final_text", "") or ""
        )
        pending_items: list[Any] = []
        raw_proposed = (
            res_dict.get("proposed_action")
            if isinstance(loop_res, dict)
            else getattr(loop_res, "proposed_action", None)
        )
        if raw_proposed:
            pending_items.append(raw_proposed)
        consume_fn = getattr(agent, "consume_turn_pending_actions", None)
        if callable(consume_fn):
            consumed = consume_fn()
            if isinstance(consumed, (list, tuple)):
                pending_items.extend(consumed)
        elif getattr(agent, "_last_intercepted_pending", None):
            pending_items.append(agent._last_intercepted_pending)

        seen_pending_ids: set[str] = set()
        for item in pending_items:
            if isinstance(item, dict) and hasattr(agent, "_create_pending_action"):
                created_pending = agent._create_pending_action(item)
                if created_pending is not None:
                    item = created_pending
            pending_id = getattr(item, "action_id", None)
            if pending_id and pending_id in seen_pending_ids:
                continue
            if pending_id:
                seen_pending_ids.add(str(pending_id))
            pending_map = getattr(agent, "_pending_actions", None)
            if pending_id and isinstance(pending_map, dict):
                pending_map[pending_id] = item
            if pending_id and callable(getattr(agent, "mark_pending_presented", None)):
                await agent.mark_pending_presented(str(pending_id))
            action_desc = (
                getattr(item, "description", None) or f"{getattr(item, 'direction', '')} {getattr(item, 'symbol', '')}"
            )
            reply += f"\n\n[Action Proposed]: {action_desc}"

        in_tok = int(
            (res_dict.get("input_tokens") if isinstance(loop_res, dict) else getattr(loop_res, "input_tokens", 0)) or 0
        )
        out_tok = int(
            (res_dict.get("output_tokens") if isinstance(loop_res, dict) else getattr(loop_res, "output_tokens", 0))
            or 0
        )
        cached_tok = int(
            (res_dict.get("cached_tokens") if isinstance(loop_res, dict) else getattr(loop_res, "cached_tokens", 0))
            or 0
        )
        usage = {
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "cached_tokens": cached_tok,
            "total_tokens": in_tok + out_tok,
        }
        return reply, usage


__all__ = ["AgentRuntimeFacade"]
