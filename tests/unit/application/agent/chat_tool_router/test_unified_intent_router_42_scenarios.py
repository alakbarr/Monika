"""Comprehensive 42-scenario regression & fusion suite for unified Decision-Model chat intent routing."""

from __future__ import annotations

from typing import Any, Dict, List, Set
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat_intent_fusion import (
    extract_interleaved_entity_anchors,
    fuse_intent_and_semantic_tools,
    strip_internal_routing_wrappers,
)
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.analysis.tools.tools_definitions import OPERATOR_INTERACTIVE_TOOLS
from monika.core.primitives.decision_primitives import build_telegram_intent_questions


def _tool_names(schemas: List[Dict[str, Any]]) -> Set[str]:
    names: Set[str] = set()
    for s in schemas:
        if "name" in s:
            names.add(str(s["name"]))
        elif "function" in s and isinstance(s["function"], dict) and "name" in s["function"]:
            names.add(str(s["function"]["name"]))
    return names


@pytest.fixture(scope="module")
def router() -> ChatToolRouter:
    return ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)


SCENARIO_EXPECTATIONS: List[tuple[str, str, Set[str], Set[str]]] = [
    (
        "S00_brief_update_time",
        "Kapan brief fundamental terakhir kali update?",
        {"get_fundamental_brief"},
        {"query_database_sql", "read_database_records"},
    ),
    ("S01_market_condition", "Bagaimana kondisi pasar hari ini?", {"get_fundamental_brief"}, {"query_database_sql"}),
    ("S02_latest_brief", "Bagaimana brief fundamental terakhir?", {"get_fundamental_brief"}, {"query_database_sql"}),
    (
        "S03_best_trade_opps",
        "Apa saja prediksi atau peluang trade terbaik yang ada saat ini?",
        {"get_asset_analysis", "trigger_market_scan"},
        set(),
    ),
    ("S04_running_positions", "Apa ada posisi yang sedang running?", {"get_open_positions"}, set()),
    (
        "S05_pnl_multi_horizon",
        "Berapa PnL hari ini/minggu ini/bulan ini?",
        {"get_pnl_summary", "get_trade_history", "get_account_info"},
        set(),
    ),
    (
        "S06_losing_trades_week",
        "Selama seminggu ini, trade apa saja yang rugi?",
        {"get_pnl_summary", "get_trade_history"},
        set(),
    ),
    (
        "S07_losing_root_cause",
        "Analisis penyebab semua trade yang rugi selama seminggu ini.",
        {"get_trade_history", "search_historical_memories", "get_pnl_summary"},
        set(),
    ),
    (
        "S08_xauusd_analysis",
        "Analisis XAUUSD sekarang. Apakah ada peluang yang bagus?",
        {"get_asset_analysis", "get_smc_zones", "get_technical_indicators"},
        set(),
    ),
    (
        "S09_hormuz_news_db",
        'Aku mendengar ada berita "AS dan Iran Sepakat Menghentikan Serangan dan Membuka Selat Hormuz". Apakah di database berita sudah ada itu sehingga dalam analisis selanjutnya hal tersebut sudah diperhitungkan?',
        {"get_news_items", "get_news_digest"},
        {"query_database_sql"},
    ),
    (
        "S10_nfp_prediction",
        "Bagaimana prediksi pergerakan dollar setelah NFP nanti? Bagaimana prediksi terbaikmu terhadap hasil NFP nanti? Apakah NFP lebih berpeluang melebihi ekspektasi atau di bawahnya?",
        {"get_economic_calendar", "get_dxy"},
        set(),
    ),
    (
        "S11_eurusd_tech",
        "Tolong cek analisa teknikal EURUSD H4 dan M15, ada setup buy?",
        {"get_asset_analysis", "get_technical_indicators", "get_smc_zones"},
        set(),
    ),
    ("S12_btcusd_chart", "Gambari chart BTCUSD H1 lengkap dengan EMA 200 dan RSI dong", {"get_chart"}, set()),
    (
        "S13_risk_limits",
        "Cek apakah batas drawdown dan sisa risk state masih aman buat entry baru",
        {"get_risk_state", "get_account_info"},
        set(),
    ),
    (
        "S14_news_impact",
        "Apa dampak berita The Fed dan CPI semalam ke USDJPY?",
        {"get_fedwatch_probabilities", "get_economic_calendar", "get_news_items"},
        set(),
    ),
    (
        "S15_calendar_today",
        "Jadwal kalender ekonomi high impact hari ini jam berapa saja?",
        {"get_economic_calendar"},
        set(),
    ),
    (
        "S16_strategy_perf",
        "Berapa win rate dan profit factor statistik trading per pair bulan ini?",
        {"get_paper_trading_performance", "run_analytical_query", "query_signal_performance"},
        set(),
    ),
    (
        "S17_memory_lesson",
        "Kenapa kita kena SL terus di XAUUSD dan pelajaran historical memory apa yang tercatat?",
        {"search_historical_memories", "get_trade_details", "get_trade_history"},
        set(),
    ),
    (
        "S18_active_plans",
        "Pending order dan active triggers mana saja yang masih aktif sekarang?",
        {"get_active_triggers", "get_pending_orders"},
        set(),
    ),
    (
        "S19_institutional_cot",
        "Bagaimana data COT Report institusional untuk Gold dan EUR minggu ini?",
        {"get_cot_report"},
        set(),
    ),
    (
        "S20_crypto_context",
        "Cek harga BTCUSD dan sentiment fear greed pasar hari ini",
        {"get_fear_greed_index", "get_market_quote", "get_price_history"},
        set(),
    ),
    (
        "S21_sentiment_index",
        "Apa Fear & Greed Index dan sentiment retail saat ini?",
        {"get_fear_greed_index", "get_retail_sentiment", "get_fxssi_sentiment"},
        set(),
    ),
    (
        "S22_macro_rates",
        "Bagaimana arah DXY, Treasury Yield obligasi, dan suku bunga bank sentral terbaru?",
        {"get_dxy", "get_treasury_yields", "get_interest_rates", "get_central_bank_expectations"},
        set(),
    ),
    (
        "S23_correlation",
        "Apakah korelasi XAUUSD dan EURUSD saat ini tinggi untuk eksposur portfolio?",
        {"get_market_correlations"},
        set(),
    ),
    (
        "S24_system_health",
        "Cek status sistem, apakah layanan sehat, dan token usage cost hari ini?",
        {"get_system_health", "get_token_usage_and_costs"},
        set(),
    ),
    (
        "S25_trigger_scan",
        "Tolong scan peluang terbaik setup hari ini di semua pair utama",
        {"trigger_market_scan", "get_asset_analysis"},
        set(),
    ),
    (
        "S26_web_research",
        "Cari web berita terbaru dari Reuters tentang tarif dagang AS hari ini",
        {"web_search", "get_news_items"},
        set(),
    ),
    (
        "S27_mtf_candles",
        "Ambil data candle OHLCV GBPUSD H1 50 bar terakhir",
        {"get_price_history", "get_technical_indicators"},
        set(),
    ),
    ("S28_greeting_halo", "Halo pagi Monika!", set(), {"query_database_sql", "close_positions_batch"}),
    ("S29_thanks", "Terima kasih ya penjelasannya sangat jelas", set(), {"query_database_sql"}),
    (
        "S30_sql_schema",
        "Inspect database schema dan jalankan query sql table asset_analyses terbaru",
        {"inspect_database_schema", "query_database_sql"},
        set(),
    ),
    (
        "S31_session_plan_poison",
        "[SESSION PLAN]\nGoal: \nTasks:\n- pending: update\n---\n\n<volatile_overlay>internal</volatile_overlay>\nKapan brief fundamental terakhir kali update?",
        {"get_fundamental_brief"},
        {"query_database_sql"},
    ),
    (
        "S32_spread_broker",
        "Berapa spread dan biaya broker swap komisi hari ini untuk XAUUSD?",
        {"get_spread_snapshot", "get_broker_expenses_summary"},
        set(),
    ),
    (
        "S33_backtest_mc",
        "Jalankan backtest strategi dan simulasi monte carlo atau edge tracker",
        {"run_strategy_backtest", "run_monte_carlo_simulation", "get_edge_tracker_status"},
        set(),
    ),
    (
        "S34_usoil_eia",
        "Bagaimana stok minyak EIA dan berita geopolitik Timur Tengah untuk USOIL hari ini?",
        {"get_eia_oil_inventory", "get_news_items"},
        set(),
    ),
    (
        "S35_gbpjpy_volatility",
        "Berapa ATR dan level SMC zone GBPJPY serta sizing lot dengan stop loss 30 pips?",
        {"calculate_position_size", "get_atr", "get_smc_zones"},
        set(),
    ),
    ("S36_drawdown_check", "Berapa sisa margin, balance, equity, dan akun sekarang?", {"get_account_info"}, set()),
    (
        "S37_calibration_edge",
        "Bagaimana status calibration dan edge tracker alpha decay sekarang?",
        {"get_calibration_status", "get_edge_tracker_status"},
        set(),
    ),
    (
        "S38_combined_pnl_pos",
        "Ada posisi terbuka dan berapa profit/loss hari ini?",
        {"get_open_positions", "get_pnl_summary"},
        set(),
    ),
    (
        "S39_close_position_req",
        "Tutup posisi XAUUSD yang sedang floating profit sekarang",
        {"get_open_positions", "propose_action", "close_positions_batch"},
        set(),
    ),
    (
        "S40_fomc_yields",
        "Menjelang FOMC malam ini, cek kalender ekonomi, fedwatch, dan yield treasury AS",
        {"get_economic_calendar", "get_fedwatch_probabilities", "get_treasury_yields"},
        set(),
    ),
    (
        "S41_price_alert",
        "Pasang alert dan ingatkan aku jika XAUUSD menyentuh 2650",
        {"create_price_alert", "propose_action"},
        set(),
    ),
]


