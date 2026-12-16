# ==============================================================================
# Package: monika.application.agent
# File: chat_tool_domain_router.py
# ==============================================================================

"""Domain vertical routing and multi-domain fallback selection for ChatToolDispatcher."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from monika.application.agent.chat_tool_policy import ChatToolPolicy

if TYPE_CHECKING:
    from monika.application.agent.chat_tool_router import ChatToolRouter

logger = logging.getLogger("Monika.Application.ChatToolRouter")


class ChatToolDomainRouter:
    """Selects tools for domain-vertical intents and multi-domain fallback queries."""

    _ARCH_RESEARCH_RE = re.compile(
        r"\b(arsitektur|architecture|agentic|harness|codebase|microservices?|compaction|llm|agent|software|refactor\w*)\b",
        re.IGNORECASE,
    )
    _MARKET_ENTITY_RE = re.compile(
        r"\b(fomc|cpi|nfp|gdp|pce|fedwatch|treasury|yield|dxy|vix|forex|saham|crypto|gold|xau|eurusd|portfolio|order|entry|broker|mt5|interest\s*rate|suku\s*bunga)\b",
        re.IGNORECASE,
    )

    def __init__(self, router: ChatToolRouter) -> None:
        self._router = router

    def route_domain_verticals(self, q_clean: str) -> Optional[List[Dict[str, Any]]]:
        r = self._router
        q_lower = q_clean.lower()
        is_arch_topic = bool(self._ARCH_RESEARCH_RE.search(q_clean)) and not bool(
            r.SYMBOL_PATTERNS.search(q_clean)
            or r.PORTFOLIO_PATTERNS.search(q_clean)
            or self._MARKET_ENTITY_RE.search(q_clean)
        )
        if r.RESEARCH_PATTERNS.search(q_clean) and (not r.POWER_TOOL_PATTERNS.search(q_clean) or is_arch_topic):
            is_market_research = not is_arch_topic and bool(
                r.MACRO_PATTERNS.search(q_clean)
                or r.SYMBOL_PATTERNS.search(q_clean)
                or r.TRADE_KEYWORDS.search(q_clean)
                or r.SENTIMENT_PATTERNS.search(q_clean)
                or any(k in q_lower for k in ("market", "pasar", "trading", "strategy", "strategi", "mean reversion"))
            )
            if not is_market_research:
                res_names: List[str] = list(r.GENERAL_RESEARCH_TOOL_NAMES)
                if is_arch_topic:
                    res_names = ["search_files", *res_names]
                if r.POWER_TOOL_PATTERNS.search(q_clean):
                    res_names = ["delegate_task", "todo_write", *res_names]
                if ChatToolPolicy.MISSION_START_PATTERNS.search(q_clean) or len(q_clean) >= 240:
                    res_names = ["start_autonomous_mission", "get_mission_status", *res_names]
                selected = r._get_tools_by_names(res_names)
                if selected:
                    logger.info(f"ChatToolRouter: Selected GENERAL RESEARCH intent ({len(selected)} tools)")
                    return r._finalize_selected(selected, intent_domain="research")
            is_academic_or_social = bool(
                re.search(
                    r"\b(paper|jurnal|akademik|academic|arxiv|ssrn|reddit|social|sentimen|sentiment|url|link|website)\b",
                    q_lower,
                )
            )
            research_tool_names = (
                [
                    "web_search",
                    "get_news_items",
                    "get_news_digest",
                    "read_url",
                    "get_vix",
                    "get_fear_greed",
                    "search_academic",
                    "search_social_sentiment",
                    "browser",
                    "get_fedwatch_probabilities",
                    "get_central_bank_expectations",
                    "get_treasury_yields",
                    "get_interest_rates",
                    "get_eia_oil_inventory",
                    "get_economic_calendar",
                    "get_cot_report",
                    "propose_action",
                ]
                if is_academic_or_social
                else [
                    "web_search",
                    "get_fedwatch_probabilities",
                    "get_treasury_yields",
                    "get_interest_rates",
                    "save_market_intelligence",
                    "get_news_items",
                    "get_news_digest",
                    "get_economic_calendar",
                    "get_central_bank_expectations",
                    "get_eia_oil_inventory",
                    "get_cot_report",
                    "diff_central_bank_documents",
                    "get_vix",
                    "get_dxy",
                    "read_url",
                    "search_social_sentiment",
                    "get_earnings_calendar",
                    "get_indonesia_macro",
                    "browser",
                    "search_academic",
                    "propose_action",
                ]
            )
            selected = r._get_tools_by_names(research_tool_names)
            logger.info(f"ChatToolRouter: Selected MARKET RESEARCH intent ({len(selected)} tools)")
            return r._finalize_selected(selected, intent_domain="trading")

        if r.LEARNING_PATTERNS.search(q_clean):
            selected = r._get_tools_by_names(
                [
                    "trigger_learning_cycle",
                    "get_active_negative_constraints",
                    "get_asset_analysis",
                    "get_trade_details",
                    "get_trade_history",
                    "get_recent_activity",
                    "get_risk_state",
                    "get_paper_trading_performance",
                    "propose_action",
                ]
            )
            logger.info(f"ChatToolRouter: Selected LEARNING intent ({len(selected)} tools)")
            return r._finalize_selected(selected)

        if r.DIAGNOSTIC_PATTERNS.search(q_clean):
            diagnostic_names = [
                "get_rejection_history",
                "get_latest_risk_verdict",
                "get_system_health",
                "read_system_logs",
                "get_trade_details",
                "get_trade_history",
                "get_risk_state",
                "search_historical_memories",
                "get_asset_analysis",
                "get_fundamental_brief",
                "get_recent_activity",
                "get_economic_calendar",
                "get_account_info",
                "get_spread_snapshot",
            ]
            if r.SYMBOL_PATTERNS.search(q_clean):
                diagnostic_names.extend(["get_chart", "get_smc_zones", "get_technical_indicators", "get_market_quote"])
            selected = r._get_tools_by_names(diagnostic_names)
            logger.info(f"ChatToolRouter: Selected DIAGNOSTIC intent ({len(selected)} tools)")
            return r._finalize_selected(selected)

        if r.SCRIPTING_PATTERNS.search(q_clean):
            script_tools = [
                "execute_analysis_code",
                "execute_code",
                "save_script",
                "list_saved_scripts",
                "run_saved_script",
                "get_price_history",
                "get_technical_indicators",
                "get_market_quote",
                "get_spread_snapshot",
                "get_treasury_yields",
                "get_dxy",
                "get_vix",
                "get_market_correlations",
                "run_analytical_query",
            ]
            if re.search(r"\b(backtest|walk[- ]?forward)\b", q_clean, re.I):
                script_tools = ["run_walk_forward_analysis", "run_custom_strategy_backtest", *script_tools]
            if re.search(r"\b(custom\s*indicator|indikator\s+kustom)\b", q_clean, re.I):
                script_tools = ["manage_custom_indicator", *script_tools]
            selected = r._get_tools_by_names(script_tools)
            logger.info(f"ChatToolRouter: Selected SCRIPTING intent ({len(selected)} tools)")
            return r._finalize_selected(selected)

        if r.BACKTEST_PATTERNS.search(q_clean):
            bt_names = [
                "run_strategy_backtest",
                "run_monte_carlo_simulation",
                "run_walk_forward_analysis",
                "run_parameter_plateau_optimization",
                "get_edge_tracker_status",
                "query_signal_performance",
                "get_active_negative_constraints",
                "export_historical_data_csv",
                "get_price_history",
                "get_technical_indicators",
                "get_market_regime",
                "get_seasonality",
                "save_script",
                "run_saved_script",
            ]
            if re.search(r"\b(custom|kustom|indikator|indicator|z[- ]?score)\b", q_clean, re.I):
                bt_names = ["manage_custom_indicator", "run_custom_strategy_backtest", *bt_names]
            selected = r._get_tools_by_names(bt_names)
            logger.info(f"ChatToolRouter: Selected BACKTEST intent ({len(selected)} tools)")
            return r._finalize_selected(selected)

        if r.PRE_EVENT_PATTERNS.search(q_clean) or re.search(
            r"\b(schedule_event_rule|event\s*rule|event_rule|block\s+new\s+entries|tighten_sl|close_exposed)\b",
            q_clean,
            re.I,
        ):
            pre_event_tools = [
                "schedule_event_rule",
                "schedule_pre_news_shield",
                "get_economic_calendar",
                "get_macro_priced_in_score",
                "get_fedwatch_probabilities",
                "get_treasury_yields",
                "get_dxy",
                "get_cot_report",
                "get_retail_sentiment",
                "get_smc_zones",
                "get_market_session",
                "get_fundamental_brief",
                "get_news_digest",
                "web_search",
                "get_market_correlations",
                "get_price_history",
            ]
            if re.search(r"\b(polymarket|prediction\s*market|pasar\s*prediksi|odds)\b", q_clean, re.I):
                pre_event_tools = ["get_prediction_market_odds", *pre_event_tools]
            if r.SYMBOL_PATTERNS.search(q_clean):
                pre_event_tools.extend(["get_chart", "get_technical_indicators", "get_asset_analysis"])
            selected = r._get_tools_by_names(pre_event_tools)
            logger.info(f"ChatToolRouter: Selected PRE_EVENT intent ({len(selected)} tools)")
            return r._finalize_selected(selected)

        if r.DAILY_PLAYBOOK_PATTERNS.search(q_clean):
            daily_playbook_tools = [
                "get_fundamental_brief",
                "get_asset_analysis",
                "get_economic_calendar",
                "get_news_digest",
                "get_news_items",
                "trigger_market_scan",
                "get_retail_sentiment",
                "get_cot_report",
                "get_market_session",
                "get_smc_zones",
                "get_optimal_intraday_levels",
                "get_daily_range_context",
                "get_spread_snapshot",
                "get_dxy",
                "web_search",
            ]
            if r.SYMBOL_PATTERNS.search(q_clean):
                daily_playbook_tools = [
                    "get_asset_analysis",
                    "get_technical_indicators",
                    "get_smc_zones",
                    "get_fundamental_brief",
                    "get_chart",
                    *daily_playbook_tools,
                ]
            selected = r._get_tools_by_names(daily_playbook_tools)
            logger.info(f"ChatToolRouter: Selected DAILY_PLAYBOOK intent ({len(selected)} tools)")
            return r._finalize_selected(selected)

        if (r.TRADE_KEYWORDS.search(q_clean) or r.CONDITIONAL_ANALYSIS_PATTERNS.search(q_clean)) and not (
            r.MACRO_PATTERNS.search(q_clean) and not r.TRADE_KEYWORDS.search(q_clean)
        ):
            return self.route_trade_intent(q_clean)

        if r.TIMESFM_PATTERNS.search(q_clean) and not (
            r.MACRO_PATTERNS.search(q_clean) or r.RESEARCH_PATTERNS.search(q_clean)
        ):
            selected = r._get_tools_by_names(
                [
                    "get_timesfm_forecast",
                    "get_price_history",
                    "get_technical_indicators",
                    "get_optimal_intraday_levels",
                    "get_daily_range_context",
                    "get_market_regime",
                    "get_atr",
                    "get_chart",
                ]
            )
            logger.info(f"ChatToolRouter: Selected TIMESFM intent ({len(selected)} tools)")
            return r._finalize_selected(selected)
        if r.POWER_TOOL_PATTERNS.search(q_clean):
            power_names: List[str] = list(r.PACK_POWER_TOOLS)
            if r.SYMBOL_PATTERNS.search(q_clean) or r.PORTFOLIO_PATTERNS.search(q_clean):
                power_names = ["get_market_quote", "get_portfolio_state", *power_names]
            selected = r._get_tools_by_names(power_names)
            if selected:
                logger.info(f"ChatToolRouter: Selected POWER_TOOLS intent ({len(selected)} tools)")
                return r._finalize_selected(
                    selected,
                    intent_domain="trading"
                    if (r.SYMBOL_PATTERNS.search(q_clean) or r.PORTFOLIO_PATTERNS.search(q_clean))
                    else "general",
                )

        return None

    def route_trade_intent(self, q_clean: str) -> List[Dict[str, Any]]:
        r = self._router
        is_conditional = bool(r.CONDITIONAL_ANALYSIS_PATTERNS.search(q_clean))
        is_explicit_execution = bool(
            re.search(
                r"\b(?:buka\s+posisi|open\s+(?:buy|sell|position|trade)|execute|eksekusi|pasang\s+(?:limit|stop|order)|"
                r"propose_action|close|tutup\s+posisi|trailing|set_trailing_stop|/trade|alert|notifikasi|margin)\b",
                q_clean,
                re.I,
            )
        )
        is_advisory = is_conditional or (
            r.SYMBOL_PATTERNS.search(q_clean)
            and re.search(
                r"\b(?:kondisi|lebih\s+baik|buy\s+atau\s+sell|beli\s+atau\s+jual|bagaimana|prospek|outlook|peluang|arah)\b",
                q_clean,
                re.I,
            )
            and not is_explicit_execution
        )
        if is_advisory:
            trade_tool_names: List[str] = [
                "get_comprehensive_asset_brief",
                "get_market_quote",
                "get_asset_analysis",
                "get_technical_indicators",
                "get_smc_zones",
                "get_economic_calendar",
                "get_dxy",
                "get_fundamental_brief",
                "calculate_position_size",
                "get_open_positions",
                "get_risk_state",
                "propose_action",
            ]
        else:
            trade_tool_names = [
                "propose_action",
                "get_open_positions",
                "calculate_position_size",
                "get_risk_state",
                "get_account_info",
            ]
        if re.search(r"\b(?:ticket|tiket)\s*#?\d+\b|#\d{4,}", q_clean, re.I):
            trade_tool_names = ["get_trade_details", "get_trade_history", *trade_tool_names]
        if re.search(r"\bmargin\b", q_clean, re.I):
            trade_tool_names.append("calculate_margin")
        if re.search(r"\b(alert|notifikasi|notif|ingat)\b", q_clean, re.I):
            trade_tool_names.extend(["create_price_alert", "create_indicator_alert", "schedule_event_rule"])
        if re.search(r"\btrailing\b", q_clean, re.I):
            trade_tool_names.append("set_trailing_stop")
        if re.search(r"\b(close|tutup)\b", q_clean, re.I):
            trade_tool_names.append("close_positions_batch")
        if not is_advisory and (is_conditional or r.SYMBOL_PATTERNS.search(q_clean)):
            trade_tool_names.extend(
                [
                    "get_comprehensive_asset_brief",
                    "get_smc_zones",
                    "get_asset_analysis",
                    "get_chart",
                    "get_dxy",
                    "get_atr",
                    "get_economic_calendar",
                ]
            )
        trade_tool_names.extend(
            [
                "get_pending_orders",
                "get_spread_snapshot",
                "get_price_history",
                "calculate_margin",
                "create_price_alert",
                "create_indicator_alert",
                "schedule_event_rule",
                "set_trailing_stop",
                "close_positions_batch",
                "get_chart",
            ]
        )
        selected = r._get_tools_by_names(trade_tool_names)
        logger.info(f"ChatToolRouter: Selected TRADE/ANALYSIS intent ({len(selected)} tools)")
        return r._finalize_selected(selected)

    def route_multi_domain_fallback(self, q_clean: str, domain: Optional[str]) -> List[Dict[str, Any]]:
        r = self._router
        has_sentiment = bool(r.SENTIMENT_PATTERNS.search(q_clean))
        has_report = bool(r.REPORT_PATTERNS.search(q_clean))
        has_portfolio = bool(r.PORTFOLIO_PATTERNS.search(q_clean))
        has_macro = bool(r.MACRO_PATTERNS.search(q_clean))
        has_symbol = bool(r.SYMBOL_PATTERNS.search(q_clean))
        has_system = bool(r.SYSTEM_PATTERNS.search(q_clean))
        has_database = bool(r.DATABASE_PATTERNS.search(q_clean))
        has_workspace = bool(r.WORKSPACE_PATTERNS.search(q_clean))
        has_generic_analysis = bool(re.search(r"\banalisis\b", q_clean, re.IGNORECASE))
        has_tech = (
            bool(r.TECHNICAL_PATTERNS.search(q_clean))
            or (has_symbol and not (has_sentiment or has_report or has_macro or has_portfolio))
            or (
                has_generic_analysis
                and not (
                    has_sentiment
                    or has_report
                    or has_macro
                    or has_portfolio
                    or has_system
                    or has_database
                    or has_workspace
                )
            )
        )
        domain_count = sum(
            [has_sentiment, has_report, has_portfolio, has_macro, has_tech, has_system, has_database, has_workspace]
        )
        if domain_count >= 3:
            logger.info(
                f"ChatToolRouter: Multi-domain complex query detected ({domain_count} domains). "
                "Using bounded domain union."
            )

        from monika.application.agent.chat_intent_fusion import (
            TRADING_SEMANTIC_BLOCKLIST,
            extract_interleaved_entity_anchors,
        )

        semantic_tool_names = [
            t
            for t in r._semantic_vector_search(q_clean, top_k=8, min_score=0.14)
            if t not in TRADING_SEMANTIC_BLOCKLIST and not t.startswith(("terminal_", "mcp_"))
        ]
        ordered_names: List[str] = []
        seen_names: set[str] = set()

        def _add_names(names: List[str] | tuple[str, ...]) -> None:
            for item in names:
                if item not in seen_names:
                    seen_names.add(item)
                    ordered_names.append(item)

        entity_anchors = extract_interleaved_entity_anchors(q_clean)
        if entity_anchors:
            _add_names(entity_anchors[:6])

        def _add_round1_anchors() -> None:
            if has_portfolio:
                _add_names(["get_open_positions", "get_pnl_summary"])
            if has_macro:
                _add_names(
                    ["get_fedwatch_probabilities", "get_interest_rates", "get_treasury_yields", "get_fundamental_brief"]
                )
            if has_tech:
                _add_names(["get_chart", "get_smc_zones", "get_technical_indicators"])
            if has_sentiment:
                _add_names(["get_fear_greed_index", "get_retail_sentiment"])
            if has_report:
                _add_names(["get_paper_trading_performance", "query_signal_performance"])
            if has_system:
                if re.search(r"\b(cpu|ram|disk|telemetri|telemetry)\b", q_clean, re.I):
                    _add_names(["get_server_telemetry", "get_system_health", "get_token_usage_and_costs"])
                else:
                    _add_names(["get_system_health", "get_token_usage_and_costs"])
            if has_database:
                _add_names(["read_database_records", "run_analytical_query"])

        if domain_count >= 3:
            _add_round1_anchors()

        if len(entity_anchors) > 6:
            _add_names(entity_anchors[6:])

        if has_workspace:
            _add_names(
                [
                    t_name
                    for t_name in r.tool_map
                    if t_name.startswith("mcp_")
                    and any(k in t_name for k in ("workspace", "fs", "excel", "notion", "file"))
                ][:4]
            )
        if re.search(r"\b(korelasi|correlation|cross[- ]?asset)\b", q_clean, re.I):
            _add_names(["get_market_correlations"])
        if has_database:
            _add_names(["query_database_sql", "inspect_database_schema"])
        self._append_round0_domain_tools(
            q_clean,
            _add_names,
            has_tech=has_tech,
            has_macro=has_macro,
            has_report=has_report,
            has_portfolio=has_portfolio,
            has_sentiment=has_sentiment,
            has_system=has_system,
        )
        if domain_count < 3:
            _add_round1_anchors()
        if semantic_tool_names:
            for st in semantic_tool_names[:2]:
                if len(ordered_names) >= 12:
                    break
                _add_names([st])
        self._append_round2_domain_tools(
            _add_names,
            has_macro=has_macro,
            has_tech=has_tech,
            has_portfolio=has_portfolio,
            has_report=has_report,
            has_sentiment=has_sentiment,
            has_database=has_database,
            has_system=has_system,
        )

        portfolio_only = has_portfolio and not (
            has_tech or has_macro or has_report or has_system or has_sentiment or has_database
        )
        if semantic_tool_names:
            budget = 5 if portfolio_only else 12
            for st in semantic_tool_names:
                if len(ordered_names) >= budget:
                    break
                _add_names([st])

        if ordered_names:
            selected = r._get_tools_by_names(ordered_names)
            if len(selected) >= 1:
                max_cap = 10 if portfolio_only else r.MAX_ROUTED_TOOLS
                logger.info(f"ChatToolRouter: Routed to tools ({len(selected)} tools, cap={max_cap})")
                return r._finalize_selected(selected, intent_domain="trading", max_tools=max_cap)

        is_trading_fallback = (
            domain == "trading"
            or has_sentiment
            or has_report
            or has_portfolio
            or has_macro
            or has_tech
            or has_symbol
            or bool(r.TRADE_KEYWORDS.search(q_clean))
        )
        fallback_names: List[str] = (
            [
                "get_account_info",
                "get_open_positions",
                "get_asset_analysis",
                "get_market_session",
                "get_system_health",
                "propose_action",
            ]
            if is_trading_fallback
            else list(r.GENERAL_TOOL_NAMES)
        )
        core_tools = r._get_tools_by_names(fallback_names)
        if core_tools:
            logger.info(f"ChatToolRouter: Defaulting to Core Primitives ({len(core_tools)} tools).")
            return r._finalize_selected(core_tools, intent_domain="trading" if is_trading_fallback else "general")

        logger.info("ChatToolRouter: Defaulting to full toolset.")
        return r.all_tools

    @staticmethod
    def _append_round0_domain_tools(
        q_clean: str,
        add_names: Any,
        *,
        has_tech: bool,
        has_macro: bool,
        has_report: bool,
        has_portfolio: bool,
        has_sentiment: bool,
        has_system: bool,
    ) -> None:
        if has_tech:
            if re.search(r"\b(smt|divergence|divergensi)\b", q_clean, re.I):
                add_names(["get_smt_divergence", "get_divergences"])
            if re.search(r"\b(pivot|camarilla|woodie)\b", q_clean, re.I):
                add_names(["get_pivot_points"])
            if re.search(r"\b(ichimoku|tenkan|kijun|cloud)\b", q_clean, re.I):
                add_names(["get_ichimoku"])
            if re.search(r"\b(pattern|pola|harmonic)\b", q_clean, re.I):
                add_names(["scan_chart_patterns", "scan_pattern_similarity"])
            if re.search(r"\b(seasonality|musiman)\b", q_clean, re.I):
                add_names(["get_seasonality"])
            if re.search(r"\b(fibo|fibonacci|retracement|expansion)\b", q_clean, re.I):
                add_names(["get_fibonacci_levels"])
            if re.search(r"\b(volatility|volatilitas|atr)\b", q_clean, re.I):
                add_names(["get_volatility_regime", "get_atr"])
            if re.search(r"\b(breaker|judas|inducement|wick|equal|eqh|eql)\b", q_clean, re.I):
                add_names(
                    [
                        "get_breaker_blocks",
                        "get_judas_swing",
                        "get_inducements",
                        "get_wick_to_wick_fvg",
                        "get_inverted_fvg",
                        "get_equal_highs_lows",
                    ]
                )
        if has_macro:
            if re.search(r"\b(berita|news|headline|breaking)\b", q_clean, re.I):
                add_names(["get_news_items", "get_news_digest"])
            if re.search(r"\b(indonesia|bi_rate|bank\s*indonesia|rupiah|jisdor|bps)\b", q_clean, re.I):
                add_names(["get_indonesia_macro"])
            if re.search(r"\b(earnings|laba\s*perusahaan|corporate\s*earnings|eps)\b", q_clean, re.I):
                add_names(["get_earnings_calendar"])
            if re.search(r"\b(redline|diff|statement|minutes|notulen|bank\s*sentral|central\s*bank)\b", q_clean, re.I):
                add_names(["diff_central_bank_documents", "get_central_bank_expectations"])
            if re.search(r"\b(cot|positioning)\b", q_clean, re.I):
                add_names(["get_cot_report"])
            if re.search(
                r"\b(history|histor|sejarah|precedent|press\s*conference|speech|pidato|warsh|powell|fomc|kenapa|mengapa|causes?|penyebab|riset|research)\b",
                q_clean,
                re.I,
            ):
                add_names(["web_search"])
            if len(q_clean) > 150 or re.search(
                r"\b(komprehensif|fedwatch|dot\s*plot|press\s*conference|hawkish|dovish|riset|save|simpan|intel)\b",
                q_clean,
                re.I,
            ):
                add_names(["save_market_intelligence"])
        if has_report:
            add_names(["get_recent_system_messages"])
            if re.search(
                r"\b(statistik|stats|winrate|win\s*rate|profit\s*factor|holding\s*time|sharpe|sortino|expectancy|breakdown|analitik|analytical)\b",
                q_clean,
                re.I,
            ):
                add_names(["run_analytical_query", "query_signal_performance"])
            if re.search(r"\b(edge|alpha|calibration|kalibrasi)\b", q_clean, re.I):
                add_names(["get_edge_tracker_status", "get_calibration_status"])
            if re.search(r"\b(excel|xlsx)\b", q_clean, re.I):
                add_names(["export_trades_to_excel"])
            if re.search(r"\b(docx|word)\b", q_clean, re.I):
                add_names(["generate_docx_report"])
            if re.search(r"\b(pptx|powerpoint|deck|slide)\b", q_clean, re.I):
                add_names(["generate_pptx_deck"])
            if re.search(r"\b(tearsheet)\b", q_clean, re.I):
                add_names(["generate_tearsheet_report"])
        if has_portfolio:
            if re.search(r"\b(komisi|commission|fee|biaya\s*broker|swap)\b", q_clean, re.I):
                add_names(["get_broker_expenses_summary"])
            if re.search(r"\b(tick|tick\s*flow|delta\s*tick|export\s*tick|raw\s*tick)\b", q_clean, re.I):
                add_names(["get_recent_tick_flow", "export_tick_data"])
            if re.search(r"\b(shock|stress|simulasi)\b", q_clean, re.I):
                add_names(["simulate_price_shock"])
            if re.search(r"\b(history|riwayat)\b", q_clean, re.I):
                add_names(["get_trade_history"])
            if re.search(
                r"\b(deal|deals|order\s*history|eksekusi|execution|ticket|mt5|broker)\b"
                r"|\b(history|riwayat)\s+(trade|trading|posisi|position|order|deal|eksekusi|broker|mt5)\b"
                r"|\b(trade|trading|posisi|position|order|deal|eksekusi|broker|mt5)\s+(history|riwayat)\b",
                q_clean,
                re.I,
            ):
                add_names(["get_trade_history", "get_mt5_deal_history", "get_mt5_order_history"])
            if re.search(r"\b(paper)\b", q_clean, re.I):
                add_names(["get_paper_trading_performance"])
            if re.search(r"\b(trigger)\b", q_clean, re.I):
                add_names(["get_active_triggers"])
        if has_sentiment:
            if re.search(r"\b(fxssi|retail|order\s*book)\b", q_clean, re.I):
                add_names(["get_fxssi_sentiment", "get_retail_sentiment"])
            if re.search(r"\b(funding|crypto|perpetual|fear|greed)\b", q_clean, re.I):
                add_names(["get_funding_rate", "get_fear_greed_index"])
        if has_system:
            if re.search(
                r"\b(command|commands|slash|perintah|cli|telegram|daftar\s+perintah|menu)\b",
                q_clean,
                re.I,
            ):
                add_names(["list_operator_commands"])
            if re.search(r"\b(prd|dokumentasi|docs|arsitektur|architecture)\b", q_clean, re.I):
                add_names(["search_system_docs"])
            if re.search(r"\b(runtime|config|parameter)\b", q_clean, re.I):
                add_names(["inspect_monika_runtime"])
            if re.search(r"\b(api|endpoint|monika_api)\b", q_clean, re.I):
                add_names(["monika_api"])
            if re.search(
                r"\b(pesan|laporan|report|notif\w*|alert|brief|tearsheet|tadi|itu|terakhir|dikirim)\b",
                q_clean,
                re.I,
            ):
                add_names(["get_recent_system_messages"])
            if re.search(r"\b(token|biaya|cost|usage)\b", q_clean, re.I):
                add_names(["get_token_usage_and_costs"])
            if re.search(r"\b(latency|latensi|rtt|ping)\b", q_clean, re.I):
                add_names(["get_latency_breakdown"])
            if re.search(r"\b(cpu|ram|memory|memori|disk|telemetri|telemetry|resource)\b", q_clean, re.I):
                add_names(["get_server_telemetry"])
            if re.search(
                r"\b(compile|mql5|expert\s*advisor|mt5|metatrader|algo\s*trading|broker\s*logs?|deal|deals)\b",
                q_clean,
                re.I,
            ):
                add_names(
                    [
                        "get_mt5_deal_history",
                        "get_mt5_order_history",
                        "get_mt5_broker_logs",
                        "get_mt5_terminal_info",
                        "get_broker_expenses_summary",
                        "compile_mql5_ea",
                        "terminal",
                    ]
                )

    @staticmethod
    def _append_round2_domain_tools(
        add_names: Any,
        *,
        has_macro: bool,
        has_tech: bool,
        has_portfolio: bool,
        has_report: bool,
        has_sentiment: bool,
        has_database: bool,
        has_system: bool,
    ) -> None:
        if has_macro:
            add_names(
                [
                    "get_eia_oil_inventory",
                    "get_central_bank_expectations",
                    "get_economic_calendar",
                    "get_bond_yield_spreads",
                    "get_news_digest",
                    "get_news_items",
                    "get_fundamental_brief",
                    "get_dxy",
                    "get_vix",
                    "get_market_session",
                ]
            )
        if has_tech:
            add_names(
                [
                    "get_price_history",
                    "get_multi_timeframe_summary",
                    "get_market_regime",
                    "get_structure_breaks",
                    "get_swing_points",
                    "get_optimal_intraday_levels",
                    "get_daily_range_context",
                ]
            )
        if has_portfolio:
            add_names(["get_account_info", "get_risk_state", "propose_action"])
        if has_report:
            add_names(
                [
                    "get_pnl_summary",
                    "get_trade_history",
                    "get_edge_tracker_status",
                    "get_calibration_status",
                    "get_market_correlations",
                    "get_risk_state",
                ]
            )
        if has_sentiment:
            add_names(
                [
                    "get_funding_rate",
                    "get_fxssi_sentiment",
                    "get_forex_sentiment",
                    "get_structured_sentiment",
                    "search_social_sentiment",
                ]
            )
        if has_database:
            add_names(["query_signal_performance", "propose_action"])
        if has_system:
            add_names(
                [
                    "get_recent_system_messages",
                    "list_operator_commands",
                    "get_server_telemetry",
                    "capture_terminal_screenshot",
                    "get_risk_state",
                    "run_system_doctor_check",
                    "read_system_logs",
                    "get_recent_activity",
                    "manage_cron",
                    "terminal",
                    "computer_use",
                ]
            )
