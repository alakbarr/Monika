# ==============================================================================
# File: application/agent/chat/tiers.py
# ==============================================================================

"""
Execution tier runners (lite, medium, deep, research) and model provider adapters.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncGenerator, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.tools.tools_definitions import (
    OPERATOR_INTERACTIVE_TOOLS,
    PROPOSE_ACTION,
    SAVE_MARKET_INTELLIGENCE,
)
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import UserMarketIntel

from monika.application.agent.chat.base import _ChatAgentMixinBase, logger

TIER_LITE_TOOL_NAMES: tuple[str, ...] = (
    "get_account_info",
    "get_market_quote",
    "get_market_session",
    "get_open_positions",
    "get_paper_trading_performance",
    "get_system_health",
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


class ExecutionTiersMixin(_ChatAgentMixinBase):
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
        model_name = self._safe_client_str(client, "model_name", "model") if client is not None else None
        provider_name = self._safe_client_str(client, "provider_name", "provider") if client is not None else None
        router = getattr(self, "_tool_router", None)
        if router is not None:
            return list(
                router.route_tools_for_query(
                    message,
                    domain=domain_profile,
                    model_name=model_name,
                    provider_name=provider_name,
                )
            )
        raw_fb = list(fallback_tools or TIER_LITE_TOOLS)
        if model_name or provider_name:
            from monika.infrastructure.llm.prompt_tiers import filter_tool_schemas_for_capacity

            filtered = filter_tool_schemas_for_capacity(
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
        session: Optional[AsyncSession] = None,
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
            raise RuntimeError(
                "Configured LLM client does not implement UnifiedAgentLoop interfaces "
                "(run_tool_agent/generate_with_tools/generate_content/generate)."
            )

        normalized_domain = (domain_profile or "trading").strip().lower()
        plan_mode = task_role == "plan_architect"
        guard_context: Dict[str, Any] = {
            "allow_broker_write": False,
            "domain_profile": normalized_domain,
            "task_role": task_role,
            "is_plan_mode": plan_mode,
            "plan_mode": plan_mode,
            "interactive_chat": True,
            "user_id": str(getattr(self, "user_id", "")),
            "is_admin": bool(getattr(self, "is_admin", False)),
        }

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
        messages: List[Dict[str, Any]] = [
            *(history or []),
            {"role": "user", "content": message_payload},
        ]
        result = await loop.run_loop(
            session=session,
            system_prompt=system_prompt,
            messages=messages,
            tools=list(tools),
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
        session: Optional[AsyncSession] = None,
    ) -> dict:
        """
        SOTA 2026 Coordinator-Worker Dynamic Deep Research:
        1. Decomposes query dynamically into domain-specific specialist subagents via DynamicSubagentPool.
        2. Spawns specialist workers concurrently with isolated context sandboxes & execution timeouts.
        3. Synthesizes all specialist intelligence reports into an authoritative Executive Brief.
        """
        from monika.application.analysis.subagent_spawner import DynamicSubagentPool

        is_trading_research = (domain_profile or "trading").strip().lower() == "trading"
        if is_trading_research:
            system_prompt = self._inject_macro_playbooks(system_prompt, user_query=message)

        all_mapped = {t.get("name"): t for t in OPERATOR_INTERACTIVE_TOOLS if t.get("name")}
        if is_trading_research:
            all_tools = sorted(all_mapped.values(), key=lambda t: str(t.get("name", "")))
        else:
            from monika.application.agent.chat_tool_router import ChatToolRouter

            router = getattr(self, "_tool_router", None) or ChatToolRouter(list(all_mapped.values()))
            domain_routed = router.route_tools_for_query(message, domain=domain_profile)
            routed_names = {str(t.get("name", "")) for t in domain_routed if isinstance(t, dict)}
            readonly_extras = [
                all_mapped[n]
                for n in (
                    "read_file",
                    "search_files",
                    "lsp_query",
                    "web_search",
                    "read_url",
                    "retrieve_spilled_context",
                    "skills_list",
                    "skill_view",
                    "present_deliverables",
                )
                if n in all_mapped and n not in routed_names
            ]
            all_tools = sorted(list(domain_routed) + readonly_extras, key=lambda t: str(t.get("name", "")))

        async def _notify_progress(text: str):
            if status_callback:
                try:
                    cb = status_callback(text)
                    if asyncio.iscoroutine(cb):
                        await cb
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")

        pool = DynamicSubagentPool(
            settings=self.settings,
            max_concurrency=4,
            default_timeout=360.0,
        )

        prompt_for_subagents = (
            f"{system_prompt[0]}\n\n{system_prompt[1]}"
            if isinstance(system_prompt, tuple) and system_prompt[1]
            else (system_prompt[0] if isinstance(system_prompt, tuple) else system_prompt)
        )

        specs = pool.decompose_research_query(
            query=message,
            base_system_prompt=prompt_for_subagents,
            available_tools=all_tools,
            tool_executor=tool_executor,
            domain_profile=domain_profile,
        )

        roles_list = ", ".join(s.role for s in specs)
        logger.info(f"[DeepResearch] DynamicSubagentPool spawned {len(specs)} specialists: {roles_list}")
        await _notify_progress(f" Menjalankan riset paralel ({len(specs)} spesialis: {roles_list})...")

        # Asymmetric Tiering: Fast subagent execution workers + Flagship Chief Synthesizer
        worker_client = self._client_research or self._client_medium or self._client_lite

        results = await pool.run_parallel(
            specs=specs,
            client=worker_client,
            progress_callback=_notify_progress,
        )

        # Build dynamic synthesis prompt from all subagent outputs
        logger.info("[DeepResearch] All specialists completed. Synthesizing Executive Intelligence Brief...")
        await _notify_progress(" Mensintesis Ringkasan Eksekutif Terkonsolidasi...")

        sections = []
        total_in = 0
        total_out = 0
        total_tools = 0

        for idx, res in enumerate(results, 1):
            total_in += res.input_tokens
            total_out += res.output_tokens
            total_tools += res.tool_calls_made
            content = res.content if res.success else f"[{res.role} mengalami kendala: {res.error}]"
            sections.append(f"=== {idx}. {res.role.upper()} REPORT ===\n{content}")

        synthesis_input = (
            f"User Query: {message}\n\n"
            + "\n\n".join(sections)
            + "\n\nProduce the final consolidated executive intelligence brief."
        )

        synth_prefix = f"{prompt_for_subagents}\n\n" if str(prompt_for_subagents or "").strip() else ""
        if is_trading_research:
            synthesizer_sys = (
                f"{synth_prefix}"
                "[SYNTHESIZER ROLE]: You are the Chief Market Strategist & Synthesizer Agent. "
                f"{len(results)} specialist research subagents have investigated the user's query in parallel across "
                "multiple market domains. "
                "Synthesize their findings into an authoritative, cohesive Executive Intelligence Brief matching the user's language (Indonesian or English).\n\n"
                "CRITICAL DIRECTIVE ON DIRECT ANSWER:\n"
                "In your opening paragraph, deliver a direct, concise, and definitive answer to the user's specific question "
                "(especially exact figures, probabilities, pre vs post news deltas, or direct yes/no conclusions). "
                "Never omit or bury the direct answer beneath generic institutional commentary.\n\n"
                "Structure your report clearly answering the specific questions asked (mirroring the depth of institutional macro notes):\n"
                "1. Current Data Snapshot & Market Expectation Trajectory\n"
                "2. Certainty Analysis & Degree of Market Pricing (Priced-In Score vs Risk Asymmetry)\n"
                "3. Historical Precedents: Central Bank Surprises & Market Failure Mechanisms\n"
                "4. Contextual Comparison: Current Setup vs Historical Analogues\n"
                "5. Press Conference Predictions & Forward Guidance Signals (Hawkish vs Dovish, Dot Plot / SEP Projections)\n"
                "6. Multi-Asset Macro Transmission Summary (DXY, Yields, Gold, Major FX, Crypto/Risk Assets)\n\n"
                "IMPORTANT TRADING PLAN DIRECTIVE: If the user did NOT explicitly ask for a technical trading plan (SL/TP/entry levels), "
                "do NOT invent or force a technical trading plan with entry/SL/TP levels in this chat response. Focus 100% on the rigorous analytical "
                "and probabilistic reasoning requested. The system will automatically persist your synthesized intelligence in the background to "
                "user_market_intel so that downstream Stage 1 (Macro) and Stage 2 (Per-Asset Trading Plan) cycles in LangGraph can utilize it."
            )
        else:
            synthesizer_sys = (
                f"{synth_prefix}"
                "[SYNTHESIZER ROLE]: You are the Principal Engineering & Research Synthesizer Agent. "
                f"{len(results)} specialist subagents have investigated the user's query in parallel across "
                "codebase exploration, primary-source documentation research, and adversarial verification. "
                "Synthesize their findings into an authoritative, evidence-grounded brief matching the user's language (Indonesian or English).\n\n"
                "CRITICAL DIRECTIVE ON DIRECT ANSWER:\n"
                "In your opening paragraph, deliver a direct, concise, and definitive answer to the user's specific question, "
                "anchored strictly in verified evidence from the subagent reports. "
                "Never pad with generic filler or fabricate unverified file paths, symbols, URLs, or command outputs.\n\n"
                "Structure your report clearly around these sections:\n"
                "1. Direct Answer\n"
                "2. Verified Evidence Synthesis\n"
                "3. Architectural & Technical Findings\n"
                "4. Edge Cases & Verification Gaps\n\n"
                "STRICT GROUNDING RULES: Cite only verified file paths, symbol names, primary references, and observed outputs "
                "present in the specialist reports. Explicitly call out conflicting evidence, missing context, or unverified "
                "assumptions under Edge Cases & Verification Gaps."
            )

        synth_client = self._client_research or self._client_deep
        if is_trading_research:
            synth_tools = [PROPOSE_ACTION, SAVE_MARKET_INTELLIGENCE]
        else:
            synth_tools = [
                all_mapped[n]
                for n in ("web_search", "read_url", "read_file", "search_files", "lsp_query", "present_deliverables")
                if n in all_mapped
            ]
        synth_response = await self._execute_tier_via_harness(
            client=synth_client,
            system_prompt=synthesizer_sys,
            history=history,
            message_payload=synthesis_input,
            tools=synth_tools,
            tool_executor=tool_executor,
            stage_name="deep_research_synthesizer",
            task_role=task_role or "deep_research_synthesizer",
            domain_profile=domain_profile,
            max_turns=12,
            session=session,
        )

        total_in += synth_response.get("input_tokens", 0)
        total_out += synth_response.get("output_tokens", 0)
        total_tools += synth_response.get("tool_calls_made", 0)

        # Background persistence: automatically persist synthesized research into user_market_intel
        # so Stage 1 (Macro) and Stage 2 (Per-Asset Trading Plan) in LangGraph absorb it seamlessly
        # without polluting the chat turn with unprompted action confirmation buttons.
        if is_trading_research and self._is_macro_event_query(message):
            try:
                from datetime import datetime, timedelta, timezone

                from monika.infrastructure.database.models import UserMarketIntel

                clean_title = message.strip().replace("\n", " ")[:120]
                reply_raw = synth_response.get("reply", "")
                summary_text = reply_raw[:600] if len(reply_raw) > 600 else reply_raw
                async with get_session() as intel_session:
                    intel_record = UserMarketIntel(
                        telegram_user_id=str(self.user_id),
                        intel_type="deep_research",
                        title=f"Macro Event Analysis: {clean_title}",
                        summary=summary_text,
                        full_content=reply_raw,
                        affected_symbols="ALL",
                        directive="scenario_watch",
                        target_cycle="next_cycle_only",
                        expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
                    )
                    intel_session.add(intel_record)
                    await intel_session.commit()
                    logger.info(
                        f"[DeepResearch] Background auto-saved research to user_market_intel #{intel_record.id}"
                    )
            except Exception as persist_err:
                logger.debug(f"[DeepResearch] Background persistence error: {persist_err}")

        reply_final = synth_response.get("reply", "Riset selesai namun sintesis tidak menghasilkan output.")
        if is_trading_research and self._is_macro_event_query(message):
            reply_final += (
                "\n\n[INFO] _Hasil riset telah disimpan otomatis ke memori sistem (user_market_intel) "
                "sebagai bahan pertimbangan siklus Analisis Makro (Stage 1) dan Pembuatan Trading Plan (Stage 2) berikutnya._"
            )

        return {
            "reply": reply_final,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "tool_calls_made": total_tools,
            "proposed_action": synth_response.get("proposed_action"),
        }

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
        session: Optional[AsyncSession] = None,
    ) -> dict:
        """Lite tier path using dynamic routed tools (<=16) and UnifiedAgentLoop."""
        from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

        client = self._client_lite
        resolved_role = task_role or "chat_telegram"
        selected_tools = self._select_tools_for_turn(
            str(message),
            domain_profile=domain_profile,
            fallback_tools=TIER_LITE_TOOLS,
            client=client,
        )
        if domain_profile == "trading":
            from monika.infrastructure.llm.prompt_tiers import PromptCapacityTier, resolve_prompt_capacity_tier

            lite_model = self._safe_client_str(client, "model_name", "model") or ""
            lite_prov = self._safe_client_str(client, "provider_name", "provider") or ""
            lite_tier = resolve_prompt_capacity_tier(
                model_name=lite_model,
                provider_name=lite_prov,
                settings=getattr(self, "settings", None),
            )
            lean_sys = self._build_lean_system_prompt(task_role=resolved_role, domain_profile="trading", client=client)
            if lite_tier == PromptCapacityTier.COMPACT:
                sys_prompt: Any = lean_sys
            else:
                sys_prompt = CacheBreakpointManager.pad_system_prompt_to_threshold(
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
        session: Optional[AsyncSession] = None,
    ) -> dict:
        """Medium tier path using dynamic routed tools (<=16) and UnifiedAgentLoop."""
        resolved_role = task_role or "chat_telegram_medium"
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
        session: Optional[AsyncSession] = None,
    ) -> dict:
        """Deep tier path using dynamic routed tools (<=16), domain isolation, and UnifiedAgentLoop."""
        resolved_role = task_role or "chat_telegram_complex"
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
        from monika.core.config.role_profiles import get_role_capability_profile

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
                            "is_admin": bool(getattr(self, "is_admin", False)),
                        },
                    )
                    setattr(loop, "_prefer_native_stream", not bool(selected_tools))
                    messages: List[Dict[str, Any]] = [
                        *(history or []),
                        {"role": "user", "content": prepared_user},
                    ]
                    res = await loop.run_loop(
                        session=None,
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
    ) -> AsyncGenerator[str, None]:
        """Run tier_lite through UnifiedAgentLoop; yields streaming tokens."""
        resolved_role = task_role or "chat_telegram"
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
    ) -> AsyncGenerator[str, None]:
        """Run tier_medium through UnifiedAgentLoop; yields streaming tokens."""
        resolved_role = task_role or "chat_telegram_medium"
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
    ) -> AsyncGenerator[str, None]:
        """Run tier_deep through UnifiedAgentLoop; yields streaming tokens."""
        resolved_role = task_role or "chat_telegram_complex"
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
        ):
            yield chunk

    async def _run_with_gemini(self, system_prompt, history, message, tool_executor=None, stream: bool = False):
        """Run tier_lite; yields tokens if stream=True."""
        if stream:
            return self._run_tier_lite_stream(system_prompt, history, message, tool_executor=tool_executor)
        return await self._run_tier_lite(system_prompt, history, message, tool_executor=tool_executor)

    async def _run_with_claude(self, system_prompt, history, message, tool_executor=None, stream: bool = False):
        """Run tier_deep; yields tokens if stream=True."""
        if stream:
            return self._run_tier_deep_stream(system_prompt, history, message, tool_executor=tool_executor)
        return await self._run_tier_deep(system_prompt, history, message, tool_executor=tool_executor)