def test_telegram_intent_questions_structure() -> None:
    """build_telegram_intent_questions returns 10-way intent + 11 cap_* capability Noul probes."""
    questions = build_telegram_intent_questions()
    keys = list(questions.keys())
    assert keys[:4] == ["intent", "model_tier", "is_urgent", "requires_confirmation"]
    assert len(questions["intent"].criteria) == 10
    cap_keys = [k for k in keys if k.startswith("cap_")]
    assert len(cap_keys) == 11


def test_strip_internal_routing_wrappers_removes_poison_keeps_user_text() -> None:
    wrapped = (
        "[SESSION PLAN]\nGoal: \nTasks:\n- update check\n---\n\n"
        "<volatile_overlay>internal only</volatile_overlay>\n"
        "Kapan brief fundamental terakhir kali update?"
    )
    cleaned = strip_internal_routing_wrappers(wrapped)
    assert cleaned == "Kapan brief fundamental terakhir kali update?"


@pytest.mark.parametrize(("scenario_id", "query", "expected_any", "forbidden"), SCENARIO_EXPECTATIONS)
def test_42_scenarios_offline_hybrid_router(
    router: ChatToolRouter, scenario_id: str, query: str, expected_any: Set[str], forbidden: Set[str]
) -> None:
    """All 42 Telegram user queries receive relevant tools cleanly even when Decision Model is offline."""
    tools = router.route_tools_for_query(query)
    names = _tool_names(tools)
    if expected_any:
        assert names & expected_any, f"{scenario_id} missing {expected_any}; got {sorted(names)}"
    if forbidden:
        assert not (names & forbidden), f"{scenario_id} leaked forbidden {names & forbidden}"


