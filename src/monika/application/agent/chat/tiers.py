# ==============================================================================
# File: application/agent/chat/tiers.py
# ==============================================================================

"""
Execution tier runners (lite, medium, deep, research) and model provider adapters.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from datetime import datetime, timedelta, timezone
import inspect
from typing import Any, AsyncContextManager, AsyncGenerator, Dict, List, Optional

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.tools.tools_definitions import (
    OPERATOR_INTERACTIVE_TOOLS,
    PROPOSE_ACTION,
    SAVE_MARKET_INTELLIGENCE,
)
from monika.domain.ports.runtime_ports import PromptCapacityTier

from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_runtime, _get_chat_store, logger


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


TIER_LITE_TOOL_NAMES: tuple[str, ...] = (
    "get_account_info",
    "get_market_quote",
    "get_market_session",
    "get_open_positions",
    "get_paper_trading_performance",
    "get_system_health",
    "retrieve_spilled_context",
)

TIER_MEDIUM_TOOL_NAMES: tuple[str, ...] = (
    "calculate_position_size",
    "get_account_info",
    "get_active_triggers",
    "get_asset_analysis",
    "get_atr",
    "get_chart",
    "get_economic_calendar",
    "get_fundamental_brief",
    "get_market_quote",
    "get_market_regime",
    "get_market_session",
    "get_multi_timeframe_summary",
    "get_news_digest",
    "get_news_items",
    "get_open_positions",
    "get_paper_trading_performance",
    "get_price_history",
    "get_rejection_history",
    "get_risk_state",
    "get_smc_zones",
    "get_technical_indicators",
    "retrieve_spilled_context",
)

TIER_DEEP_TOOL_NAMES: tuple[str, ...] = (
    "calculate_confluence",
    "calculate_position_size",
    "detect_candlestick_patterns",
    "get_account_info",
    "get_active_triggers",
    "get_asset_analysis",
    "get_atr",
    "get_central_bank_expectations",
    "get_chart",
    "get_cot_report",
    "get_daily_range_context",
    "get_debate_statistics",
    "get_dxy",
    "get_economic_calendar",
    "get_fibonacci_levels",
    "get_fundamental_brief",
    "get_market_chronicle",
    "get_market_quote",
    "get_market_regime",
    "get_market_session",
    "get_multi_timeframe_summary",
    "get_news_digest",
    "get_news_items",
    "get_open_positions",
    "get_order_blocks",
    "get_paper_trading_performance",
    "get_pnl_summary",
    "get_price_history",
    "get_price_momentum",
    "get_rejection_history",
    "get_risk_state",
    "get_smc_zones",
    "get_spread_snapshot",
    "get_structure_breaks",
    "get_swing_points",
    "get_system_health",
    "get_technical_indicators",
    "get_timesfm_forecast",
    "get_trade_history",
    "get_vix",
    "propose_action",
    "read_url",
    "retrieve_spilled_context",
    "search_historical_memories",
    "web_search",
)

_INTERACTIVE_MAP = {t.get("name"): t for t in OPERATOR_INTERACTIVE_TOOLS if t.get("name")}


def _build_tier_tools(names: tuple[str, ...]) -> list[dict[str, Any]]:
    matched = [_INTERACTIVE_MAP[n] for n in names if n in _INTERACTIVE_MAP]
    return sorted(matched, key=lambda t: str(t.get("name", "")))


TIER_LITE_TOOLS: list[dict[str, Any]] = _build_tier_tools(TIER_LITE_TOOL_NAMES)
TIER_MEDIUM_TOOLS: list[dict[str, Any]] = _build_tier_tools(TIER_MEDIUM_TOOL_NAMES)
TIER_DEEP_TOOLS: list[dict[str, Any]] = _build_tier_tools(TIER_DEEP_TOOL_NAMES)


class ExecutionTiersComponent(_ChatAgentBase):
    """Mixin providing multi-tier model execution strategies unified on UnifiedAgentLoop."""

    @staticmethod
    def _safe_client_str(client: Any, *attrs: str) -> str:
        """Read string attributes safely without serializing unconfigured MagicMock children."""
        if client is None:
            return ""
        for attr in attrs:
            val = getattr(client, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    def _select_tools_for_turn(
        self,
        message: str,
        *,
        domain_profile: str = "trading",
        fallback_tools: Optional[List[Dict[str, Any]]] = None,
        client: Any = None,
    ) -> List[Dict[str, Any]]:
        """Route turn tools via ChatToolRouter (`<= 16` default, adaptive `<= 8` for compact models)."""
        from monika.application.agent.chat_intent_fusion import strip_internal_routing_wrappers

        clean_message = strip_internal_routing_wrappers(str(message or ""))
        cached_decision = getattr(self, "_last_intent_decision", None)
        intent_signals = (
            cached_decision[1]
            if (
                isinstance(cached_decision, tuple)
                and len(cached_decision) == 2
                and cached_decision[0] == clean_message
                and isinstance(cached_decision[1], dict)
            )
            else None
        )
        model_name = self._safe_client_str(client, "model_name", "model") if client is not None else None
        provider_name = self._safe_client_str(client, "provider_name", "provider") if client is not None else None
        prior_tools: Optional[list[str]] = None
        last_ctx_map = getattr(self, "_last_turn_context", None)
        if isinstance(last_ctx_map, dict):
            ctx_key = str(getattr(self, "_active_turn_session_key", None) or getattr(self, "user_id", "") or "")
            last_ctx = last_ctx_map.get(ctx_key)
            if isinstance(last_ctx, dict) and last_ctx.get("prior_tools"):
                prior_tools = list(last_ctx["prior_tools"])
        router = getattr(self, "_tool_router", None)
        if router is not None:
            return list(
                router.route_tools_for_query(
                    clean_message,
                    domain=domain_profile,
                    model_name=model_name,
                    provider_name=provider_name,
                    is_admin=getattr(self, "is_admin", None),
                    intent_signals=intent_signals,
                    prior_tools=prior_tools,
                )
            )
        raw_fb = list(fallback_tools or TIER_LITE_TOOLS)
        if model_name or provider_name:
            filtered = _get_chat_runtime().filter_tool_schemas_for_capacity(
                raw_fb,
                model_name=model_name or "",
                provider_name=provider_name or "",
                settings=getattr(self, "settings", None),
                domain_profile=domain_profile,
            )
            return list(filtered)[:16]
        return raw_fb[:16]

    async def _execute_tier_via_harness(
        self,
        *,
        client: Any,
        system_prompt: Any,
        history: List[Dict[str, Any]],
        message_payload: Any,
        tools: List[Dict[str, Any]],
        tool_executor: Any,
        stage_name: str,
        task_role: str,
        domain_profile: str = "trading",
        max_turns: int = 8,
        session: Optional[Any] = None,
        extra_guard_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Run a conversational tier turn on UnifiedAgentLoop (or temporary legacy mock bridge)."""
        has_unified = any(
            UnifiedAgentLoop._get_real_client_method(client, m) is not None
            for m in (
                "run_tool_agent",
                "generate_with_tools",
                "generate_with_tools_messages",
                "generate_content",
                "generate",
            )
        )
        if not has_unified:
            stream_fn = UnifiedAgentLoop._get_real_client_method(
                client, "generate_content_stream"
            ) or UnifiedAgentLoop._get_real_client_method(client, "stream_generate")
            if not tools and callable(stream_fn):
                sys_str = (
                    system_prompt[0]
                    if isinstance(system_prompt, tuple)
                    else str(getattr(system_prompt, "system_prompt", system_prompt) or "")
                )
                stream_msgs = [*(history or []), {"role": "user", "content": message_payload}]
                chunks: List[str] = []
                delta_cb = getattr(self, "_active_stream_delta_cb", None)
                stream_iter = stream_fn(system_prompt=sys_str, messages=stream_msgs)
                if isinstance(stream_iter, AsyncIterable):
                    async for item in stream_iter:
                        piece = item if isinstance(item, str) else str(getattr(item, "text", "") or "")
                        if piece:
                            chunks.append(piece)
                            if callable(delta_cb):
                                cb_res = delta_cb(piece)
                                if inspect.isawaitable(cb_res):
                                    await cb_res
                return {
                    "reply": "".join(chunks),
                    "tool_calls_made": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "model_name": "",
                    "tool_evidence": [],
                }
            raise RuntimeError(
                "Configured LLM client does not implement UnifiedAgentLoop interfaces "
                "(run_tool_agent/generate_with_tools/generate_content/generate)."
            )

        normalized_domain = (domain_profile or "trading").strip().lower()
        plan_mode = task_role == "plan_architect"
        cua_cfg = (getattr(self, "settings", None) or {}).get("cua") or {}
        guard_context: Dict[str, Any] = {
            "allow_broker_write": False,
            "domain_profile": normalized_domain,
            "task_role": task_role,
            "is_plan_mode": plan_mode,
            "plan_mode": plan_mode,
            "interactive_chat": True,
            "hitl_interceptor_active": bool(getattr(tool_executor, "_monika_hitl_instrumented", False)),
            "allow_unprompted_screenshot": bool(
                cua_cfg.get("allow_unprompted_screenshot", False) if isinstance(cua_cfg, dict) else False
            ),
            "user_id": str(getattr(self, "user_id", "")),
            "is_admin": bool(getattr(self, "is_admin", False)),
        }
        if isinstance(extra_guard_context, dict) and extra_guard_context:
            guard_context.update(extra_guard_context)

        gc = getattr(self, "guardrail_controller", None)
        if gc is not None and hasattr(gc, "reset_interactive_turn"):
            gc.reset_interactive_turn()

        loop = UnifiedAgentLoop(
            llm_client=client,
            tool_executor=tool_executor,
            settings=getattr(self, "settings", None) or {},
            execution_service=getattr(self, "execution_service", None),
            guardrail_controller=getattr(self, "guardrail_controller", None),
            max_tool_turns=max_turns,
            domain_profile=normalized_domain,
            task_role=task_role,
            guard_context=guard_context,
        )
        eff_system_prompt = system_prompt
        sess_scope = str(
            getattr(tool_executor, "session_id", None) or getattr(self, "_active_session_id", None) or ""
        ).strip()
        client_model = self._safe_client_str(client, "model_name", "model", "primary")
        if sess_scope and client_model:
            from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager

            if CacheBreakpointManager._is_free_tier_catalog_model(
                settings=getattr(self, "settings", None),
                model_name=client_model,
            ):
                scope_tag = f"[Session:{sess_scope}]"
                if isinstance(eff_system_prompt, str) and not eff_system_prompt.startswith("[Session:"):
                    eff_system_prompt = f"{scope_tag}\n{eff_system_prompt}"

        messages: List[Dict[str, Any]] = [
            *(history or []),
            {"role": "user", "content": message_payload},
        ]
        from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

        run_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
            list(tools),
            client,
            getattr(self, "settings", None),
        )
        result = await loop.run_loop(
            session=session,
            system_prompt=eff_system_prompt,
            messages=messages,
            tools=run_tools,
            stage_name=stage_name,
            on_text_delta=getattr(self, "_active_stream_delta_cb", None),
        )
        model_label = self._safe_client_str(client, "model_name", "model") or task_role
        reply_text = result.final_text or (f"[PERINGATAN] {result.error}" if result.error else "")
        return {
            "reply": reply_text,
            "tool_calls_made": result.tool_calls_made,
            "turns": result.turns,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "thinking_tokens": result.thinking_tokens,
            "cached_tokens": result.cached_tokens,
            "total_cost_usd": result.total_cost_usd,
            "proposed_action": result.proposed_action,
            "tool_evidence": list(getattr(result, "tool_evidence", []) or []),
            "grounding_verified": bool(result.success),
            "success": result.success,
            "error": result.error,
            "model_used": model_label,
        }

    async def _run_tier_deep_research(
        self,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        status_callback: Any = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> dict:
        from monika.application.agent.chat._tier_deep_research import run_tier_deep_research

        return await run_tier_deep_research(
            self,
            system_prompt,
            history,
            message,
            tool_executor=tool_executor,
            status_callback=status_callback,
            domain_profile=domain_profile,
            task_role=task_role,
            session=session,
            get_session_fn=get_session,
        )

    async def _run_tier_lite(
        self,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        image_bytes: Optional[bytes] = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> dict:
        """Lite tier path using dynamic routed tools (<=16) and UnifiedAgentLoop."""
        client = self._client_lite
        resolved_role = task_role or "chat_fast"
        selected_tools = self._select_tools_for_turn(
            str(message),
            domain_profile=domain_profile,
            fallback_tools=TIER_LITE_TOOLS,
            client=client,
        )
        if domain_profile == "trading":
            runtime = _get_chat_runtime()
            lite_model = self._safe_client_str(client, "model_name", "model") or ""
            lite_prov = self._safe_client_str(client, "provider_name", "provider") or ""
            lite_tier = runtime.resolve_prompt_capacity_tier(
                model_name=lite_model,
                provider_name=lite_prov,
                settings=getattr(self, "settings", None),
            )
            lean_sys = self._build_lean_system_prompt(task_role=resolved_role, domain_profile="trading", client=client)
            if lite_tier == PromptCapacityTier.COMPACT:
                sys_prompt: Any = lean_sys
            else:
                sys_prompt = runtime.pad_system_prompt_to_threshold(
                    lean_sys,
                    model_name=lite_model or None,
                    provider_name=lite_prov or None,
                    task_role=resolved_role,
                    settings=getattr(self, "settings", None),
                )
            if isinstance(system_prompt, tuple) or (
                hasattr(system_prompt, "apply_to_messages") and hasattr(system_prompt, "system_prompt")
            ):
                _, user_msg = self._prepare_cache_invariant_prompt(system_prompt, str(message))
            elif isinstance(system_prompt, str) and "<volatile_overlay>" in system_prompt:
                user_msg = f"{system_prompt}\n\n{message}"
            else:
                user_msg = str(message)
            payload = self._format_user_message_payload(user_msg, image_bytes)
        else:
            sys_prompt, user_msg = self._prepare_cache_invariant_prompt(system_prompt, message)
            payload = self._format_user_message_payload(user_msg, image_bytes)

        from monika.application.agent.harness._grounding_provenance import strip_internal_prompt_wrappers

        clean_original_q = strip_internal_prompt_wrappers(str(message or ""))
        return await self._execute_tier_via_harness(
            client=client,
            system_prompt=sys_prompt,
            history=history,
            message_payload=payload,
            tools=selected_tools,
            tool_executor=tool_executor,
            stage_name="tier_lite",
            task_role=resolved_role,
            domain_profile=domain_profile,
            max_turns=10,
            session=session,
            extra_guard_context={"original_user_query": clean_original_q} if clean_original_q else None,
        )

    async def _run_tier_medium(
        self,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        image_bytes: Optional[bytes] = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> dict:
        """Medium tier path using dynamic routed tools (<=16) and UnifiedAgentLoop."""
        resolved_role = task_role or "chat_medium"
        client = (
            self.get_domain_client(resolved_role)
            if domain_profile in ("coding", "devops", "cua", "research") and hasattr(self, "get_domain_client")
            else self._client_medium
        )
        selected_tools = self._select_tools_for_turn(
            str(message),
            domain_profile=domain_profile,
            fallback_tools=TIER_MEDIUM_TOOLS,
            client=client,
        )
        sys_prompt, user_msg = self._prepare_cache_invariant_prompt(system_prompt, message)
        payload = self._format_user_message_payload(user_msg, image_bytes)
        from monika.application.agent.harness._grounding_provenance import strip_internal_prompt_wrappers

        clean_original_q = strip_internal_prompt_wrappers(str(message or ""))
        return await self._execute_tier_via_harness(
            client=client,
            system_prompt=sys_prompt,
            history=history,
            message_payload=payload,
            tools=selected_tools,
            tool_executor=tool_executor,
            stage_name="tier_medium",
            task_role=resolved_role,
            domain_profile=domain_profile,
            max_turns=16,
            session=session,
            extra_guard_context={"original_user_query": clean_original_q} if clean_original_q else None,
        )

    async def _run_tier_deep(
        self,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        image_bytes: Optional[bytes] = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> dict:
        """Deep tier path using dynamic routed tools (<=16), domain isolation, and UnifiedAgentLoop."""
        resolved_role = task_role or "chat_deep"
        if domain_profile == "trading":
            system_prompt = self._inject_macro_playbooks(system_prompt, user_query=message)
        client = (
            self.get_domain_client(resolved_role)
            if domain_profile in ("coding", "devops", "cua", "research") and hasattr(self, "get_domain_client")
            else (self._client_research if domain_profile == "research" else self._client_deep)
        )
        selected_tools = self._select_tools_for_turn(
            str(message),
            domain_profile=domain_profile,
            fallback_tools=TIER_DEEP_TOOLS,
            client=client,
        )
        sys_prompt, user_msg = self._prepare_cache_invariant_prompt(system_prompt, message)
        payload = self._format_user_message_payload(user_msg, image_bytes)
        from monika.application.agent.harness._grounding_provenance import strip_internal_prompt_wrappers
        from monika.core.config.role_profiles import get_role_capability_profile

        clean_original_q = strip_internal_prompt_wrappers(str(message or ""))
        max_turns = max(20, get_role_capability_profile(resolved_role).max_turns)
        return await self._execute_tier_via_harness(
            client=client,
            system_prompt=sys_prompt,
            history=history,
            message_payload=payload,
            tools=selected_tools,
            tool_executor=tool_executor,
            stage_name="tier_deep",
            task_role=resolved_role,
            domain_profile=domain_profile,
            max_turns=max_turns,
            session=session,
            extra_guard_context={"original_user_query": clean_original_q} if clean_original_q else None,
        )

    async def _run_client_stream(
        self,
        client: Any,
        fallback_runner: Any,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        fallback_tools: Optional[List[Dict[str, Any]]] = None,
        max_tool_turns: int = 6,
        session: Optional[Any] = None,
    ) -> AsyncGenerator[str, None]:
        """Shared streaming adapter routing through UnifiedAgentLoop with progressive delta emission."""
        has_native_stream = client is not None and any(
            UnifiedAgentLoop._get_real_client_method(client, m) is not None
            for m in ("generate_content_stream", "generate_stream")
        )
        selected_tools: List[Dict[str, Any]] = (
            self._select_tools_for_turn(
                str(message),
                domain_profile=domain_profile,
                fallback_tools=fallback_tools if fallback_tools is not None else TIER_LITE_TOOLS,
                client=client,
            )
            if tool_executor is not None
            else []
        )
        eff_max_turns = max(1, int(max_tool_turns or 6))
        if has_native_stream:
            delta_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
            streamed_any_delta = False

            async def _push_delta(chunk: str) -> None:
                nonlocal streamed_any_delta
                if chunk:
                    streamed_any_delta = True
                    await delta_queue.put(chunk)

            async def _run_loop_turn() -> None:
                try:
                    normalized_domain = (domain_profile or "trading").strip().lower()
                    if (
                        selected_tools
                        or isinstance(system_prompt, tuple)
                        or (hasattr(system_prompt, "apply_to_messages") and hasattr(system_prompt, "system_prompt"))
                    ):
                        prepared_sys, prepared_user = self._prepare_cache_invariant_prompt(system_prompt, str(message))
                    else:
                        prepared_sys, prepared_user = system_prompt, str(message)
                    cua_cfg = (getattr(self, "settings", None) or {}).get("cua") or {}
                    gc = getattr(self, "guardrail_controller", None)
                    if gc is not None and hasattr(gc, "reset_interactive_turn"):
                        gc.reset_interactive_turn()
                    from monika.application.agent.harness._grounding_provenance import strip_internal_prompt_wrappers

                    clean_original_q = strip_internal_prompt_wrappers(str(message or ""))
                    loop = UnifiedAgentLoop(
                        llm_client=client,
                        tool_executor=tool_executor,
                        settings=getattr(self, "settings", None) or {},
                        execution_service=getattr(self, "execution_service", None),
                        guardrail_controller=getattr(self, "guardrail_controller", None),
                        max_tool_turns=eff_max_turns,
                        domain_profile=normalized_domain,
                        task_role=task_role,
                        guard_context={
                            "allow_broker_write": False,
                            "domain_profile": normalized_domain,
                            "task_role": task_role or "",
                            "interactive_chat": True,
                            "original_user_query": clean_original_q,
                            "hitl_interceptor_active": bool(getattr(tool_executor, "_monika_hitl_instrumented", False)),
                            "allow_unprompted_screenshot": bool(
                                cua_cfg.get("allow_unprompted_screenshot", False)
                                if isinstance(cua_cfg, dict)
                                else False
                            ),
                            "is_admin": bool(getattr(self, "is_admin", False)),
                        },
                    )
                    setattr(loop, "_prefer_native_stream", not bool(selected_tools))
                    messages: List[Dict[str, Any]] = [
                        *(history or []),
                        {"role": "user", "content": prepared_user},
                    ]
                    effective_session = session if session is not None else getattr(tool_executor, "session", None)
                    res = await loop.run_loop(
                        session=effective_session,
                        system_prompt=prepared_sys,
                        messages=messages,
                        tools=selected_tools,
                        max_turns=eff_max_turns,
                        stage_name="tier_stream",
                        on_text_delta=_push_delta,
                    )
                    if res.success and res.final_text and not streamed_any_delta:
                        await delta_queue.put(res.final_text)
                    elif not res.success and res.error:
                        await delta_queue.put(f"[PERINGATAN] {res.error}")
                finally:
                    await delta_queue.put(None)

            runner_task = asyncio.create_task(_run_loop_turn())
            try:
                while True:
                    chunk = await delta_queue.get()
                    if chunk is None:
                        break
                    yield chunk
                await runner_task
            finally:
                if not runner_task.done():
                    runner_task.cancel()
                    await asyncio.gather(runner_task, return_exceptions=True)
            return

        resp = await fallback_runner(
            system_prompt,
            history,
            message,
            tool_executor=tool_executor,
            domain_profile=domain_profile,
            task_role=task_role,
            session=session,
        )
        reply = resp.get("reply", "") if isinstance(resp, dict) else str(resp or "")
        if reply:
            yield reply

    async def _run_tier_lite_stream(
        self,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> AsyncGenerator[str, None]:
        """Run tier_lite through UnifiedAgentLoop; yields streaming tokens."""
        resolved_role = task_role or "chat_fast"
        async for chunk in self._run_client_stream(
            self._client_lite,
            self._run_tier_lite,
            system_prompt,
            history,
            message,
            tool_executor=tool_executor,
            domain_profile=domain_profile,
            task_role=resolved_role,
            fallback_tools=TIER_LITE_TOOLS,
            max_tool_turns=10,
            session=session,
        ):
            yield chunk

    async def _run_tier_medium_stream(
        self,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> AsyncGenerator[str, None]:
        """Run tier_medium through UnifiedAgentLoop; yields streaming tokens."""
        resolved_role = task_role or "chat_medium"
        client = (
            self.get_domain_client(resolved_role)
            if domain_profile in ("coding", "devops", "cua", "research") and hasattr(self, "get_domain_client")
            else self._client_medium
        )
        async for chunk in self._run_client_stream(
            client,
            self._run_tier_medium,
            system_prompt,
            history,
            message,
            tool_executor=tool_executor,
            domain_profile=domain_profile,
            task_role=resolved_role,
            fallback_tools=TIER_MEDIUM_TOOLS,
            max_tool_turns=16,
            session=session,
        ):
            yield chunk

    async def _run_tier_deep_stream(
        self,
        system_prompt: Any,
        history: Any,
        message: Any,
        tool_executor: Any = None,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> AsyncGenerator[str, None]:
        """Run tier_deep through UnifiedAgentLoop; yields streaming tokens."""
        resolved_role = task_role or "chat_deep"
        if domain_profile == "trading":
            system_prompt = self._inject_macro_playbooks(system_prompt, user_query=str(message))
        client = (
            self.get_domain_client(resolved_role)
            if domain_profile in ("coding", "devops", "cua", "research") and hasattr(self, "get_domain_client")
            else (self._client_research if domain_profile == "research" else self._client_deep)
        )
        from monika.core.config.role_profiles import get_role_capability_profile

        max_turns = max(20, get_role_capability_profile(resolved_role).max_turns)
        async for chunk in self._run_client_stream(
            client,
            self._run_tier_deep,
            system_prompt,
            history,
            message,
            tool_executor=tool_executor,
            domain_profile=domain_profile,
            task_role=resolved_role,
            fallback_tools=TIER_DEEP_TOOLS,
            max_tool_turns=max_turns,
            session=session,
        ):
            yield chunk

    async def _run_with_gemini(
        self, system_prompt, history, message, tool_executor=None, stream: bool = False, session: Optional[Any] = None
    ):
        """Run tier_lite; yields tokens if stream=True."""
        if stream:
            return self._run_tier_lite_stream(
                system_prompt, history, message, tool_executor=tool_executor, session=session
            )
        return await self._run_tier_lite(system_prompt, history, message, tool_executor=tool_executor, session=session)

    async def _run_with_claude(
        self, system_prompt, history, message, tool_executor=None, stream: bool = False, session: Optional[Any] = None
    ):
        """Run tier_deep; yields tokens if stream=True."""
        if stream:
            return self._run_tier_deep_stream(
                system_prompt, history, message, tool_executor=tool_executor, session=session
            )
        return await self._run_tier_deep(system_prompt, history, message, tool_executor=tool_executor, session=session)


ExecutionTiersMixin = ExecutionTiersComponent
