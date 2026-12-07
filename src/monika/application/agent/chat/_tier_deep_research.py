"""
Coordinator-Worker Dynamic Deep Research tier runner for ChatAgent.
Extracted from tiers.py to keep each module below 680 physical lines.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from monika.application.agent.chat.base import _get_chat_store, logger
from monika.application.analysis.tools.tools_definitions import (
    OPERATOR_INTERACTIVE_TOOLS,
    PROPOSE_ACTION,
    SAVE_MARKET_INTELLIGENCE,
)


def resolve_research_profile(message: Any, domain_profile: str = "trading") -> str:
    """
    Resolve dynamic deep research profile from user query and domain.

    Returns one of:
      - ``"macro"``: live macro/catalyst/instrument directional & event probability research
      - ``"knowledge_skill"``: evergreen knowledge synthesis & persistent skill creation/binding
      - ``"quant_build"``: strategy prototyping, backtesting, walk-forward & quant validation
      - ``"general"``: non-trading software/architecture/ops deep research
    """
    norm_domain = (domain_profile or "trading").strip().lower()
    if norm_domain != "trading":
        return "general"

    q_lower = str(message or "").lower()
    quant_hits = sum(
        1
        for tok in (
            "backtest",
            "walk-forward",
            "walk forward",
            "monte carlo",
            "mql5",
            "expert advisor",
            "buat strategi",
            "build strategy",
            "quant strategy",
            "algoritma trading",
            "custom indicator",
            "indikator python",
        )
        if tok in q_lower
    )
    knowledge_hits = sum(
        1
        for tok in (
            "buatkan skill",
            "buat skill",
            "jadikan skill",
            "bind skill",
            "create_skill",
            "bind_skill",
            "wyckoff",
            "elliott wave",
            "kelly criterion",
            "arxiv",
            "openalex",
            "jurnal",
            "paper",
            "literatur",
            "metodologi",
            "pelajari teori",
            "teori ",
        )
        if tok in q_lower
    )
    if quant_hits > 0:
        return "quant_build"
    if knowledge_hits > 0:
        return "knowledge_skill"
    return "macro"


async def run_tier_deep_research(
    agent: Any,
    system_prompt: Any,
    history: Any,
    message: Any,
    tool_executor: Any = None,
    status_callback: Any = None,
    *,
    domain_profile: str = "trading",
    task_role: Optional[str] = None,
    session: Optional[Any] = None,
    get_session_fn: Optional[Callable[[], Any]] = None,
) -> dict:
    """
    SOTA 2026 Coordinator-Worker Dynamic Deep Research:
    1. Classifies research intent into dynamic profile (macro / knowledge_skill / quant_build / general).
    2. Spawns profile-tailored specialist workers concurrently via DynamicSubagentPool.
    3. Synthesizes all specialist findings into a grounded brief (and skills/blueprints when requested).
    """
    from monika.application.analysis.subagent_spawner import DynamicSubagentPool

    research_profile = resolve_research_profile(message, domain_profile=domain_profile)
    is_trading_research = research_profile != "general"
    is_macro_profile = research_profile == "macro"
    if is_macro_profile:
        system_prompt = agent._inject_macro_playbooks(system_prompt, user_query=message)

    all_mapped = {t.get("name"): t for t in OPERATOR_INTERACTIVE_TOOLS if t.get("name")}
    _READONLY_EXCLUDED_SUBAGENT_TOOLS = frozenset(
        {
            "propose_action",
            "update_config_parameter",
            "switch_agent_model",
            "register_ai_model",
            "remove_ai_model",
            "manage_ai_provider",
            "restart_mt5_service",
            "close_positions_batch",
            "set_trailing_stop",
            "cancel_stale_pending_orders",
        }
    )
    if is_trading_research:
        all_tools = sorted(
            (t for n, t in all_mapped.items() if n not in _READONLY_EXCLUDED_SUBAGENT_TOOLS),
            key=lambda t: str(t.get("name", "")),
        )
    else:
        from monika.application.agent.chat_tool_router import ChatToolRouter

        router = getattr(agent, "_tool_router", None) or ChatToolRouter(list(all_mapped.values()))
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
        all_tools = sorted(
            (
                t
                for t in list(domain_routed) + readonly_extras
                if t.get("name") not in _READONLY_EXCLUDED_SUBAGENT_TOOLS
            ),
            key=lambda t: str(t.get("name", "")),
        )

    async def _notify_progress(text: str) -> None:
        if status_callback:
            try:
                cb = status_callback(text)
                if asyncio.iscoroutine(cb):
                    await cb
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")

    pool = DynamicSubagentPool(
        settings=agent.settings,
        max_concurrency=4,
        default_timeout=360.0,
    )

    prompt_for_subagents = (
        f"{system_prompt[0]}\n\n{system_prompt[1]}"
        if isinstance(system_prompt, tuple) and system_prompt[1]
        else (system_prompt[0] if isinstance(system_prompt, tuple) else system_prompt)
    )

    decompose_kwargs: dict[str, Any] = {
        "query": message,
        "base_system_prompt": prompt_for_subagents,
        "available_tools": all_tools,
        "tool_executor": tool_executor,
        "domain_profile": domain_profile,
    }
    if research_profile in ("knowledge_skill", "quant_build"):
        decompose_kwargs["research_profile"] = research_profile
    specs = pool.decompose_research_query(**decompose_kwargs)

    roles_list = ", ".join(s.role for s in specs)
    logger.info(f"[DeepResearch] DynamicSubagentPool spawned {len(specs)} specialists: {roles_list}")
    await _notify_progress(f" Menjalankan riset paralel ({len(specs)} spesialis: {roles_list})...")

    worker_client = agent._client_research or agent._client_medium or agent._client_lite

    results = await pool.run_parallel(
        specs=specs,
        client=worker_client,
        progress_callback=_notify_progress,
    )

    logger.info("[DeepResearch] All specialists completed. Synthesizing Executive Intelligence Brief...")
    await _notify_progress(" Mensintesis Ringkasan Eksekutif Terkonsolidasi...")

    sections = []
    total_in = 0
    total_out = 0
    total_tools = 0

    from monika.application.agent.harness._grounding_provenance import (
        _PRICE_TOKEN_RE,
        _scan_text_for_symbols,
        _BASE_KNOWN_SYMBOLS,
    )

    pre_verified_evidence: list[dict[str, Any]] = []
    for idx, res in enumerate(results, 1):
        total_in += res.input_tokens
        total_out += res.output_tokens
        total_tools += res.tool_calls_made
        content = res.content if res.success else f"[{res.role} mengalami kendala: {res.error}]"
        sections.append(f"=== {idx}. {res.role.upper()} REPORT ===\n{content}")
        if res.success and res.tool_calls_made > 0 and isinstance(res.content, str) and res.content.strip():
            sub_scalars = sorted(
                {
                    round(float(m.group(1).replace(",", "")), 5)
                    for m in _PRICE_TOKEN_RE.finditer(res.content[:8000])
                    if float(m.group(1).replace(",", "")) > 0
                }
            )[:128]
            sub_syms = _scan_text_for_symbols(res.content[:8000], set(_BASE_KNOWN_SYMBOLS))
            pre_verified_evidence.append(
                {
                    "tool": f"subagent:{res.role}",
                    "symbols": sub_syms,
                    "prices": [],
                    "scalars": sub_scalars,
                }
            )

    synthesis_input = (
        f"User Query: {message}\n\n"
        + "\n\n".join(sections)
        + "\n\nProduce the final consolidated executive intelligence brief."
    )

    synth_prefix = f"{prompt_for_subagents}\n\n" if str(prompt_for_subagents or "").strip() else ""
    if research_profile == "macro":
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
    elif research_profile == "knowledge_skill":
        synthesizer_sys = (
            f"{synth_prefix}"
            "[SYNTHESIZER ROLE]: You are the Knowledge & Skill Synthesis Architect. "
            f"{len(results)} specialist researchers have investigated the user's methodology/literature request. "
            "Synthesize the findings matching the user's language into:\n"
            "1. Core Principles, Mathematical / Structural Definitions & Prerequisites\n"
            "2. Deterministic Decision Rules, Entry/Invalidation Filters & Failure Modes\n"
            "3. Authoritative Citations (arXiv, OpenAlex, Semantic Scholar, Evergreen Web/PDF)\n"
            "4. Skill Creation & Role Binding Execution (when requested, synthesize via `create_skill` and wire to target roles via `bind_skill_to_agents`)."
        )
    elif research_profile == "quant_build":
        synthesizer_sys = (
            f"{synth_prefix}"
            "[SYNTHESIZER ROLE]: You are the Principal Quantitative Strategist & Systems Architect. "
            f"{len(results)} quantitative specialists investigated the strategy/indicator/backtest request. "
            "Synthesize matching the user's language around:\n"
            "1. Mathematical Hypothesis & Edge Thesis\n"
            "2. Leak-Free Signal Specification & Position Sizing / Risk-of-Ruin Limits\n"
            "3. Empirical Backtest & Walk-Forward Out-of-Sample Summary (Sharpe, Sortino, Max DD, Turnover)\n"
            "4. Implementation Blueprint / Next Validation Steps (with `create_skill` / `bind_skill_to_agents` when playbook persistence is desired)."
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

    synth_client = agent._client_research or agent._client_deep
    if research_profile == "macro":
        synth_tools = [
            t
            for t in (
                PROPOSE_ACTION,
                SAVE_MARKET_INTELLIGENCE,
                all_mapped.get("retrieve_spilled_context"),
                all_mapped.get("get_trade_history"),
                all_mapped.get("get_open_positions"),
            )
            if t is not None
        ]
    elif research_profile == "knowledge_skill":
        synth_tools = [
            all_mapped[n]
            for n in (
                "web_search",
                "read_url",
                "search_academic",
                "skills_list",
                "skill_view",
                "create_skill",
                "bind_skill_to_agents",
                "retrieve_spilled_context",
                "search_historical_memories",
            )
            if n in all_mapped
        ]
    elif research_profile == "quant_build":
        synth_tools = [
            all_mapped[n]
            for n in (
                "search_academic",
                "web_search",
                "read_url",
                "run_strategy_backtest",
                "run_walk_forward_analysis",
                "evaluate_custom_indicator",
                "execute_analysis_code",
                "save_script",
                "skills_list",
                "skill_view",
                "create_skill",
                "bind_skill_to_agents",
                "retrieve_spilled_context",
            )
            if n in all_mapped
        ]
    else:
        synth_tools = [
            all_mapped[n]
            for n in ("web_search", "read_url", "read_file", "search_files", "lsp_query", "present_deliverables")
            if n in all_mapped
        ]
    synth_response = await agent._execute_tier_via_harness(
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
        extra_guard_context={
            "original_user_query": str(message or ""),
            "pre_verified_tool_calls": total_tools,
            "pre_verified_evidence": pre_verified_evidence,
        },
    )

    total_in += synth_response.get("input_tokens", 0)
    total_out += synth_response.get("output_tokens", 0)
    total_tools += synth_response.get("tool_calls_made", 0)

    if is_macro_profile and agent._is_macro_event_query(message):
        try:
            clean_title = message.strip().replace("\n", " ")[:120]
            reply_raw = synth_response.get("reply", "")
            summary_text = reply_raw[:600] if len(reply_raw) > 600 else reply_raw
            open_session = get_session_fn or (lambda: _get_chat_store().open_tx())
            async with open_session() as intel_session:
                intel_id = await _get_chat_store().save_deep_research_intel(
                    tx=intel_session,
                    user_id=str(agent.user_id),
                    title=f"Macro Event Analysis: {clean_title}",
                    summary=summary_text,
                    full_content=reply_raw,
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
                )
                logger.info(f"[DeepResearch] Background auto-saved research to user_market_intel #{intel_id}")
        except Exception as persist_err:
            logger.debug(f"[DeepResearch] Background persistence error: {persist_err}")

    reply_final = (synth_response.get("reply") or "").strip() or (
        "\n\n".join(sections).strip() if sections else "Riset selesai namun sintesis tidak menghasilkan output."
    )
    if is_macro_profile and agent._is_macro_event_query(message):
        reply_final += (
            "\n\n[INFO] _Hasil riset telah disimpan otomatis ke memori sistem (user_market_intel) "
            "sebagai bahan pertimbangan siklus Analisis Makro (Stage 1) dan Pembuatan Trading Plan (Stage 2) berikutnya._"
        )

    return {
        "reply": reply_final,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "tool_calls_made": total_tools,
        "grounding_verified": bool(synth_response.get("grounding_verified", bool(reply_final and total_tools > 0))),
        "proposed_action": synth_response.get("proposed_action"),
    }