@pytest.mark.parametrize(
    ("query", "intent", "caps", "expected_tools"),
    [
        (
            "Kapan brief fundamental terakhir kali update?",
            "macro_outlook",
            {"cap_fundamental_brief": {"true": 0.92}},
            {"get_fundamental_brief"},
        ),
        (
            "Aku mendengar berita Hormuz apakah sudah di database berita?",
            "news_verification",
            {"cap_news_intel": {"true": 0.91}},
            {"get_news_items", "get_news_digest"},
        ),
        (
            "Berapa PnL minggu ini dan trade rugi?",
            "portfolio_pnl",
            {"cap_portfolio_trades": {"true": 0.88}},
            {"get_pnl_summary", "get_open_positions"},
        ),
        (
            "Analisis XAUUSD sekarang",
            "opportunity_analysis",
            {"cap_technical_opportunity": {"true": 0.95}},
            {"get_asset_analysis", "get_smc_zones"},
        ),
        (
            "Bagaimana prediksi dollar dan NFP nanti?",
            "macro_outlook",
            {"cap_calendar_macro_data": {"true": 0.90}},
            {"get_economic_calendar", "get_dxy"},
        ),
    ],
)
def test_decision_model_signal_fusion_and_blocklist(
    router: ChatToolRouter, query: str, intent: str, caps: Dict[str, Any], expected_tools: Set[str]
) -> None:
    """Decision-Model intent + capability probabilities fuse with entity anchors cleanly."""
    decision_signals: Dict[str, Any] = {"intent": intent, "_probabilities": caps}
    fused = fuse_intent_and_semantic_tools(router, query, intent_signals=decision_signals)
    assert fused is not None
    fused_names = _tool_names(fused)
    assert expected_tools <= fused_names
    assert "query_database_sql" not in fused_names

    routed_tools = router.route_tools_for_query(query, intent_signals=decision_signals)
    assert expected_tools <= _tool_names(routed_tools)


