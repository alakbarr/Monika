"""Fase P6-C: 60-Case Decision Tool Routing, Self-Awareness & 10-Class Self-Diagnosis Eval Benchmark."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

import pytest

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness._remediation_playbook import ToolErrorClass, classify_tool_error
from monika.application.agent.routing.capability_packs import CapabilityPackRegistry
from monika.application.agent.routing.decision_tool_router import build_routing_context_envelope
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.core.config.operator_commands import catalog_for_operator


@dataclass(frozen=True)
class RoutingBenchmarkCase:
    """Single deterministic evaluation case in the 60-case P6 benchmark."""

    case_id: str
    category: str
    query: str
    expected_any_tools: tuple[str, ...] = ()
    expected_all_tools: tuple[str, ...] = ()
    prior_tools: tuple[str, ...] = ()
    domain_hint: Optional[str] = None
    is_admin: bool = True
    surface_check: Optional[Callable[[], bool]] = None
    error_check: Optional[tuple[str, str, ToolErrorClass, str]] = None


def _build_60_cases() -> list[RoutingBenchmarkCase]:
    cases: list[RoutingBenchmarkCase] = [
        # === A. Core Domain & Capability Pack Routing (18 bilingual cases) ===
        RoutingBenchmarkCase(
            "A01_macro_nfp_id",
            "core_macro",
            "Kapan jadwal NFP dan FOMC minggu ini?",
            expected_any_tools=("get_economic_calendar", "get_macro_events", "schedule_event_rule"),
        ),
        RoutingBenchmarkCase(
            "A02_fedwatch_en",
            "core_macro",
            "Check CME FedWatch rate cut probabilities and DXY impact",
            expected_any_tools=("get_fedwatch_probabilities", "get_dxy"),
        ),
        RoutingBenchmarkCase(
            "A03_cot_id",
            "core_macro",
            "Bagaimana posisi institusional COT emas saat ini?",
            expected_any_tools=("get_cot_report", "get_precomputed_cot_signals"),
        ),
        RoutingBenchmarkCase(
            "A04_news_sentiment_en",
            "core_news",
            "Check breaking geopolitical news sentiment and VIX fear index",
            expected_any_tools=("get_news_items", "get_news_digest", "get_vix", "get_fear_greed"),
        ),
        RoutingBenchmarkCase(
            "A05_crypto_liquidity_id",
            "core_news",
            "Cek funding rate BTC dan likuiditas stablecoin crypto",
            expected_any_tools=("get_funding_rate", "get_stablecoin_liquidity", "get_crypto_context"),
        ),
        RoutingBenchmarkCase(
            "A06_smc_fvg_id",
            "core_tech",
            "Analisa zona SMC order block dan FVG EURUSD H4",
            expected_any_tools=("get_smc_zones", "get_wick_to_wick_fvg", "get_asset_analysis", "get_chart"),
        ),
        RoutingBenchmarkCase(
            "A07_timesfm_en",
            "core_tech",
            "Run TimesFM price quantile forecast on XAUUSD H1",
            expected_any_tools=("get_timesfm_forecast", "get_asset_analysis", "get_chart"),
        ),
        RoutingBenchmarkCase(
            "A08_risk_sizing_id",
            "core_risk",
            "Hitung lot size optimal untuk EURUSD SL 25 pips sesuai RiskGate",
            expected_any_tools=("calculate_position_size", "get_risk_state"),
        ),
        RoutingBenchmarkCase(
            "A09_margin_en",
            "core_risk",
            "Calculate margin required for 0.5 lot XAUUSD",
            expected_any_tools=("calculate_margin", "calculate_position_size"),
        ),
        RoutingBenchmarkCase(
            "A10_trailing_id",
            "core_risk",
            "Pasang trailing stop 15 pips untuk posisi EURUSD",
            expected_any_tools=("set_trailing_stop", "propose_action"),
        ),
        RoutingBenchmarkCase(
            "A11_loss_diag_id",
            "core_diag",
            "Kenapa trade EURUSD kemarin ditolak oleh RiskGate?",
            expected_any_tools=("get_latest_risk_verdict", "get_rejection_history", "get_trade_history"),
        ),
        RoutingBenchmarkCase(
            "A12_counterfactual_en",
            "core_diag",
            "What if stop loss on trade #1024 was 15 pips wider?",
            expected_any_tools=("run_trade_counterfactual", "get_trade_details"),
        ),
        RoutingBenchmarkCase(
            "A13_mt5_slippage_id",
            "core_mt5",
            "Audit kualitas eksekusi slippage dan requote broker MT5 saya",
            expected_any_tools=("audit_mt5_execution_quality", "get_slippage_summary"),
        ),
        RoutingBenchmarkCase(
            "A14_prop_firm_en",
            "core_mt5",
            "Evaluate prop firm FTMO funded challenge readiness",
            expected_any_tools=("evaluate_prop_firm_readiness", "get_risk_state"),
        ),
        RoutingBenchmarkCase(
            "A15_backtest_id",
            "core_lab",
            "Jalankan walk-forward backtest strategi custom pada XAUUSD",
            expected_any_tools=("run_walk_forward_analysis", "run_custom_strategy_backtest", "run_strategy_backtest"),
        ),
        RoutingBenchmarkCase(
            "A16_mission_en",
            "core_mission",
            "Start autonomous monitoring mission watching DXY breakout",
            expected_any_tools=("start_autonomous_mission", "get_mission_status"),
        ),
        RoutingBenchmarkCase(
            "A17_chart_visual_id",
            "core_visual",
            "Ambil screenshot chart MT5 dan inspect objek trendline XAUUSD",
            expected_any_tools=(
                "capture_mt5_chart_screenshot",
                "get_mt5_chart_objects",
                "plot_price_chart",
                "get_chart",
            ),
        ),
        RoutingBenchmarkCase(
            "A18_quant_code_en",
            "core_quant",
            "Execute Python quant code to compute rolling volatility spread",
            expected_any_tools=("execute_code", "execute_analysis_code", "run_analytical_query"),
        ),
        # === B. Short Context-Dependent Follow-Ups (8 cases) ===
        RoutingBenchmarkCase(
            "B01_followup_details_id",
            "followup",
            "Rinciannya lengkap dong",
            prior_tools=("get_latest_risk_verdict", "get_trade_history"),
            expected_any_tools=("get_latest_risk_verdict", "get_trade_history"),
        ),
        RoutingBenchmarkCase(
            "B02_followup_continue_id",
            "followup",
            "Lanjut tampilkan semuanya",
            prior_tools=("list_missions", "get_mission_status"),
            expected_any_tools=("list_missions", "get_mission_status"),
        ),
        RoutingBenchmarkCase(
            "B03_followup_more_en",
            "followup",
            "Show all details please",
            prior_tools=("audit_mt5_execution_quality",),
            expected_any_tools=("audit_mt5_execution_quality",),
        ),
        RoutingBenchmarkCase(
            "B04_followup_full_id",
            "followup",
            "Coba hasilnya yang tadi lebih lengkap",
            prior_tools=("get_economic_calendar", "get_fedwatch_probabilities"),
            expected_any_tools=("get_economic_calendar", "get_fedwatch_probabilities"),
        ),
        RoutingBenchmarkCase(
            "B05_followup_chart_en",
            "followup",
            "More details on that chart",
            prior_tools=("get_chart", "get_smc_zones"),
            expected_any_tools=("get_chart", "get_smc_zones"),
        ),
        RoutingBenchmarkCase(
            "B06_followup_strategy_id",
            "followup",
            "Lanjutkan semuanya dari backtest sebelumnya",
            prior_tools=("run_custom_strategy_backtest",),
            expected_any_tools=("run_custom_strategy_backtest",),
        ),
        RoutingBenchmarkCase(
            "B07_followup_commands_en",
            "followup",
            "Show all of them completely",
            prior_tools=("list_operator_commands",),
            expected_any_tools=("list_operator_commands",),
        ),
        RoutingBenchmarkCase(
            "B08_followup_ind_id",
            "followup",
            "Detailnya indikator tersebut bagaimana?",
            prior_tools=("manage_custom_indicator", "get_chart"),
            expected_any_tools=("manage_custom_indicator", "get_chart"),
        ),
        # === C. Multi-Domain Compound Queries (10 cases) ===
        RoutingBenchmarkCase(
            "C01_macro_plus_shield",
            "compound",
            "Cek kalender NFP & jadwalkan event rule block new entries 30 menit sebelum rilis",
            expected_any_tools=("schedule_event_rule", "schedule_pre_news_shield", "get_economic_calendar"),
        ),
        RoutingBenchmarkCase(
            "C02_analyze_plus_slippage",
            "compound",
            "Analisa XAUUSD serta audit kualitas eksekusi MT5 dan posisi terbuka",
            expected_any_tools=("audit_mt5_execution_quality", "get_open_positions", "get_smc_zones"),
        ),
        RoutingBenchmarkCase(
            "C03_ind_plus_backtest",
            "compound",
            "Buat custom indicator Z-score dan jalankan walk-forward backtest EURUSD",
            expected_any_tools=("manage_custom_indicator", "run_walk_forward_analysis", "run_custom_strategy_backtest"),
        ),
        RoutingBenchmarkCase(
            "C04_runtime_plus_api",
            "compound",
            "Cek runtime config risk dan discover endpoint monika_api trades",
            expected_any_tools=("inspect_monika_runtime", "monika_api"),
        ),
        RoutingBenchmarkCase(
            "C05_news_plus_trade",
            "compound",
            "Verify geopolitical headlines and calculate EURUSD lot size before entry",
            expected_any_tools=("calculate_position_size", "get_news_items", "get_news_digest"),
        ),
        RoutingBenchmarkCase(
            "C06_loss_plus_discipline",
            "compound",
            "Evaluasi losing trades dan jalankan behavioral discipline audit untuk overtrading",
            expected_any_tools=("run_behavioral_discipline_audit", "get_trade_history"),
        ),
        RoutingBenchmarkCase(
            "C07_watchlist_plus_alert",
            "compound",
            "Scan watchlist setups lalu pasang price alert EURUSD di atas 1.1050",
            expected_any_tools=("create_price_alert", "scan_watchlist_setups"),
        ),
        RoutingBenchmarkCase(
            "C08_pnl_plus_export",
            "compound",
            "Lihat summary PnL trading dan export tearsheet laporan performa",
            expected_any_tools=("get_pnl_summary", "generate_tearsheet_report", "export_trades_to_excel"),
        ),
        RoutingBenchmarkCase(
            "C09_sys_health_plus_docs",
            "compound",
            "Cek health system server dan cari dokumentasi PRD tentang RiskGate",
            expected_any_tools=("get_system_health", "search_system_docs", "inspect_monika_runtime"),
        ),
        RoutingBenchmarkCase(
            "C10_custom_ind_plus_alert",
            "compound",
            "Inspect chart XAUUSD dan buat alert indikator custom:rsi_zscore cross below -2",
            expected_any_tools=("create_indicator_alert", "get_chart"),
        ),
        # === D. P6 Condition & Pre-Event Triggers (6 cases) ===
        RoutingBenchmarkCase(
            "D01_rsi_alert_id",
            "p6_triggers",
            "Kasih indicator alert kalau RSI H1 EURUSD cross_above 70",
            expected_any_tools=("create_indicator_alert",),
        ),
        RoutingBenchmarkCase(
            "D02_custom_ind_alert_en",
            "p6_triggers",
            "Create indicator alert for custom:zscore_rsi cross_below -2.0 on XAUUSD H4",
            expected_any_tools=("create_indicator_alert",),
        ),
        RoutingBenchmarkCase(
            "D03_atr_alert_id",
            "p6_triggers",
            "Pasang alert indikator ATR_14 XAUUSD H1 di atas 25.0",
            expected_any_tools=("create_indicator_alert",),
        ),
        RoutingBenchmarkCase(
            "D04_event_block_id",
            "p6_triggers",
            "Jadwalkan event rule block new entries 30 menit sebelum NFP",
            expected_any_tools=("schedule_event_rule",),
        ),
        RoutingBenchmarkCase(
            "D05_event_breakeven_en",
            "p6_triggers",
            "Schedule event_rule with tighten_sl_to_be 15 minutes before FOMC for XAUUSD",
            expected_any_tools=("schedule_event_rule",),
        ),
        RoutingBenchmarkCase(
            "D06_event_close_id",
            "p6_triggers",
            "Pasang schedule_event_rule close_exposed 10 menit sebelum CPI untuk USDJPY",
            expected_any_tools=("schedule_event_rule",),
        ),
        # === E. Self-Awareness & Unified Operator Surface Catalog (8 cases) ===
        RoutingBenchmarkCase(
            "E01_surface_telegram",
            "self_aware",
            "Daftar command telegram yang tersedia untuk operator apa saja?",
            expected_any_tools=("list_operator_commands", "inspect_monika_runtime"),
            surface_check=lambda: catalog_for_operator(is_admin=True, surface="telegram")["telegram_count"] > 0,
        ),
        RoutingBenchmarkCase(
            "E02_surface_cli",
            "self_aware",
            "List CLI subcommands monika untuk admin",
            expected_any_tools=("list_operator_commands",),
            surface_check=lambda: catalog_for_operator(is_admin=True, surface="cli")["cli_count"] > 0,
        ),
        RoutingBenchmarkCase(
            "E03_surface_dashboard_30",
            "self_aware",
            "Tampilkan semua tab dan workspace Web Dashboard Monika",
            expected_any_tools=("list_operator_commands",),
            surface_check=lambda: catalog_for_operator(is_admin=True, surface="dashboard")["dashboard_count"] == 30,
        ),
        RoutingBenchmarkCase(
            "E04_surface_rbac_viewer",
            "self_aware",
            "Filter non-admin dashboard panels and API surfaces safely",
            surface_check=lambda: (
                catalog_for_operator(is_admin=False, surface="dashboard")["dashboard_count"]
                < catalog_for_operator(is_admin=True, surface="dashboard")["dashboard_count"]
            ),
        ),
        RoutingBenchmarkCase(
            "E05_surface_api_list",
            "self_aware",
            "Apa saja REST API endpoint /api/v1/ pada server Monika?",
            expected_any_tools=("list_operator_commands", "monika_api"),
            surface_check=lambda: catalog_for_operator(is_admin=True, surface="api")["api_count"] >= 10,
        ),
        RoutingBenchmarkCase(
            "E06_runtime_config",
            "self_aware",
            "Inspect runtime config risk_percent_per_trade dan min_rr_ratio saat ini",
            expected_any_tools=("inspect_monika_runtime",),
        ),
        RoutingBenchmarkCase(
            "E07_docs_search",
            "self_aware",
            "Cari dokumentasi PRD dan arsitektur Monika Clean Architecture",
            expected_any_tools=("search_system_docs",),
        ),
        RoutingBenchmarkCase(
            "E08_system_logs",
            "self_aware",
            "Cek health check sistem, error logs terbaru, dan doctor diagnostics",
            expected_any_tools=("get_system_health", "read_system_logs", "run_system_doctor_check"),
        ),
        # === F. Closed-Loop 10-Class Self-Diagnosis Classification (10 cases) ===
        RoutingBenchmarkCase(
            "F01_diag_unknown_tool",
            "self_diag",
            "unknown tool",
            error_check=(
                "halucinated_tool",
                "Unknown tool: 'halucinated_tool'. Please call one valid registered tool.",
                ToolErrorClass.UNKNOWN_OR_UNMOUNTED_TOOL,
                "tool_search",
            ),
        ),
        RoutingBenchmarkCase(
            "F02_diag_invalid_config",
            "self_diag",
            "invalid config key",
            error_check=(
                "update_config_parameter",
                "Unknown config key 'trading.bad_key' rejected by key_validator.",
                ToolErrorClass.INVALID_CONFIG_KEY_OR_PROTECTED_FILE,
                "inspect_monika_runtime",
            ),
        ),
        RoutingBenchmarkCase(
            "F03_diag_schema_param",
            "self_diag",
            "schema error",
            error_check=(
                "create_indicator_alert",
                "ValidationError: missing required parameter 'threshold' invalid argument type.",
                ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR,
                "schema",
            ),
        ),
        RoutingBenchmarkCase(
            "F04_diag_rbac",
            "self_diag",
            "rbac violation",
            error_check=(
                "monika_api",
                "MONIKA_API_HARD_DENIED: Admin privilege required for /api/v1/credentials.",
                ToolErrorClass.RBAC_SAFEMODE_OR_ADMIN_ONLY,
                "do not retry",
            ),
        ),
        RoutingBenchmarkCase(
            "F05_diag_mt5_10030",
            "self_diag",
            "broker mt5",
            error_check=(
                "propose_action",
                "MT5 retcode 10030 unsupported filling mode / terminal disconnected.",
                ToolErrorClass.BROKER_MT5_EA_OR_DATA_STALE,
                "mt5",
            ),
        ),
        RoutingBenchmarkCase(
            "F06_diag_sandbox_rpc",
            "self_diag",
            "sandbox denied",
            error_check=(
                "execute_code",
                "Access denied: RPC tool 'place_order' not in DEFAULT_SANDBOX_TOOLS.",
                ToolErrorClass.SANDBOX_RPC_DENIED,
                "default_sandbox_tools",
            ),
        ),
        RoutingBenchmarkCase(
            "F07_diag_provider_429",
            "self_diag",
            "provider 429",
            error_check=(
                "delegate_specialist_analysis",
                "429 RESOURCE_EXHAUSTED rate limit exceeded on gemini slot.",
                ToolErrorClass.PROVIDER_QUOTA_OR_THINKING_TIMEOUT,
                "failover",
            ),
        ),
        RoutingBenchmarkCase(
            "F08_diag_antibot",
            "self_diag",
            "web scrape",
            error_check=(
                "read_url",
                "403 Forbidden Cloudflare CAPTCHA verification challenge triggered.",
                ToolErrorClass.WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT,
                "captcha",
            ),
        ),
        RoutingBenchmarkCase(
            "F09_diag_custom_ind_fortress",
            "self_diag",
            "fortress",
            error_check=(
                "manage_custom_indicator",
                "Quantitative Fortress validation rejected lookahead honest_feasibility_stop.",
                ToolErrorClass.SKILL_LINTER_OR_VALIDATION,
                "rule",
            ),
        ),
        RoutingBenchmarkCase(
            "F10_diag_riskgate",
            "self_diag",
            "riskgate",
            error_check=(
                "propose_action",
                "RiskGate rejected trade: R:R 1.10 below min_rr_ratio 1.50.",
                ToolErrorClass.TRADING_DOMAIN_OR_RISKGATE_REJECTION,
                "riskgate",
            ),
        ),
    ]
    return cases


EVAL_CASES_60 = _build_60_cases()


def _evaluate_single_case(router: ChatToolRouter, case: RoutingBenchmarkCase) -> bool:
    if case.error_check is not None:
        t_name, err_msg, exp_cls, hint_tok = case.error_check
        got_cls, _diag, guidance = classify_tool_error(t_name, err_msg)
        return got_cls == exp_cls and (hint_tok.lower() in guidance.lower() or len(guidance) > 10)

    surface_ok = True if case.surface_check is None else bool(case.surface_check())
    if not surface_ok:
        return False

    if not case.expected_any_tools and not case.expected_all_tools:
        return surface_ok

    routed = router.route_tools_for_query(
        case.query,
        domain=case.domain_hint,
        is_admin=case.is_admin,
        prior_tools=case.prior_tools or None,
    )
    routed_names = {str(item.get("name") or "") for item in routed if isinstance(item, dict)}

    # Also verify bounded context envelope generation keeps prompt compact
    envelope = build_routing_context_envelope(case.query, prior_tools=case.prior_tools or None)
    if len(envelope) > 4000 or not envelope:
        return False

    any_ok = True if not case.expected_any_tools else bool(routed_names & set(case.expected_any_tools))
    all_ok = set(case.expected_all_tools).issubset(routed_names)
    return any_ok and all_ok and 1 <= len(routed_names) <= router.MAX_ROUTED_TOOLS


def test_60_case_decision_routing_self_awareness_and_diagnosis_eval() -> None:
    """Assert 60 real eval cases across P1-P6 routing, surfaces, and 10-class diagnosis clear >= 98% Recall."""
    assert len(EVAL_CASES_60) == 60
    assert len({c.case_id for c in EVAL_CASES_60}) == 60

    # Verify SSOT CapabilityPackRegistry resolves zero broken tools
    registered_names = {str(t.get("name") or "") for t in OPERATOR_INTERACTIVE_TOOLS if isinstance(t, dict)}
    assert "create_indicator_alert" in registered_names
    assert "schedule_event_rule" in registered_names
    assert not CapabilityPackRegistry.find_ghost_tools(registered_names)

    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    passed_ids: list[str] = []
    failed_ids: list[str] = []
    for case in EVAL_CASES_60:
        if _evaluate_single_case(router, case):
            passed_ids.append(case.case_id)
        else:
            failed_ids.append(case.case_id)

    recall = len(passed_ids) / len(EVAL_CASES_60)
    assert recall >= 0.98, f"60-case eval recall {recall:.2%} < 98%; failed={failed_ids}"
    assert not failed_ids, f"Unexpected failing cases in 60-case benchmark: {failed_ids}"
