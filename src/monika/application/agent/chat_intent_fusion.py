# ==============================================================================
# Package: monika.application.agent
# File: chat_intent_fusion.py
# ==============================================================================

"""
Unified Decision-Model Intent Fusion & Semantic-First Tool Ranking.

Combines calibrated Decision Model (`gemini-decision-1` / `jev`) intent and
multi-label capability probabilities with deterministic domain-interleaved
entity anchors and filtered TF-IDF semantic search to select <= 16 tools
without regex-waterfall starvation or OS/raw-SQL leakage.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from monika.application.agent.chat_tool_policy import ChatToolPolicy
from monika.application.agent.routing.capability_packs import CapabilityPackRegistry
from monika.application.agent.routing.decision_tool_router import (
    extract_pack_probabilities,
    infer_effective_domain,
)

if TYPE_CHECKING:
    from monika.application.agent.chat_tool_router import ChatToolRouter

INTENT_PRIMARY_TOOLS: Dict[str, tuple[str, ...]] = {
    "macro_outlook": ("get_fundamental_brief", "get_news_digest", "get_economic_calendar", "get_dxy", "get_vix"),
    "news_verification": ("get_news_items", "get_news_digest", "get_fundamental_brief", "save_market_intelligence"),
    "opportunity_analysis": (
        "get_asset_analysis",
        "get_fundamental_brief",
        "get_smc_zones",
        "get_technical_indicators",
        "trigger_market_scan",
    ),
    "portfolio_pnl": ("get_open_positions", "get_pnl_summary", "get_trade_history", "get_paper_trading_performance"),
    "loss_diagnostics": (
        "get_trade_history",
        "get_trade_details",
        "search_historical_memories",
        "get_active_negative_constraints",
        "get_rejection_history",
    ),
    "trade_action": ("propose_action", "get_open_positions", "calculate_position_size", "get_risk_state"),
    "system_ops": (
        "inspect_monika_runtime",
        "search_system_docs",
        "monika_api",
        "get_system_health",
        "get_recent_system_messages",
        "list_operator_commands",
        "get_token_usage_and_costs",
        "get_recent_activity",
        "read_system_logs",
    ),
    "raw_database_sql": ("query_database_sql", "read_database_records", "inspect_database_schema"),
    "coding_workspace": ("read_file", "search_files", "apply_file_patch", "terminal"),
    "quant_code_lab": (
        "execute_code",
        "save_script",
        "run_saved_script",
        "run_analytical_query",
        "evaluate_custom_indicator",
    ),
    "web_research": ("web_search", "read_url", "search_academic", "save_market_intelligence"),
    "cua_desktop": ("computer_use", "browser_session_navigate", "capture_terminal_screenshot"),
    "chart_visual_review": (
        "chart_vision_analyze",
        "inspect_user_chart",
        "manage_chart_drawings",
        "capture_mt5_chart_screenshot",
        "get_mt5_chart_objects",
        "plot_price_chart",
    ),
    "skill_lifecycle": ("skills_list", "skill_view", "create_skill", "skill_manage", "bind_skill_to_agents"),
    "ui_config_control": (
        "update_config_parameter",
        "switch_agent_model",
        "inspect_monika_runtime",
        "search_system_docs",
        "monika_api",
        "list_operator_commands",
        "get_system_health",
        "run_system_doctor_check",
    ),
    "model_catalog_management": (
        "inspect_ai_catalog",
        "ground_ai_model",
        "web_search",
        "read_url",
        "sync_provider_models",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
        "switch_agent_model",
    ),
    "autonomous_mission": (
        "start_autonomous_mission",
        "get_mission_status",
        "pause_mission",
        "list_missions",
    ),
    "strategy_lab": (
        "run_strategy_backtest",
        "run_custom_strategy_backtest",
        "evaluate_strategy_portfolio",
        "audit_candidate_on_sealed_holdout",
    ),
    "mt5_toolkit": (
        "audit_mt5_execution_quality",
        "run_behavioral_discipline_audit",
        "evaluate_prop_firm_readiness",
        "scan_watchlist_setups",
    ),
    "executive_orchestration": CapabilityPackRegistry.get_tools("executive_orchestration")[:4],
    "general_chat": (),
}

CAPABILITY_TOOLS: Dict[str, tuple[str, ...]] = {
    "cap_fundamental_brief": ("get_fundamental_brief", "get_dxy", "get_vix", "get_market_session"),
    "cap_news_intel": ("get_news_items", "get_news_digest", "save_market_intelligence", "get_fundamental_brief"),
    "cap_calendar_macro_data": (
        "get_economic_calendar",
        "get_fedwatch_probabilities",
        "get_dxy",
        "get_central_bank_expectations",
        "get_treasury_yields",
        "get_macro_priced_in_score",
    ),
    "cap_technical_opportunity": (
        "get_asset_analysis",
        "get_smc_zones",
        "get_technical_indicators",
        "trigger_market_scan",
        "get_price_history",
        "get_chart",
    ),
    "cap_portfolio_trades": (
        "get_open_positions",
        "get_pnl_summary",
        "get_trade_history",
        "get_paper_trading_performance",
        "get_active_triggers",
        "get_pending_orders",
    ),
    "cap_diagnostics_memory": (
        "get_trade_history",
        "get_trade_details",
        "search_historical_memories",
        "get_active_negative_constraints",
        "get_rejection_history",
        "get_latest_risk_verdict",
        "get_recent_activity",
    ),
    "cap_risk_sizing_action": (
        "get_risk_state",
        "get_account_info",
        "calculate_position_size",
        "propose_action",
        "get_atr",
        "create_price_alert",
        "close_positions_batch",
    ),
    "cap_sentiment_volatility": ("get_vix", "get_fear_greed_index", "get_retail_sentiment", "get_fxssi_sentiment"),
    "cap_system_ops": (
        "inspect_monika_runtime",
        "search_system_docs",
        "monika_api",
        "get_system_health",
        "get_token_usage_and_costs",
        "get_recent_activity",
        "read_system_logs",
    ),
    "cap_raw_sql_admin": ("query_database_sql", "read_database_records", "inspect_database_schema"),
    "cap_quant_stats": (
        "get_paper_trading_performance",
        "run_analytical_query",
        "query_signal_performance",
        "get_edge_tracker_status",
        "get_calibration_status",
    ),
    "cap_autonomous_missions": ChatToolPolicy.PACK_MISSIONS,
    "cap_strategy_lab": ChatToolPolicy.PACK_STRATEGY_LAB,
    "cap_mt5_toolkit": ChatToolPolicy.PACK_MT5_TOOLKIT,
    "cap_executive_orchestration": CapabilityPackRegistry.get_tools("executive_orchestration"),
}

TRADING_SEMANTIC_BLOCKLIST: frozenset[str] = frozenset(ChatToolPolicy.DANGEROUS_DEV_TOOLS) | frozenset(
    {
        "update_scratchpad",
        "update_config_parameter",
        "switch_agent_model",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
        "sync_provider_models",
        "backup_database",
        "restore_database",
        "reset_paper_trades",
        "tool_search",
        "lsp_query",
        "query_database_sql",
        "read_database_records",
        "inspect_database_schema",
        "terminal_interactive_open",
        "terminal_interactive_write",
        "terminal_interactive_read",
        "terminal_interactive_signal",
        "terminal_interactive_close",
        "terminal",
        "computer_use",
        "browser",
    }
)


def strip_internal_routing_wrappers(message: str) -> str:
    """Strip internal SessionPlan and volatile overlay headers before intent/tool routing."""
    cleaned = re.sub(r"^\[SESSION PLAN\][\s\S]*?\n---\n", "", message.strip())
    cleaned = re.sub(r"<volatile_overlay>[\s\S]*?</volatile_overlay>\s*", "", cleaned)
    cleaned = re.sub(r"<recent_system_outbound[^>]*>[\s\S]*?</recent_system_outbound>\s*", "", cleaned)
    cleaned = re.sub(r"<replied_message_context[^>]*>[\s\S]*?</replied_message_context>\s*", "", cleaned)
    return cleaned.strip()


def _build_model_catalog_anchor_list(q_clean: str) -> List[str]:
    """Order UDMC catalog, discovery, web grounding, and HITL mutation tools by query intent."""
    anchors = ["inspect_ai_catalog", "ground_ai_model", "web_search", "read_url"]
    q_low = q_clean.lower()
    if any(w in q_low for w in ("hapus", "remove", "delete", "deprecate", "usang")):
        tail = [
            "remove_ai_model",
            "switch_agent_model",
            "register_ai_model",
            "manage_ai_provider",
            "sync_provider_models",
        ]
    elif any(
        w in q_low
        for w in ("provider", "router", "harness", "openrouter", "9router", "ninerouter", "opencode", "antigravity")
    ):
        tail = [
            "manage_ai_provider",
            "sync_provider_models",
            "register_ai_model",
            "switch_agent_model",
            "remove_ai_model",
        ]
    elif any(w in q_low for w in ("ganti", "switch", "ubah", "role", "fallback", "primary")):
        tail = [
            "switch_agent_model",
            "register_ai_model",
            "sync_provider_models",
            "manage_ai_provider",
            "remove_ai_model",
        ]
    else:
        tail = [
            "register_ai_model",
            "sync_provider_models",
            "manage_ai_provider",
            "switch_agent_model",
            "remove_ai_model",
        ]
    return [*anchors, *tail]


def _extract_mission_strategy_mt5_anchors(q_clean: str) -> List[str]:
    """Extract high-priority anchors for Autonomous Missions, Strategy Lab, MT5 Toolkit, UI/Skills, and Chart Vision."""
    anchors: List[str] = []
    if ChatToolPolicy.MISSION_CONTROL_PATTERNS.search(q_clean):
        q_low = q_clean.lower()
        if any(w in q_low for w in ("resume", "lanjut")):
            anchors.extend(["resume_mission", "get_mission_status"])
        elif any(w in q_low for w in ("cancel", "batalkan", "hentikan", "stop")):
            anchors.extend(["cancel_mission", "get_mission_status"])
        elif any(w in q_low for w in ("extend", "perpanjang")):
            anchors.extend(["extend_mission_budget", "get_mission_status"])
        elif any(w in q_low for w in ("steer", "arahkan")):
            anchors.extend(["steer_mission", "get_mission_status"])
        else:
            anchors.extend(["pause_mission", "get_mission_status"])
    if ChatToolPolicy.MISSION_STATUS_PATTERNS.search(q_clean):
        anchors.extend(["get_mission_status", "list_missions", "pause_mission"])
    if ChatToolPolicy.MISSION_START_PATTERNS.search(q_clean):
        anchors.extend(["start_autonomous_mission", "get_mission_status"])
    if ChatToolPolicy.ROLLBACK_PROFILE_PATTERNS.search(q_clean):
        anchors.extend(["rollback_strategy_profile", "list_strategy_profiles"])
    if ChatToolPolicy.STOP_ORDER_PATTERNS.search(q_clean):
        if re.search(r"\b(?:batalkan|cancel)\b", q_clean, re.I):
            anchors.extend(["cancel_stale_pending_orders", "get_pending_orders", "propose_action"])
        else:
            anchors.extend(["propose_action", "get_pending_orders", "cancel_stale_pending_orders"])
    if ChatToolPolicy.ALERT_WATCH_PATTERNS.search(q_clean):
        if re.search(r"\b(?:rsi|ema|sma|macd|stochastic|atr|indikator|indicator|custom:)\b", q_clean, re.I):
            anchors.extend(
                ["create_indicator_alert", "create_behavioral_alert", "create_price_alert", "propose_action"]
            )
        elif re.search(r"\b(?:behavioral|psikologi)\b", q_clean, re.I):
            anchors.extend(
                ["create_behavioral_alert", "create_indicator_alert", "create_price_alert", "propose_action"]
            )
        else:
            anchors.extend(
                ["create_price_alert", "create_indicator_alert", "create_behavioral_alert", "propose_action"]
            )
    if ChatToolPolicy.QUARANTINE_PATTERNS.search(q_clean):
        anchors.extend(["create_behavioral_alert", "get_active_negative_constraints", "get_risk_state"])
    if ChatToolPolicy.MT5_EXEC_AUDIT_PATTERNS.search(q_clean):
        anchors.extend(["audit_mt5_execution_quality", "get_trade_history"])
    if ChatToolPolicy.MT5_DISCIPLINE_PATTERNS.search(q_clean):
        anchors.extend(["run_behavioral_discipline_audit", "get_trade_history"])
    if ChatToolPolicy.MT5_PROP_FIRM_PATTERNS.search(q_clean):
        anchors.extend(["evaluate_prop_firm_readiness", "get_risk_state"])
    if ChatToolPolicy.MT5_WATCHLIST_SCAN_PATTERNS.search(q_clean):
        anchors.extend(["scan_watchlist_setups", "trigger_market_scan"])
    if ChatToolPolicy.MT5_PRE_NEWS_SHIELD_PATTERNS.search(q_clean):
        anchors.extend(["schedule_event_rule", "schedule_pre_news_shield", "get_economic_calendar"])
    if ChatToolPolicy.STRATEGY_LAB_PATTERNS.search(q_clean):
        if re.search(r"\b(?:sealed\s+holdout|holdout)\b", q_clean, re.I):
            anchors.append("audit_candidate_on_sealed_holdout")
        if re.search(r"\bwalk[- ]?forward\b", q_clean, re.I):
            anchors.extend(["run_walk_forward_analysis", "run_walk_forward_optimization"])
        if re.search(r"\b(?:portfolio|portofolio)\b", q_clean, re.I):
            anchors.append("evaluate_strategy_portfolio")
        if re.search(r"\b(?:custom|kustom|buat\s+strategi|simpan\s+strategi)\b", q_clean, re.I):
            anchors.extend(
                ["create_or_update_custom_strategy", "run_custom_strategy_backtest", "list_custom_strategies"]
            )
        if re.search(r"\b(?:indicator|indikator)\b", q_clean, re.I):
            anchors.append("list_strategy_indicators")
        if re.search(r"\b(?:profile|profil)\b", q_clean, re.I):
            anchors.append("list_strategy_profiles")
        if re.search(r"\b(?:sync|coverage|cakupan|data\s+historis)\b", q_clean, re.I):
            anchors.extend(["inspect_historical_data_coverage", "sync_historical_data_for_backtest"])
        if not any(
            t in anchors
            for t in (
                "audit_candidate_on_sealed_holdout",
                "run_walk_forward_analysis",
                "run_walk_forward_optimization",
                "evaluate_strategy_portfolio",
                "create_or_update_custom_strategy",
                "list_strategy_indicators",
                "list_strategy_profiles",
                "inspect_historical_data_coverage",
            )
        ):
            anchors.extend(["run_strategy_backtest", "list_custom_strategies"])
    if ChatToolPolicy.MODEL_CATALOG_PATTERNS.search(q_clean):
        for t_cat in _build_model_catalog_anchor_list(q_clean):
            if t_cat not in anchors:
                anchors.append(t_cat)
    if re.search(
        r"\b(ganti\s+tema|ubah\s+tema|dark\s*mode|light\s*mode|theme|buka\s+tab|open\s+tab|navigate\s+tab|ganti\s+model|ubah\s+risk|risk\s+per\s+trade|update_config)\b",
        q_clean,
        re.I,
    ):
        anchors.extend(
            [
                "ui_bridge",
                "update_config_parameter",
                "switch_agent_model",
                "list_operator_commands",
                "get_system_health",
            ]
        )
    if re.search(r"\b(skill|elliott\s+wave|sambungkan\s+skill|buat\s+skill)\b", q_clean, re.I):
        anchors.extend(["skills_list", "skill_view", "create_skill", "skill_manage", "bind_skill_to_agents"])
    if re.search(
        r"\b(tim|team|agent|grup|group|delegasi|suruh|perintah|laporan|feedback|kendala|insiden|briefing|swarm|otonom)\b",
        q_clean,
        re.I,
    ):
        anchors.extend(CapabilityPackRegistry.get_tools("executive_orchestration")[:4] + ("control_agent_group",))
    if re.search(r"\b(screenshot\s+chart|drawing|indikator\s+di\s+chart|review\s+chart|chart_vision)\b", q_clean, re.I):
        anchors.extend(
            [
                "ui_bridge",
                "chart_vision_analyze",
                "inspect_user_chart",
                "manage_chart_drawings",
                "capture_mt5_chart_screenshot",
                "get_mt5_chart_objects",
            ]
        )
    if ChatToolPolicy.QUOTE_PRICE_PATTERNS.search(q_clean):
        anchors.append("get_market_quote")
    return anchors


def extract_interleaved_entity_anchors(q_clean: str) -> List[str]:
    """Extract high-precision entity anchors grouped by domain and interleaved round-robin."""
    buckets: List[List[str]] = []

    def _push(items: List[str]) -> None:
        if items:
            buckets.append(items)

    macro_b: List[str] = []
    if re.search(
        r"\b(brief|briefing|fundamental|makro|macro|kondisi\s*pasar|situasi\s*pasar|pasar\s*hari\s*ini)\b",
        q_clean,
        re.I,
    ):
        macro_b.append("get_fundamental_brief")
    if re.search(
        r"\b(nfp|non[- ]?farm|payroll|cpi|pce|gdp|ppi|fomc|kalender|calendar|jadwal\s*(?:ekonomi|berita|data)|berita\s*merah|red\s*folder|high[- ]?impact)\b",
        q_clean,
        re.I,
    ):
        macro_b.append("get_economic_calendar")
    if re.search(
        r"\b(fedwatch|suku\s*bunga|interest\s*rate|rate\s*cut|rate\s*hike|potong\s*bunga|the\s*fed|powell|fomc)\b",
        q_clean,
        re.I,
    ):
        macro_b.append("get_fedwatch_probabilities")
        if re.search(
            r"\b(fedwatch|central\s*bank|bank\s*sentral|potong\s*suku\s*bunga|rate\s*cut|rate\s*hike|pricing|suku\s*bunga)\b",
            q_clean,
            re.I,
        ):
            macro_b.extend(["get_central_bank_expectations", "get_interest_rates"])
    if re.search(r"\b(yield|treasury|obligasi)\b", q_clean, re.I):
        macro_b.append("get_treasury_yields")
    if re.search(r"\b(dxy|dollar|dolar|greenback)\b", q_clean, re.I):
        macro_b.append("get_dxy")
    if re.search(r"\b(vix|risk[- ]?on|risk[- ]?off)\b", q_clean, re.I):
        macro_b.append("get_vix")
    if re.search(r"\b(fear|greed)\b", q_clean, re.I):
        macro_b.append("get_fear_greed_index")
    if re.search(r"\b(cot|institusi|positioning|commitments\s+of\s+traders)\b", q_clean, re.I):
        macro_b.append("get_cot_report")
    if re.search(r"\b(eia|stok\s*minyak|cadangan\s*minyak|oil\s*inventory)\b", q_clean, re.I):
        macro_b.append("get_eia_oil_inventory")
    if re.search(r"\b(polymarket|prediction\s*market|pasar\s*prediksi|odds)\b", q_clean, re.I):
        macro_b.append("get_prediction_market_odds")
    if re.search(r"\b(pmi|manufaktur|manufacturing\s+and\s+services)\b", q_clean, re.I):
        macro_b.append("get_global_pmi_trend")
    if re.search(r"\b(surprise|kejutan\s+ekonomi)\b", q_clean, re.I):
        macro_b.extend(["get_economic_surprise", "get_surprise_summary"])
    if re.search(r"\b(g10|divergensi\s+makro|macro\s+divergence)\b", q_clean, re.I):
        macro_b.append("get_g10_macro_divergence")
    if re.search(r"\b(net\s*liquidity|systemic\s*stress|likuiditas\s*fed|rrp|tga)\b", q_clean, re.I):
        macro_b.append("get_fed_net_liquidity_and_stress")
    if re.search(r"\b(diff|redline|perbandingan\s+pernyataan|perubahan\s+frasa)\b", q_clean, re.I):
        macro_b.append("diff_central_bank_documents")
    _push(macro_b)

    news_b: List[str] = []
    if re.search(r"\b(berita|news|headline|breaking|selat|hormuz|perang|war|geopolitik|iran|israel)\b", q_clean, re.I):
        news_b.extend(["get_news_items", "get_news_digest"])
    if re.search(r"\b(catat|simpan)\b.*\b(intel|intelijen|pasar|berita|bahwa|opec)\b", q_clean, re.I):
        news_b.append("save_market_intelligence")
    if re.search(r"\b(arsipkan|nonaktifkan|daftar|list)\b.*\b(intel|intelijen|intelligence)\b", q_clean, re.I):
        news_b.extend(["list_active_intelligence", "archive_market_intelligence"])
    _push(news_b)

    port_b: List[str] = []
    if re.search(r"\b(saldo|balance|equity|margin|akun)\b", q_clean, re.I):
        port_b.append("get_account_info")
    if re.search(r"\b(posisi|running|terbuka|open\s*position)\b", q_clean, re.I):
        port_b.append("get_open_positions")
    if re.search(
        r"\b(?:riwayat\s*(?:perdagangan|trading|trade|order|posisi|eksekusi)?|"
        r"trade\s*history|histori\s*trading|hasil\s*(?:riwayat|perdagangan|trading))\b",
        q_clean,
        re.I,
    ):
        port_b.extend(["get_trade_history", "get_paper_trading_performance"])
    if re.search(r"\b(pnl|p&l|profit|untung|rugi|loss)\b", q_clean, re.I):
        port_b.append("get_pnl_summary")
        if re.search(
            r"\b(minggu|seminggu|bulan|hari|riwayat|history|apa\s*saja|daftar|trade|rugi|loss)\b", q_clean, re.I
        ):
            port_b.extend(["get_trade_history", "get_paper_trading_performance"])
    if re.search(r"\b(trigger|triggers|pending\s*order)\b", q_clean, re.I):
        port_b.extend(["get_active_triggers", "get_pending_orders"])
    if re.search(r"\b(win\s*rate|winrate|profit\s*factor|expectancy|sharpe|statistik|per\s*pair)\b", q_clean, re.I):
        port_b.extend(["get_paper_trading_performance", "run_analytical_query", "query_signal_performance"])
    if re.search(
        r"\b(drawdown|batas\s*rugi|batas\s*drawdown|risk\s*state|sisa\s*risk|aman\s*buat\s*entry)\b", q_clean, re.I
    ):
        port_b.extend(["get_risk_state", "get_account_info", "get_open_positions"])
    _push(port_b)

    diag_b: List[str] = []
    if re.search(
        r"\b(penyebab|kenapa|mengapa|alasan|pola\s*kesalahan)\b.*\b(rugi|loss|kalah|ditolak|belum\s*buka|tidak\s*buka|tidak\s*entry|sl)\b"
        r"|\b(belum\s*buka\s*posisi|kena\s*sl\s*terus)\b",
        q_clean,
        re.I,
    ):
        diag_b.extend(
            [
                "get_trade_history",
                "get_trade_details",
                "search_historical_memories",
                "get_active_negative_constraints",
                "get_rejection_history",
                "get_latest_risk_verdict",
                "get_recent_activity",
            ]
        )
    _push(diag_b)

    tech_b: List[str] = []
    if re.search(r"\b(chart|grafik)\b", q_clean, re.I):
        tech_b.append("get_chart")
    has_symbol = bool(ChatToolPolicy.SYMBOL_PATTERNS.search(q_clean))
    has_trade_opp_ctx = bool(
        re.search(r"\b(trade|trading|entry|pair|aset|asset|saham|kripto|forex|terbaik|scan|setup)\b", q_clean, re.I)
    )
    if re.search(r"\b(peluang|prediksi|setup|rekomendasi|bandingkan)\b", q_clean, re.I) and (
        has_symbol or has_trade_opp_ctx
    ):
        tech_b.append("get_asset_analysis")
        if not has_symbol and re.search(r"\b(peluang|terbaik|scan|hari\s*ini|saat\s*ini)\b", q_clean, re.I):
            tech_b.append("trigger_market_scan")
    if (
        re.search(
            r"\b(analisis|analisa|peluang|setup|struktur|bandingkan|sekarang|bagus|kondisi|prospek|outlook)\b",
            q_clean,
            re.I,
        )
        and has_symbol
    ):
        tech_b.extend(
            ["get_comprehensive_asset_brief", "get_asset_analysis", "get_smc_zones", "get_technical_indicators"]
        )
    elif has_symbol and re.search(
        r"\b(buy|sell|beli|jual|long|short|lebih\s+baik|rsi|macd|indikator|smc|fvg|teknikal|technical)\b",
        q_clean,
        re.I,
    ):
        tech_b.extend(["get_comprehensive_asset_brief", "get_technical_indicators", "get_smc_zones"])
    if re.search(r"\b(spread|komisi|biaya\s*broker)\b", q_clean, re.I):
        tech_b.extend(["get_spread_snapshot", "get_broker_expenses_summary"])
    if re.search(r"\b(swap|menginap|overnight|rollover)\b", q_clean, re.I):
        tech_b.append("get_swap_rates")
    if re.search(r"\b(decision\s+quality|kualitas\s+(?:proses\s+)?analis)\b", q_clean, re.I):
        tech_b.append("get_decision_quality_report")
    if re.search(r"\b(tiket|ticket)\s*#?\d+\b|#\d{4,}", q_clean, re.I):
        tech_b.append("get_trade_details")
    if re.search(r"\b(negative\s*constraint|aturan\s*pantangan|pantangan)\b", q_clean, re.I):
        tech_b.append("get_active_negative_constraints")
    if re.search(r"\b(ad-?hoc|pipeline\s+analisis|debate\s+simbol)\b", q_clean, re.I):
        tech_b.append("run_adhoc_symbol_debate")
    if re.search(r"\b(optimal\s+intraday|pdh|pdl|vwap)\b", q_clean, re.I):
        tech_b.append("get_optimal_intraday_levels")
    if re.search(r"\b(liquidity\s+zone|bsl|ssl|buy-side|sell-side)\b", q_clean, re.I):
        tech_b.extend(["get_liquidity_zones", "get_equal_highs_lows"])
    if re.search(r"\b(divergen(?:ce|si))\b", q_clean, re.I):
        tech_b.extend(["get_divergences", "get_smt_divergence"])
    if re.search(r"\b(korelasi|correlation)\b", q_clean, re.I):
        tech_b.append("get_market_correlations")
    if re.search(r"\b(timesfm|kuantil|quantile|forecast\s*harga)\b", q_clean, re.I):
        tech_b.extend(["get_timesfm_forecast", "get_price_history"])
    if re.search(r"\b(backtest|monte\s*carlo|walk[- ]?forward)\b", q_clean, re.I):
        tech_b.extend(["run_strategy_backtest", "run_monte_carlo_simulation", "get_edge_tracker_status"])
    if re.search(r"\b(kalibrasi|calibration|edge\s*tracker|alpha\s*decay)\b", q_clean, re.I):
        tech_b.extend(["get_calibration_status", "get_edge_tracker_status"])
    _push(tech_b)

    act_b: List[str] = []
    if re.search(r"\b(alert|ingatkan|ingetin|notif\w*)\b", q_clean, re.I) and (
        ChatToolPolicy.SYMBOL_PATTERNS.search(q_clean) or re.search(r"\b\d{2,6}(?:\.\d+)?\b", q_clean)
    ):
        act_b.extend(["create_price_alert", "propose_action"])
    if re.search(
        r"\b(tutup|close)\b.*\b(posisi|position|trade|order)\b"
        r"|\b(tutup|close)\s+(?:posisi\s+)?(xau|eur|gbp|usd|btc|xti|emas)",
        q_clean,
        re.I,
    ):
        act_b.extend(["get_open_positions", "propose_action", "close_positions_batch"])
    if re.search(r"\b(lot|sizing|ukuran\s*posisi|sl\s*tp|stop\s*loss|risiko\s*\d+%)\b", q_clean, re.I):
        act_b.extend(["calculate_position_size", "get_atr", "get_smc_zones"])
    _push(act_b)

    sys_b: List[str] = []
    if re.search(
        r"\b(command|commands|slash\s*command|perintah|menu\s+telegram|telegram\s+command|cli\s+command)\b",
        q_clean,
        re.I,
    ):
        sys_b.append("list_operator_commands")
    if re.search(
        r"\b(daily\s*desk\s*report|pesan\s*(?:tadi|itu|terakhir)|laporan\s*(?:tadi|itu|terakhir)|alert\s*(?:tadi|terakhir))\b",
        q_clean,
        re.I,
    ):
        sys_b.append("get_recent_system_messages")
    status_m = re.search(r"\b(sehat|health|status\s*(?:sistem|server|bot|layanan)|layanan\s*sehat)\b", q_clean, re.I)
    token_m = re.search(r"\b(token|biaya\s*(?:api|token)|cost|usage)\b", q_clean, re.I)
    if status_m and token_m:
        if status_m.start() <= token_m.start():
            sys_b.extend(["get_system_health", "get_token_usage_and_costs"])
        else:
            sys_b.extend(["get_token_usage_and_costs", "get_system_health"])
    elif token_m:
        sys_b.append("get_token_usage_and_costs")
    elif status_m or re.search(r"\bserver\b", q_clean, re.I):
        sys_b.append("get_system_health")
    if re.search(r"\b(cpu|ram|disk|telemetri|telemetry)\b", q_clean, re.I):
        sys_b.append("get_server_telemetry")
    if re.search(r"\b(log\s+sistem|system\s+logs?|error\s+log|cek\s+log)\b", q_clean, re.I):
        sys_b.append("read_system_logs")
    if re.search(r"\b(docx|word|\.docx)\b", q_clean, re.I):
        sys_b.append("generate_docx_report")
    if re.search(r"\b(pptx|powerpoint|deck|slide)\b", q_clean, re.I):
        sys_b.append("generate_pptx_deck")
    if re.search(r"\b(excel|xlsx)\b", q_clean, re.I):
        sys_b.append("export_trades_to_excel")
    _push(sys_b)

    power_b: List[str] = []
    if re.search(r"\b(negative\s*constraint|aturan\s*pantangan)\b", q_clean, re.I):
        power_b.append("get_active_negative_constraints")
    if ChatToolPolicy.MEMORY_PATTERNS.search(q_clean):
        power_b.append("memory")
    if ChatToolPolicy.POWER_TOOL_PATTERNS.search(q_clean):
        if re.search(r"\b(sesi|percakapan|obrolan|diskusi|riwayat|session[_ ]?search|history)\b", q_clean, re.I):
            power_b.append("session_search")
        if re.search(r"\b(cron|jadwalkan|schedule|manage_cron|setiap\s+(?:pagi|hari|jam|minggu))\b", q_clean, re.I):
            power_b.append("manage_cron")
        if re.search(r"\b(subagent|delegasi\w*|delegate(?:_task)?|paralel)\b", q_clean, re.I):
            power_b.extend(["delegate_task", "delegate_specialist_analysis"])
        if re.search(r"\b(manage_todo|todo_write|todo|checklist)\b", q_clean, re.I):
            power_b.append("todo_write")
        if re.search(r"\b(plan\s+mode|exit_plan_mode|enter_plan_mode|propose_plan)\b", q_clean, re.I):
            power_b.extend(["enter_plan_mode", "propose_plan", "exit_plan_mode"])
        if re.search(r"\b(klarifikasi|clarify|preferensi|opsi\s+pilihan)\b", q_clean, re.I):
            power_b.append("clarify_with_user")
    if re.search(
        r"\b(ev-?positive|rrr.*monika|riskgate.*monika|syarat\s+matematis.*riskgate|audit_grounding_and_coverage|AGENTS\.md)\b",
        q_clean,
        re.I,
    ):
        power_b.extend(["search_files", "read_file"])
    specific_b: List[str] = []
    if re.search(r"\b(polymarket|prediction\s*market|pasar\s*prediksi|odds)\b", q_clean, re.I):
        specific_b.append("get_prediction_market_odds")
    if re.search(r"\b(korelasi|correlation)\b", q_clean, re.I):
        specific_b.append("get_market_correlations")
    if re.search(r"\b(pmi|manufaktur|manufacturing\s+and\s+services)\b", q_clean, re.I):
        specific_b.append("get_global_pmi_trend")
    if re.search(r"\b(surprise|kejutan\s+ekonomi)\b", q_clean, re.I):
        specific_b.extend(["get_economic_surprise", "get_surprise_summary"])
    if re.search(r"\b(g10|divergensi\s+makro|macro\s+divergence)\b", q_clean, re.I):
        specific_b.append("get_g10_macro_divergence")
    if re.search(r"\b(net\s*liquidity|systemic\s*stress|likuiditas\s*fed|rrp|tga)\b", q_clean, re.I):
        specific_b.append("get_fed_net_liquidity_and_stress")
    if re.search(r"\b(diff|redline|perbandingan\s+pernyataan|perubahan\s+frasa)\b", q_clean, re.I):
        specific_b.append("diff_central_bank_documents")
    if re.search(r"\b(swap|menginap|overnight|rollover)\b", q_clean, re.I):
        specific_b.append("get_swap_rates")
    if re.search(r"\b(decision\s+quality|kualitas\s+(?:proses\s+)?analis)\b", q_clean, re.I):
        specific_b.append("get_decision_quality_report")
    if re.search(r"\b(tiket|ticket)\s*#?\d+\b|#\d{4,}", q_clean, re.I):
        specific_b.append("get_trade_details")
    if re.search(r"\b(negative\s*constraint|aturan\s*pantangan|pantangan)\b", q_clean, re.I):
        specific_b.append("get_active_negative_constraints")
    if re.search(r"\b(ad-?hoc|pipeline\s+analisis|debate\s+simbol)\b", q_clean, re.I):
        specific_b.append("run_adhoc_symbol_debate")
    if re.search(r"\b(optimal\s+intraday|pdh|pdl|vwap)\b", q_clean, re.I):
        specific_b.append("get_optimal_intraday_levels")
    if re.search(r"\b(liquidity\s+zone|bsl|ssl|buy-side|sell-side)\b", q_clean, re.I):
        specific_b.extend(["get_liquidity_zones", "get_equal_highs_lows"])
    if re.search(r"\b(divergen(?:ce|si))\b", q_clean, re.I):
        specific_b.extend(["get_divergences", "get_smt_divergence"])
    if specific_b:
        buckets.insert(0, specific_b)

    if power_b:
        buckets.insert(0, power_b)

    mission_mt5_b = _extract_mission_strategy_mt5_anchors(q_clean)
    if mission_mt5_b:
        buckets.insert(0, mission_mt5_b)

    if ChatToolPolicy.MODEL_CATALOG_PATTERNS.search(q_clean):
        buckets.insert(0, _build_model_catalog_anchor_list(q_clean))

    if ChatToolPolicy.DATABASE_PATTERNS.search(q_clean):
        _push(["query_database_sql", "read_database_records", "inspect_database_schema"])

    interleaved: List[str] = []
    seen: set[str] = set()
    max_len = max((len(b) for b in buckets), default=0)
    for idx in range(max_len):
        for b in buckets:
            if idx < len(b) and b[idx] not in seen:
                seen.add(b[idx])
                interleaved.append(b[idx])
    return interleaved


def fuse_intent_and_semantic_tools(
    router: ChatToolRouter,
    q_clean: str,
    *,
    intent_signals: Mapping[str, Any],
    max_tools: int = ChatToolPolicy.MAX_ROUTED_TOOLS,
    explicit_domain: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Fuse Stage-1 Decision pack probabilities, legacy capabilities, entity anchors, and semantic rank."""
    intent = str(intent_signals.get("intent") or "").strip().lower()
    raw_probs = intent_signals.get("_probabilities")
    probs_map: Mapping[str, Any] = raw_probs if isinstance(raw_probs, Mapping) else {}
    has_explicit_db = bool(ChatToolPolicy.DATABASE_PATTERNS.search(q_clean))
    pack_scores = extract_pack_probabilities(intent_signals)

    entity_anchors = extract_interleaved_entity_anchors(q_clean)
    ordered: List[str] = []
    seen: set[str] = set()

    def _add_one(name: str) -> None:
        if name in router.tool_map and name not in seen:
            seen.add(name)
            ordered.append(name)

    for anchor in entity_anchors:
        _add_one(anchor)

    raw_sql_prob = max(
        float((probs_map.get("cap_raw_sql_admin") or {}).get("true", 0.0) or 0.0),
        float(pack_scores.get("raw_database_sql", 0.0)),
    )
    if intent in INTENT_PRIMARY_TOOLS:
        if intent != "raw_database_sql" or has_explicit_db or raw_sql_prob >= 0.75:
            for tool_name in INTENT_PRIMARY_TOOLS[intent][:4]:
                _add_one(tool_name)

    sorted_packs = sorted(((prob, pid) for pid, prob in pack_scores.items()), reverse=True)
    ranked_packs: List[Tuple[float, str]] = []
    for prob, pid in sorted_packs:
        if len(ranked_packs) == 0 and prob >= 0.45:
            ranked_packs.append((prob, pid))
        elif len(ranked_packs) < 4 and prob >= 0.55:
            ranked_packs.append((prob, pid))
        elif len(ranked_packs) < 6 and prob >= 0.72:
            ranked_packs.append((prob, pid))
    if not ranked_packs and sorted_packs:
        ranked_packs = sorted_packs[:2]

    pack_tool_lists = [CapabilityPackRegistry.get_tools(pid) for _, pid in ranked_packs]
    activated_pack_tools = {t for tools in pack_tool_lists for t in tools}
    for depth in range(5):
        for tools_for_pack in pack_tool_lists:
            if depth < len(tools_for_pack):
                _add_one(tools_for_pack[depth])

    eff_domain = infer_effective_domain(
        intent=intent,
        pack_scores=pack_scores,
        explicit_domain=explicit_domain,
    )
    top_pack_prob = ranked_packs[0][0] if ranked_packs else 0.0
    if top_pack_prob < 0.65:
        sem_candidates = [
            t
            for t in router._semantic_vector_search(q_clean, top_k=6, min_score=0.14)
            if not t.startswith(("terminal_", "mcp_"))
            and (eff_domain != "trading" or t in activated_pack_tools or t not in TRADING_SEMANTIC_BLOCKLIST)
        ]
        for st in sem_candidates[:3]:
            if st in router.tool_map and st not in seen:
                insert_idx = min(len(ordered), max(len(entity_anchors), 7))
                ordered.insert(insert_idx, st)
                seen.add(st)

    if not ordered:
        return None

    selected = router._get_tools_by_names(ordered)
    if not selected:
        return None
    return router._finalize_selected(selected, intent_domain=eff_domain, max_tools=max_tools)