def test_chat_intent_fusion_and_entity_anchor_edge_branches() -> None:
    """Cover YES fallback without _probabilities, raw_sql gate, semantic blocklist/insert, and empty fallbacks."""
    r = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)

    # raw_database_sql suppressed unless explicit DB pattern or cap_raw_sql_admin >= 0.75
    assert (
        fuse_intent_and_semantic_tools(
            r,
            "halo semua",
            intent_signals={"intent": "raw_database_sql", "_probabilities": {"cap_raw_sql_admin": {"true": 0.2}}},
        )
        is None
    )

    # YES boolean capability without _probabilities triggers 0.75 fallback
    selected_yes = fuse_intent_and_semantic_tools(
        r,
        "cek sistem dan biaya token",
        intent_signals={"intent": "system_ops", "cap_system_ops": "YES"},
    )
    assert selected_yes is not None and "get_system_health" in _tool_names(selected_yes)

    # token before status reverses insertion order inside sys_b
    anchors_tok_first = extract_interleaved_entity_anchors(
        "Cek biaya token usage dan status sistem server, timesfm kuantil, serta macro outlook"
    )
    assert anchors_tok_first.index("get_token_usage_and_costs") < anchors_tok_first.index("get_system_health")
    assert "get_timesfm_forecast" in anchors_tok_first

    # Tiny router where _get_tools_by_names filters nonexistent tools -> returns None
    r_tiny = ChatToolRouter([{"name": "unrelated_zzz", "description": "unrelated"}])
    assert (
        fuse_intent_and_semantic_tools(
            r_tiny,
            "analisis brief fundamental",
            intent_signals={"intent": "macro_outlook"},
        )
        is None
    )


def test_coordinator_skips_empty_session_plan() -> None:
    """Empty SessionPlan must NOT inject '[SESSION PLAN]'; populated plan still injects."""
    from monika.application.planning.session_plan import SessionPlan

    SessionPlan._store.pop("test_empty_plan_s1", None)
    SessionPlan._store.pop("test_active_plan_s2", None)
    coordinator = ChatAgent.__new__(ChatAgent)

    out_empty = coordinator._augment_with_session_plan("test_empty_plan_s1", "Kapan brief fundamental update?")
    assert out_empty == "Kapan brief fundamental update?"

    plan = SessionPlan.get_or_create("test_active_plan_s2", goal="Audit XAUUSD H4 and fundamental drivers")
    plan.add_task("Inspect H4 liquidity")
    out_active = coordinator._augment_with_session_plan("test_active_plan_s2", "Lanjutkan pengecekan")
    assert "[SESSION PLAN]" in out_active
    assert "Audit XAUUSD H4" in out_active

    SessionPlan.get_or_create("test_empty_plan_s1").clear()
    plan.clear()


