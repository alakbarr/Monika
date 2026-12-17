"""Trading deep-research subagent decomposition helper."""

import logging
from typing import Any, Dict, List, Optional, Set

from monika.application.analysis.subagent.spawner_models import SubagentSpec
from monika.domain.ports.runtime_ports import get_cache_breakpoint_manager

logger = logging.getLogger("TradingAgent.SubagentSpawner")


def build_trading_research_specs(
    pool: Any,
    *,
    query: str,
    base_system_prompt: str,
    tools_by_name: Dict[str, Dict[str, Any]],
    tool_executor: Optional[Any],
    is_agentic: bool,
    research_profile: str = "macro",
) -> List[SubagentSpec]:
    """Decompose a trading/knowledge/quant research query into profile-tailored SubagentSpecs."""
    self = pool
    CacheBreakpointManager = get_cache_breakpoint_manager()
    norm_profile = (research_profile or "macro").strip().lower()

    if norm_profile in {"knowledge_skill", "quant_build"}:
        # Non-macro profiles stay agile and unburdened by heavy macro trading anchor boilerplate unless provided.
        prefix = f"{base_system_prompt}\n\n" if base_system_prompt and base_system_prompt.strip() else ""

        def _pick_tools(names: Set[str]) -> List[Dict[str, Any]]:
            return [tools_by_name[n] for n in names if n in tools_by_name]

        if norm_profile == "knowledge_skill":
            lit_tools = _pick_tools(
                {"search_academic", "web_search", "read_url", "skills_list", "skill_view", "search_historical_memories"}
            )
            arch_tools = _pick_tools(
                {"search_academic", "web_search", "read_url", "skills_list", "skill_view", "evaluate_custom_indicator"}
            )
            return [
                SubagentSpec(
                    worker_id="worker_literature",
                    role="Literature & Web Knowledge Researcher",
                    task_role="deep_research",
                    domain_profile="research",
                    allow_broker_write=False,
                    system_prompt=(
                        f"{prefix}[SPECIALIST ROLE]: You are the Primary Literature & Evergreen Web Researcher. "
                        "Use `web_search(topic='general', time_range='any')`, `search_academic`, and paginated `read_url` (PDFs) "
                        "to extract rigorous formal definitions, mathematical rules, edge conditions, and failure modes."
                    ),
                    query=(
                        f"Research authoritative primary sources, scholarly papers, and evergreen documentation for: {query}\n"
                        "Deliver verified rules, equations, prerequisites, and exact citations."
                    ),
                    tools=lit_tools,
                    timeout_seconds=self.default_timeout,
                    max_turns=18,
                    tool_executor=tool_executor,
                ),
                SubagentSpec(
                    worker_id="worker_skill_architect",
                    role="Playbook & Skill Synthesis Auditor",
                    task_role="deep_research",
                    domain_profile="trading",
                    allow_broker_write=False,
                    system_prompt=(
                        f"{prefix}[SPECIALIST ROLE]: You are the Trading Playbook & Skill Synthesis Auditor. "
                        "Inspect existing skills via `skills_list`/`skill_view`, avoid duplicating existing playbooks, "
                        "and structure deterministic entry, invalidation, risk, and regime rules ready for skill creation & binding."
                    ),
                    query=(
                        f"Audit existing institutional skills and structure an actionable, fail-closed playbook blueprint for: {query}"
                    ),
                    tools=arch_tools,
                    timeout_seconds=self.default_timeout,
                    max_turns=16,
                    tool_executor=tool_executor,
                ),
            ]

        quant_lit_tools = _pick_tools(
            {"search_academic", "web_search", "read_url", "skills_list", "skill_view", "get_price_history"}
        )
        quant_eng_tools = _pick_tools(
            {
                "run_strategy_backtest",
                "run_walk_forward_analysis",
                "evaluate_custom_indicator",
                "get_technical_indicators",
                "get_price_history",
                "execute_analysis_code",
            }
        )
        return [
            SubagentSpec(
                worker_id="worker_quant_theory",
                role="Quantitative Literature & Hypothesis Specialist",
                task_role="deep_research",
                domain_profile="trading",
                allow_broker_write=False,
                system_prompt=(
                    f"{prefix}[SPECIALIST ROLE]: You are the Quantitative Literature & Hypothesis Specialist. "
                    "Design leak-free, point-in-time mathematical signals, turnover/slippage assumptions, and falsifiable hypotheses."
                ),
                query=f"Formulate formal quantitative hypotheses, formulas, and statistical validation criteria for: {query}",
                tools=quant_lit_tools,
                timeout_seconds=self.default_timeout,
                max_turns=16,
                tool_executor=tool_executor,
            ),
            SubagentSpec(
                worker_id="worker_quant_backtest",
                role="Empirical Backtest & Risk Verification Engineer",
                task_role="deep_research",
                domain_profile="trading",
                allow_broker_write=False,
                system_prompt=(
                    f"{prefix}[SPECIALIST ROLE]: You are the Empirical Backtest & Risk Verification Engineer. "
                    "Validate signals out-of-sample (walk-forward, transaction costs, max drawdown, Sharpe/Sortino) with zero look-ahead bias."
                ),
                query=f"Evaluate backtest/walk-forward evidence, edge stability, and failure regimes for: {query}",
                tools=quant_eng_tools,
                timeout_seconds=self.default_timeout,
                max_turns=18,
                tool_executor=tool_executor,
            ),
        ]

    # Ensure deep_research base_system_prompt includes CANONICAL_TIER0_ANCHOR to guarantee >4096 tokens
    anchor = CacheBreakpointManager.CANONICAL_TIER0_ANCHOR
    prefix_check = anchor.strip()[:80]
    if not base_system_prompt.strip().startswith(prefix_check):
        base_system_prompt = f"{anchor}\n\n=== SPECIALIST RESEARCH DIRECTIVE ===\n\n{base_system_prompt}"

    q_lower = query.lower()

    # 1. Macro & Rates toolset
    macro_names = {
        "get_market_session",
        "get_fundamental_brief",
        "get_economic_calendar",
        "get_news_items",
        "get_news_digest",
        "get_vix",
        "get_dxy",
        "get_cot_report",
        "get_bond_yield_spreads",
        "get_spread_snapshot",
        "web_search",
        "get_fedwatch_probabilities",
        "get_central_bank_expectations",
        "get_treasury_yields",
        "get_interest_rates",
        "get_eia_oil_inventory",
    }
    # 2. Technical & SMC toolset
    tech_names = {
        "get_chart",
        "get_price_history",
        "get_technical_indicators",
        "get_multi_timeframe_summary",
        "get_atr",
        "get_swing_points",
        "get_structure_breaks",
        "get_smc_zones",
        "get_fibonacci_levels",
        "get_price_momentum",
        "get_daily_range_context",
        "get_optimal_intraday_levels",
        "get_market_regime",
        "get_timesfm_forecast",
    }
    # 3. Sentiment & Positioning toolset
    sent_names = {
        "get_retail_sentiment",
        "get_forex_sentiment",
        "get_fxssi_sentiment",
        "get_funding_rate",
        "get_fear_greed",
        "get_structured_sentiment",
        "get_cot_report",
        "save_market_intelligence",
        "list_active_intelligence",
    }
    # 4. Cross-Asset & Correlation toolset
    cross_asset_names = {
        "get_dxy",
        "get_vix",
        "get_bond_yield_spreads",
        "get_spread_snapshot",
        "get_multi_timeframe_summary",
        "get_chart",
        "get_technical_indicators",
        "web_search",
        "get_treasury_yields",
    }
    # 5. Order Flow & Liquidity Sweep toolset
    order_flow_names = {
        "get_smc_zones",
        "get_structure_breaks",
        "get_swing_points",
        "get_technical_indicators",
        "get_chart",
        "get_price_momentum",
    }
    # 6. Geopolitical & News Drift toolset
    news_drift_names = {
        "get_news_items",
        "get_news_digest",
        "get_economic_calendar",
        "get_vix",
        "web_search",
        "save_market_intelligence",
    }

    def _filter_tools(names: Set[str]) -> List[Dict[str, Any]]:
        return [tools_by_name[n] for n in names if n in tools_by_name]

    specs: List[SubagentSpec] = []

    def _format_worker_contract(
        role: str,
        target_query: str,
        phase1_tools: List[str],
        phase2_desc: str,
        phase4_fields: str,
    ) -> str:
        if not is_agentic:
            return target_query
        tools_str = "\n".join(f"  {idx + 1}. `{t}`" for idx, t in enumerate(phase1_tools))
        return (
            f"================================================================================\n"
            f"AUTONOMOUS INVESTIGATION CONTRACT: {role.upper()}\n"
            f"TARGET QUERY: {target_query}\n"
            f"================================================================================\n"
            f"MANDATORY SEQUENTIAL EXECUTION PROTOCOL (AGENTIC WORKER):\n"
            f"Phase 1 (Domain Data Extraction):\n"
            f"  You MUST execute the following domain tools sequentially:\n"
            f"{tools_str}\n"
            f"Phase 2 (Empirical Synthesis & Reasoning):\n"
            f"  {phase2_desc}\n"
            f"Phase 3 (Escalation Gate):\n"
            f"  If contradictory, stale (>7 days), or missing data is encountered, call `web_search`.\n"
            f"Phase 4 (Distillation Brief):\n"
            f"  Deliver a dense, structured briefing containing:\n"
            f"{phase4_fields}\n"
            f"================================================================================\n"
            f"Initiate Phase 1 now by executing your tools."
        )

    # --- Load Authoritative Domain Skills for Subagents via UnifiedSkillsRuntime ---
    cb_framework_text = ""
    yc_skill_text = ""
    smc_skill_text = ""
    ob_skill_text = ""
    cot_skill_text = ""
    ca_skill_text = ""
    news_skill_text = ""
    try:
        from monika.application.skills.unified_runtime import get_skills_runtime

        skills_runtime = get_skills_runtime()
        loaded_sections = {
            key: (f"\n\n[{header}]\n{content}\n" if (content := skills_runtime.load_skill_content(skill_slug)) else "")
            for key, skill_slug, header in (
                ("cb", "central-banks-framework", "AUTHORITATIVE CENTRAL BANK KNOWLEDGE"),
                ("yc", "macro-yield-curve-regimes", "AUTHORITATIVE YIELD CURVE REGIMES"),
                ("smc", "smc-ict-playbook", "AUTHORITATIVE SMC PLAYBOOK"),
                ("ob", "orderbook-liquidity-microstructure", "AUTHORITATIVE ORDERBOOK & LIQUIDITY KNOWLEDGE"),
                ("cot", "cot-positioning-playbook", "AUTHORITATIVE COT POSITIONING PLAYBOOK"),
                ("ca", "cross-asset-regime-model", "AUTHORITATIVE CROSS-ASSET REGIME MODEL"),
                (
                    "news",
                    "macro-intermarket-decoupling-and-adversarial-reconciliation",
                    "AUTHORITATIVE INTERMARKET RECONCILIATION",
                ),
            )
        }
        cb_framework_text = loaded_sections["cb"]
        yc_skill_text = loaded_sections["yc"]
        smc_skill_text = loaded_sections["smc"]
        ob_skill_text = loaded_sections["ob"]
        cot_skill_text = loaded_sections["cot"]
        ca_skill_text = loaded_sections["ca"]
        news_skill_text = loaded_sections["news"]
    except Exception as exc:
        logger.debug("Subagent research macro skill section preload skipped: %s", exc)

    # --- Base Specialist 1: Macro & Rates ---
    specs.append(
        SubagentSpec(
            worker_id="worker_macro",
            role="Macro & Central Bank Specialist",
            task_role="deep_research",
            domain_profile="trading",
            system_prompt=(
                f"{base_system_prompt}{cb_framework_text}{yc_skill_text}\n\n"
                "[SPECIALIST ROLE]: You are the Macro & Rates Specialist. "
                "Conduct an exhaustive deep dive on macroeconomic fundamentals, yield curves, "
                "central bank interest rate trajectory, inflation, and growth dynamics. "
                "Provide concrete data, yields, and policy expectations across all 5 central banks.\n\n"
                "MANDATORY MACRO SEARCH CHECKLIST:\n"
                "1. [ ] Rate Probabilities: Call `get_fedwatch_probabilities` for CME FedWatch detail, and `get_central_bank_expectations` (for FED, ECB, BOE, BOJ, RBA). (If empty/unavailable, call `web_search`).\n"
                "2. [ ] Yield Curve & Spreads: Call `get_treasury_yields` (2Y, 10Y, inversion status) and `get_bond_yield_spreads` (both 2Y short-end policy spreads and 10Y benchmark spreads for US-DE, US-UK, US-JP, US-AU).\n"
                "3. [ ] Central Bank Baseline Rates: Call `get_interest_rates` for official benchmark rates and mandate profiles (FED dual, ECB single, BOE tiered, BOJ deflation exit, RBA triple).\n"
                "4. [ ] Energy / Inventory: Call `get_eia_oil_inventory` if investigating crude oil or energy inflation.\n"
                "5. [ ] Calendar & Volatility: Call `get_economic_calendar`, `get_news_digest`, and `get_vix` / `get_dxy`."
            ),
            query=_format_worker_contract(
                role="Macro & Central Bank Specialist",
                target_query=f"Conduct a comprehensive macroeconomic, interest rate trajectory, yield spread, DXY/VIX volatility, and economic catalyst investigation for: {query}",
                phase1_tools=[
                    "get_bond_yield_spreads",
                    "get_treasury_yields",
                    "get_central_bank_expectations",
                    "get_interest_rates",
                    "get_fedwatch_probabilities",
                    "get_vix",
                    "get_dxy",
                ],
                phase2_desc="Cross-reference sovereign yield spreads (US-DE, US-UK, US-JP) against forward central bank rate expectations and real yield slopes.",
                phase4_fields=(
                    "  - Dominant Macro Regime (Rate Divergence, Easing, Tightening, Stagflation)\n"
                    "  - Key Sovereign Yield Spreads (numerical bps)\n"
                    "  - CME FedWatch Probability Distribution (%)\n"
                    "  - Directional Bias & Numeric Invalidation Levels"
                ),
            ),
            tools=_filter_tools(macro_names),
            timeout_seconds=self.default_timeout,
            tool_executor=tool_executor,
        )
    )

    # --- Base Specialist 2: Technical SMC & Quant Forecast ---
    specs.append(
        SubagentSpec(
            worker_id="worker_tech",
            role="Technical & SMC Liquidity Specialist",
            task_role="specialist_technical",
            domain_profile="trading",
            system_prompt=(
                f"{base_system_prompt}{smc_skill_text}{ob_skill_text}\n\n"
                "[SPECIALIST ROLE]: You are the Technical & SMC Liquidity Specialist. "
                "Analyze market structure (BOS/CHoCH), Order Blocks, Fair Value Gaps (FVG), "
                "liquidity sweeps, Fibonacci retracements, and TimesFM quantile forecasts. "
                "Highlight exact invalidation and key reaction levels."
            ),
            query=_format_worker_contract(
                role="Technical & SMC Liquidity Specialist",
                target_query=f"Conduct a high-precision market structure, SMC zone, liquidity sweep, and TimesFM quantile forecast analysis for: {query}",
                phase1_tools=[
                    "get_technical_indicators",
                    "get_smc_zones",
                    "get_structure_breaks",
                    "get_swing_points",
                    "get_daily_range_context",
                    "get_atr",
                ],
                phase2_desc="Assess dealing range discount vs premium pricing (<0.50 discount for longs, >0.50 premium for shorts), multi-timeframe alignment, and liquidity sweep confirmation.",
                phase4_fields=(
                    "  - Structural Market Regime (BOS, CHoCH, Range Equilibrium)\n"
                    "  - Key SMC Order Blocks & Unmitigated FVGs\n"
                    "  - Dealing Range Location (Premium/Discount ratio)\n"
                    "  - Exact Numerical Invalidation Price & Confluence Score"
                ),
            ),
            tools=_filter_tools(tech_names),
            timeout_seconds=self.default_timeout,
            tool_executor=tool_executor,
        )
    )

    # --- Base Specialist 3: Institutional & Retail Sentiment ---
    specs.append(
        SubagentSpec(
            worker_id="worker_sent",
            role="Institutional & Retail Sentiment Specialist",
            task_role="specialist_sentiment",
            domain_profile="trading",
            system_prompt=(
                f"{base_system_prompt}{cot_skill_text}\n\n"
                "[SPECIALIST ROLE]: You are the Institutional & Sentiment Specialist. "
                "Analyze CFTC COT institutional positioning, retail positioning bias (long/short skew), "
                "funding rates, and market sentiment extremes (Fear & Greed). "
                "Identify asymmetric crowded trade risks."
            ),
            query=_format_worker_contract(
                role="Institutional & Retail Sentiment Specialist",
                target_query=f"Investigate institutional COT positioning, retail sentiment skew, funding rates, and market positioning extremes for: {query}",
                phase1_tools=[
                    "get_cot_report",
                    "get_retail_sentiment",
                    "get_funding_rate",
                    "get_fear_greed",
                ],
                phase2_desc="Analyze institutional positioning (commercial vs non-commercial net skew) against retail crowd sentiment for contrarian divergence.",
                phase4_fields=(
                    "  - Institutional Positioning Bias (CFTC COT net contracts)\n"
                    "  - Retail Skew (Long/Short ratio %)\n"
                    "  - Crowded Trade Warning (Yes/No & Risk level)\n"
                    "  - Sentiment Confluence Score (1-10)"
                ),
            ),
            tools=_filter_tools(sent_names),
            timeout_seconds=self.default_timeout,
            tool_executor=tool_executor,
        )
    )

    # --- Dynamic Specialist 4 (Context-Triggered) ---
    has_cross_asset = any(
        k in q_lower
        for k in [
            "korelasi",
            "correlation",
            "cross-asset",
            "intermarket",
            "dxy",
            "yield",
            "emas vs",
            "gold vs",
            "btc vs",
            "oil vs",
            "hubungan",
        ]
    )
    has_order_flow = any(
        k in q_lower
        for k in [
            "order flow",
            "orderflow",
            "dom",
            "depth",
            "cvd",
            "absorpsi",
            "absorption",
            "sweep",
            "liquidity sweep",
            "stop hunt",
        ]
    )
    has_news_drift = any(
        k in q_lower
        for k in [
            "breaking",
            "geopolitik",
            "perang",
            "konflik",
            "tarif",
            "drift",
            "whisper",
            "konsensus",
            "bocor",
            "kejutan",
            "pre-event",
            "nfp",
            "fomc",
            "cpi",
        ]
    )

    if has_order_flow:
        specs.append(
            SubagentSpec(
                worker_id="worker_orderflow",
                role="Order Flow & Liquidity Sweep Specialist",
                task_role="specialist_technical",
                domain_profile="trading",
                system_prompt=(
                    f"{base_system_prompt}{ob_skill_text}{smc_skill_text}\n\n"
                    "[SPECIALIST ROLE]: You are the Order Flow & Liquidity Sweep Specialist. "
                    "Investigate institutional liquidity pools, buy-side/sell-side liquidity sweeps, "
                    "tick volume delta absorptions, and hidden stop hunts around critical highs/lows."
                ),
                query=_format_worker_contract(
                    role="Order Flow & Liquidity Sweep Specialist",
                    target_query=f"Investigate institutional order flow dynamics, liquidity absorption, and critical sweep levels for: {query}",
                    phase1_tools=[
                        "get_smc_zones",
                        "get_structure_breaks",
                        "get_swing_points",
                        "get_price_momentum",
                    ],
                    phase2_desc="Detect volume delta absorption, false breakouts, and institutional liquidity sweeps around swing highs/lows.",
                    phase4_fields=(
                        "  - Order Flow Bias (Accumulation / Distribution / Absorption)\n"
                        "  - Key Liquidity Sweep Levels\n"
                        "  - Immediate Reaction Zone & Target Pool"
                    ),
                ),
                tools=_filter_tools(order_flow_names),
                timeout_seconds=self.default_timeout,
                tool_executor=tool_executor,
            )
        )
    elif has_cross_asset:
        specs.append(
            SubagentSpec(
                worker_id="worker_cross_asset",
                role="Cross-Asset Macro Correlation Specialist",
                task_role="specialist_macro",
                domain_profile="trading",
                system_prompt=(
                    f"{base_system_prompt}{ca_skill_text}\n\n"
                    "[SPECIALIST ROLE]: You are the Cross-Asset & Macro Correlation Specialist. "
                    "Investigate intermarket spillover effects, US Treasury yield spreads vs DXY, "
                    "commodity terms of trade, and cross-asset beta."
                ),
                query=_format_worker_contract(
                    role="Cross-Asset Macro Correlation Specialist",
                    target_query=f"Investigate cross-asset macro correlations, sovereign yield spreads, and intermarket transmission channels for: {query}",
                    phase1_tools=[
                        "get_dxy",
                        "get_vix",
                        "get_bond_yield_spreads",
                        "get_treasury_yields",
                    ],
                    phase2_desc="Evaluate intermarket transmission (DXY vs Yields vs Commodities) and cross-asset beta.",
                    phase4_fields=(
                        "  - Cross-Asset Regime (Risk-On / Risk-Off / Decoupled)\n"
                        "  - Intermarket Transmission Finding\n"
                        "  - Correlation Warning & Spillover Risk"
                    ),
                ),
                tools=_filter_tools(cross_asset_names),
                timeout_seconds=self.default_timeout,
                tool_executor=tool_executor,
            )
        )
    elif has_news_drift:
        specs.append(
            SubagentSpec(
                worker_id="worker_news_drift",
                role="Geopolitical & News Drift Specialist",
                task_role="specialist_sentiment",
                domain_profile="trading",
                system_prompt=(
                    f"{base_system_prompt}{news_skill_text}\n\n"
                    "[SPECIALIST ROLE]: You are the Geopolitical & News Drift Specialist. "
                    "Investigate breaking headline risks, geopolitical escalation/de-escalation, "
                    "consensus whisper deviations, and post-news price narrative drift."
                ),
                query=_format_worker_contract(
                    role="Geopolitical & News Drift Specialist",
                    target_query=f"Investigate breaking news dynamics, geopolitical escalation risks, consensus whisper deviations, and post-release narrative drift for: {query}",
                    phase1_tools=[
                        "get_news_digest",
                        "get_economic_calendar",
                        "get_vix",
                        "web_search",
                    ],
                    phase2_desc="Assess headline risk vs priced-in consensus and whisper deviations for major data releases.",
                    phase4_fields=(
                        "  - Event Risk Level (Low / Moderate / Extreme)\n"
                        "  - Key Catalyst & Consensus Deviation\n"
                        "  - Post-Event Narrative Drift Expectation"
                    ),
                ),
                tools=_filter_tools(news_drift_names),
                timeout_seconds=self.default_timeout,
                tool_executor=tool_executor,
            )
        )

    return specs