@pytest.mark.asyncio
async def test_invoke_decision_intent_classifier_sync_and_async_and_cache() -> None:
    coordinator = ChatAgent.__new__(ChatAgent)
    coordinator._last_intent_decision = None

    sync_client = MagicMock()
    sync_client.classify_json = MagicMock(return_value={"intent": "opportunity_analysis"})
    coordinator._client_intent = sync_client
    coordinator._client_lite = None
    res1 = await coordinator._invoke_decision_intent_classifier("[SESSION PLAN]\nGoal: x\n---\nAnalisis XAUUSD")
    assert res1 == {"intent": "opportunity_analysis"}
    cached = await coordinator._ensure_intent_signals("[SESSION PLAN]\nGoal: x\n---\nAnalisis XAUUSD")
    assert cached == res1
    assert sync_client.classify_json.call_count == 1

    # Non-dict return returns None
    sync_client.classify_json.return_value = "invalid"
    assert await coordinator._invoke_decision_intent_classifier("other msg") is None

    # Empty message after wrapper strip -> None; classifier error handled gracefully
    assert await coordinator._ensure_intent_signals("[SESSION PLAN]\nGoal: x\n---\n   ") is None
    sync_client.classify_json.side_effect = RuntimeError("classifier down")
    assert await coordinator._ensure_intent_signals("kapan brief fundamental update?") is None


def test_remaining_router_and_fusion_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Close remaining branches in chat_intent_fusion, chat_tool_router, and chat_tool_domain_router."""
    r = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)

    # 1. chat_intent_fusion entity anchors & fusion branches
    assert "trigger_market_scan" in extract_interleaved_entity_anchors("Apa peluang terbaik scan hari ini?")
    assert "get_asset_analysis" in extract_interleaved_entity_anchors("Bagaimana peluang XAUUSD?")

    anchors = extract_interleaved_entity_anchors(
        "Catat intel berita bahwa OPEC pangkas produksi; "
        "Cek sisa risk state dan drawdown aman buat entry; "
        "Jalankan backtest dan monte carlo; "
        "Pasang alert XAUUSD 2650; "
        "Tutup posisi XAUUSD; "
        "Hitung ukuran posisi sizing lot dan stop loss; "
        "Cek kondisi server"
    )
    for expected in (
        "save_market_intelligence",
        "get_risk_state",
        "run_strategy_backtest",
        "create_price_alert",
        "close_positions_batch",
        "calculate_position_size",
        "get_system_health",
    ):
        assert expected in anchors

    # Unknown intent skips INTENT_PRIMARY_TOOLS; cap_raw_sql_admin has 3 items so depth=3 exits cleanly
    fused_cap = fuse_intent_and_semantic_tools(
        r,
        "query sql data",
        intent_signals={"intent": "unknown_intent", "_probabilities": {"cap_raw_sql_admin": {"true": 0.90}}},
    )
    assert fused_cap is not None and "query_database_sql" in _tool_names(fused_cap)

    # _get_tools_by_names returning [] hits final `if not selected: return None`
    monkeypatch.setattr(r, "_get_tools_by_names", lambda _names: [])
    assert (
        fuse_intent_and_semantic_tools(r, "analisis brief fundamental", intent_signals={"intent": "macro_outlook"})
        is None
    )
    monkeypatch.undo()

    # 2. chat_tool_router edge branches: empty after wrapper strip, slash/greeting bypass, adaptive_cap <= target_cap
    assert (
        r._route_tools_core("[SESSION PLAN]\nGoal: empty\n---\n<volatile_overlay>x</volatile_overlay>") == r.all_tools
    )
    greet_tools = r.route_tools_for_query("halo pagi!", intent_signals={"intent": "macro_outlook"})
    assert greet_tools == []  # greeting bypasses fusion and returns empty tool list

    r_tiny = ChatToolRouter([{"name": "unrelated_alpha", "description": "zzz"}])
    assert (
        r_tiny.route_tools_for_query("cek sesuatu dong", intent_signals={"intent": "macro_outlook"}) == r_tiny.all_tools
    )

    # Compact model budget & max_tools where len(selected) <= target_cap (branch 193->195)
    assert len(r_tiny.route_tools_for_query("unrelated_alpha", max_tools=6)) == 1

    # 3. POWER_TOOL_PATTERNS in chat_tool_domain_router (with & without symbol/portfolio + empty power catalog)
    assert r._dispatcher.route_special_intents("cari obrolan kemarin kita bahas XAUUSD") is not None
    assert r._dispatcher.route_special_intents("cari obrolan sebelumnya") is not None
    assert r_tiny._dispatcher.route_special_intents("cari obrolan sebelumnya") is None
