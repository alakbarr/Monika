"""Unit and regression tests for Phase 1: grounding provenance, symbol coverage, unified streaming, Gemini protocol, and compact indicators."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.chat._coordinator_response_verifier import (
    _reply_makes_unfounded_market_driver_claim,
    _reply_makes_unfounded_price_claim,
    try_intercept_trading_command,
    verify_and_finalize_chat_response,
)
from monika.application.agent.harness._grounding_provenance import (
    audit_grounding_and_coverage,
    extract_claimed_prices,
    extract_requested_symbols,
    extract_tool_evidence,
    is_fail_closed_unavailability_reply,
)
from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate
from monika.application.agent.harness.general_tool_pruner import GeneralToolPruner
from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.tools.handlers.market_data_handlers.technicals import (
    _compact_indicator_snapshot,
    handle_get_technical_indicators,
)
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.gemini.request_builder import messages_to_gemini_contents


def test_grounding_provenance_detects_4_digit_fabricated_xauusd_price_without_tools() -> None:
    """Reproduces the 2026-12-01 Turn 2 & Turn 4 hallucination ($2,645-$2,650 with 0 tools)."""
    verdict = audit_grounding_and_coverage(
        user_query="bagaimana dengan xauusd ?",
        reply_text=(
            "Kutipan Harga Terkini XAUUSD bergerak di kisaran 2645.00 - 2650.00 USD. "
            "Level invalidasi di atas 2668.50. Ini adalah analisis taktis."
        ),
        tool_calls_made=0,
        tool_evidence=[],
    )
    assert verdict.passed is False
    assert verdict.reason == "ungrounded_price_claim_without_tools"
    assert (
        _reply_makes_unfounded_price_claim(
            "Harga Terkini XAUUSD bergerak di kisaran 2645.00 - 2650.00 adalah netral-bearish.",
            tool_calls_made=0,
        )
        is True
    )


def test_grounding_provenance_detects_spot_and_target_deviation_vs_live_tool_quote() -> None:
    """Rejects fabricated 2645 when live tool returned 3639.84, accepts grounded 3639.90."""
    evidence = [{"tool": "get_market_quote", "symbols": ["XAUUSD"], "prices": [3639.84, 3640.02]}]

    bad_spot = audit_grounding_and_coverage(
        user_query="bagaimana xauusd?",
        reply_text="XAUUSD saat ini diperdagangkan di 2648.00.",
        tool_calls_made=1,
        tool_evidence=evidence,
    )
    assert bad_spot.passed is False
    assert bad_spot.reason.startswith("numeric_provenance_mismatch:spot=")

    bad_target = audit_grounding_and_coverage(
        user_query="bagaimana xauusd?",
        reply_text="XAUUSD spot di 3639.90 dengan invalidation di 2668.50.",
        tool_calls_made=1,
        tool_evidence=evidence,
    )
    assert bad_target.passed is False
    assert bad_target.reason.startswith("numeric_provenance_mismatch:target=")

    good = audit_grounding_and_coverage(
        user_query="bagaimana xauusd?",
        reply_text="XAUUSD saat ini di 3639.90 (RSI 61.36, ATR 14 = 49.24, RRR 1:2.5, SL di 3580.00, TP di 3720.00, 0.05 lot).",
        tool_calls_made=1,
        tool_evidence=evidence,
    )
    assert good.passed is True


def test_grounding_provenance_enforces_requested_symbol_coverage_and_pronoun_carryover() -> None:
    """Reproduces Turn 3 bug where XAUUSD was dropped and only US500 was discussed."""
    verdict = audit_grounding_and_coverage(
        user_query="maksudku prediksi untuk xauusd !",
        reply_text="Ringkasan posisi US500 BUY 0.05 lots @ 7367.31, EMA 20 di 7302.55.",
        tool_calls_made=2,
        tool_evidence=[{"tool": "get_market_quote", "symbols": ["XAUUSD"], "prices": [3639.78]}],
    )
    assert verdict.passed is False
    assert verdict.missing_symbols == ("XAUUSD",)

    # Colloquial aliases + indices + pronoun follow-up
    assert extract_requested_symbols("analisis US500 dan emas dong") == ["US500", "XAUUSD"]
    assert extract_requested_symbols(
        "kalau yang tadi gimana?",
        prior_messages=[{"role": "user", "content": "cek XAUUSD sekarang"}],
    ) == ["XAUUSD"]
    assert extract_requested_symbols("cek EURJPY", extra_symbols=["EUR/JPY"]) == ["EURJPY"]
    assert extract_requested_symbols("") == []


def test_grounding_provenance_extract_tool_evidence_and_claimed_prices_filters() -> None:
    """Extracts OpenAI + Anthropic tool evidence, skips errors, and ignores years/ports/indicators/ratios."""
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "tc_1", "function": {"name": "get_market_quote", "arguments": '{"symbol":"XAUUSD"}'}},
                {"id": "tc_bad", "function": {"name": "get_market_quote", "arguments": "{bad_json"}},
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "tc_1",
            "content": json.dumps({"bid": 3639.84, "ask": 3640.02, "nested": [{"price": 3639.9}]}),
        },
        {"role": "tool", "tool_call_id": "tc_bad", "content": json.dumps({"error": "broker offline"})},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "tu_2", "name": "get_open_positions", "input": {"symbol": "US500"}}],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "tu_2",
                    "content": json.dumps([{"symbol": "US500", "entry_price": 7367.31}]),
                },
                {"type": "tool_result", "tool_use_id": "tu_3", "content": "not json"},
            ],
        },
    ]
    ev = extract_tool_evidence(messages)
    assert len(ev) == 2
    assert ev[0]["tool"] == "get_market_quote"
    assert 3639.84 in ev[0]["prices"]
    assert "US500" in ev[1]["symbols"]

    claims = extract_claimed_prices(
        "Tahun 2026 di port 8000, RSI 61.36, ratio 1:2.5, 12%, 0.05 lot, 500, harga 3639.90 dan SL 3580.00."
    )
    values = [v for v, _ in claims]
    assert 3639.90 in values
    assert 3580.00 in values
    assert 2026.0 not in values
    assert 8000.0 not in values
    assert 61.36 not in values
    assert 2.5 not in values

    assert is_fail_closed_unavailability_reply("Data live tidak tersedia saat ini.") is True
    assert (
        audit_grounding_and_coverage(
            user_query="harga xauusd?",
            reply_text="Data live tidak tersedia saat ini.",
            tool_calls_made=0,
            tool_evidence=[],
        ).passed
        is True
    )
    assert (
        audit_grounding_and_coverage(user_query="hi", reply_text="   ", tool_calls_made=0, tool_evidence=[]).passed
        is True
    )


def test_anti_slop_gate_never_forces_numbers_at_zero_tools_or_unavailability() -> None:
    """Prevents AntiSlopQualityGate from pressuring zero-tool turns into fabricating numbers."""
    long_prose = (
        "Untuk analisis XAUUSD saya perlu memeriksa data harga terkini terlebih dahulu sebelum memberikan rekomendasi buy "
        "atau sell agar setiap keputusan tetap berdasarkan kondisi pasar nyata yang terverifikasi di sistem dan tidak "
        "menggunakan angka perkiraan dari memori."
    )
    verdict_zero = AntiSlopQualityGate.evaluate(
        long_prose,
        stage_name="tier_lite_trading",
        require_quantitative_grounding=True,
        tool_calls_made=0,
    )
    assert verdict_zero.passed is True

    unavail_prose = (
        "Data live tidak tersedia saat ini dari broker MT5, sehingga saya tidak dapat memberikan sinyal buy atau sell "
        "atau angka level harga spesifik hingga koneksi data pasar pulih kembali secara normal."
    )
    verdict_unavail = AntiSlopQualityGate.evaluate(
        unavail_prose,
        stage_name="tier_lite_trading",
        require_quantitative_grounding=True,
        tool_calls_made=1,
    )
    assert verdict_unavail.passed is True


@pytest.mark.asyncio
async def test_turn_stop_auditor_inner_grounding_guard_retries_then_fails_closed() -> None:
    """UnifiedAgentLoop inner grounding guard catches fabricated price on STANDARD tier and fails closed after 1 retry."""
    client = MagicMock()
    client.provider_name = "gemini"
    client.model_name = "gemini-3.5-flash-lite"
    # Turn 1: fabricated 2645 with 0 tools -> retried; Turn 2: still fabricated -> fails closed!
    client.run_tool_agent = AsyncMock(
        side_effect=[
            MockResponse(
                content=[MockBlock("text", text="Harga terkini XAUUSD di 2645.00 - 2650.00.")], stop_reason="end_turn"
            ),
            MockResponse(content=[MockBlock("text", text="Harga XAUUSD masih di 2648.00.")], stop_reason="end_turn"),
        ]
    )
    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"bid": 3639.84, "ask": 3640.02})

    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        settings={"trading": {"symbols": ["XAUUSD"]}},
        domain_profile="trading",
        task_role="chat_telegram",
        max_tool_turns=5,
        guard_context={"interactive_chat": True},
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="You are Monika.",
        messages=[{"role": "user", "content": "bagaimana dengan xauusd?"}],
        tools=[
            {
                "name": "get_market_quote",
                "description": "Get live quote",
                "input_schema": {"type": "object", "properties": {}},
            }
        ],
        stage_name="tier_lite_trading",
    )
    assert res.success is True
    assert "2645" not in res.final_text
    assert "2648" not in res.final_text
    assert is_fail_closed_unavailability_reply(res.final_text) is True


def test_gemini_request_builder_omits_thought_signature_on_function_response() -> None:
    """thoughtSignature must only appear on model functionCall, never on user functionResponse."""
    genuine_sig = "sig_native_gemini_1234567890"
    messages = [
        {"role": "user", "content": "cek XAUUSD"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": genuine_sig, "name": "get_market_quote", "input": {"symbol": "XAUUSD"}}
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": genuine_sig, "content": '{"bid": 3639.84}'}],
        },
    ]
    contents = messages_to_gemini_contents(messages, dynamic_note="")
    fc_parts = [p for c in contents for p in c["parts"] if "functionCall" in p]
    fr_parts = [p for c in contents for p in c["parts"] if "functionResponse" in p]
    assert len(fc_parts) == 1
    assert fc_parts[0].get("thoughtSignature") == genuine_sig
    assert len(fr_parts) == 1
    assert "thoughtSignature" not in fr_parts[0]


@pytest.mark.asyncio
async def test_compact_technical_indicators_and_priority_json_pruner() -> None:
    """Compact indicators strip 15-bar series while preserving nested scalar keys; pruner preserves critical keys."""
    raw_snap = {
        "EMA_20": {"value": 3620.5, "prev": 3618.0, "delta": 2.5, "direction": "rising", "series": list(range(15))},
        "ATR_14": {"value": 42.1, "series": list(range(15))},
        "close": 3639.84,
    }
    compacted = _compact_indicator_snapshot(raw_snap)
    assert compacted["EMA_20"]["value"] == 3620.5
    assert "series" not in compacted["EMA_20"]
    assert compacted["close"] == 3639.84

    big_payload = {f"noise_{i}": "x" * 300 for i in range(12)}
    big_payload.update(
        {
            "symbol": "XAUUSD",
            "bid": 3639.84,
            "ask": 3640.02,
            "indicators": {"EMA_20": {"value": 3620.5, "series": list(range(20))}},
        }
    )
    pruned = json.loads(GeneralToolPruner.prune_json(big_payload, max_chars=900, tool_name="get_technical_indicators"))
    assert pruned["symbol"] == "XAUUSD"
    assert pruned["bid"] == 3639.84


@pytest.mark.asyncio
async def test_try_intercept_does_not_hijack_hybrid_or_non_trading_prompts() -> None:
    """Hybrid DOCX/Obsidian/PDF-resume prompts stay in ChatAgent instead of hijacking into SystemAgentLoop or pause/resume."""
    agent = SimpleNamespace(settings={"trading": {"symbols": ["XAUUSD", "US500"]}}, _create_pending_action=MagicMock())
    assert (
        await try_intercept_trading_command(
            agent, "buatkan laporan analisa XAUUSD dalam format DOCX", None, None, MagicMock()
        )
        is None
    )
    assert (
        await try_intercept_trading_command(
            agent, "bandingkan catatan Obsidian dengan posisi XAUUSD", None, None, MagicMock()
        )
        is None
    )
    assert (
        await try_intercept_trading_command(
            agent, "tolong review resume PDF ini dan buat fungsi pause di python", None, None, MagicMock()
        )
        is None
    )
    assert (
        _reply_makes_unfounded_market_driver_claim(
            "kenapa XAUUSD naik hari ini?", "Ini adalah rally akibat berita CPI hari ini.", 0
        )
        is True
    )


def test_grounding_provenance_edge_branches_for_full_coverage() -> None:
    """Exercises remaining edge branches in _grounding_provenance to guarantee 100% branch coverage."""
    # Short extra symbol skipped, non-user / non-str / no-symbol prior messages skipped
    assert (
        extract_requested_symbols(
            "kalau yang tadi?",
            prior_messages=[
                {"role": "assistant", "content": "XAUUSD"},
                {"role": "user", "content": [{"type": "text", "text": "skip"}]},
                {"role": "user", "content": "halo saja"},
            ],
            extra_symbols=["X", "ABCDE"],
        )
        == []
    )

    # Deep nested payload (>4 depth), non-dict tool_calls, dict args without tc_id, non-tool_use blocks, scalar JSON, empty payload
    deep: dict = {"a": {"b": {"c": {"d": {"e": {"price": 1234.5}}}}}}
    msgs = [
        {
            "role": "assistant",
            "tool_calls": [
                "not_a_dict",
                {"id": "", "function": {"name": "no_id", "arguments": {"symbol": "XAUUSD"}}},
            ],
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "tool_use", "id": "", "name": "no_id_block", "input": {}},
            ],
        },
        {"role": "tool", "tool_call_id": "t_deep", "content": deep},
        {"role": "tool", "tool_call_id": "t_scalar", "content": "42"},
        {"role": "tool", "tool_call_id": "t_empty", "content": json.dumps({"ok": True})},
        {"role": "tool", "tool_call_id": "t_list_scalars", "content": json.dumps(["x", 1, {"price": 5000.0}])},
        {"role": "user", "content": [{"type": "text", "text": "ignored"}]},
    ]
    ev = extract_tool_evidence(msgs)
    assert any(5000.0 in e["prices"] for e in ev)

    # Empty claimed prices, zero price, ratio 1:2.5, year 2026 vs 4-digit integer price 3640, colloquial reverse match
    assert extract_claimed_prices("") == []
    assert extract_claimed_prices("0.00 dan 1:2.50 dan 1 : 2.50 dan 2026 dan 8000 dan 3640") == [(3640.0, False)]
    # Reverse alias match ("emas" satisfies requested XAUUSD) + fallback when evidence symbol differs or empty prices
    assert (
        audit_grounding_and_coverage(
            user_query="cek XAUUSD",
            reply_text="Harga emas saat ini berada di 3640.00 USD.",
            tool_calls_made=1,
            tool_evidence=[{"tool": "get_market_quote", "symbols": ["OTHER"], "prices": [3640.0]}],
        ).passed
        is True
    )
    assert (
        audit_grounding_and_coverage(
            user_query="cek XAUUSD",
            reply_text="Harga XAUUSD di 3640.00.",
            tool_calls_made=1,
            tool_evidence=[{"tool": "get_market_quote", "symbols": ["XAUUSD"], "prices": []}],
        ).passed
        is True
    )
    assert (
        audit_grounding_and_coverage(
            user_query="cek harga sekarang",
            reply_text="Harga terkini di 3640.00 USD.",
            tool_calls_made=1,
            tool_evidence=[{"tool": "get_market_quote", "symbols": [], "prices": [3640.0]}],
        ).passed
        is True
    )
    assert (
        audit_grounding_and_coverage(
            user_query="halo",
            reply_text="Halo! Ada yang bisa saya bantu hari ini?",
            tool_calls_made=0,
            tool_evidence=[],
        ).passed
        is True
    )
    # Non-price financial metrics (spread, balance, equity, PnL) must NOT trigger spot-price false positives
    assert extract_claimed_prices("XAUUSD spread 0.18, balance: $10,000.00, equity $9,967.50, PnL: -$31.55") == []
    assert (
        audit_grounding_and_coverage(
            user_query="bagaimana dengan xauusd ?",
            reply_text="XAUUSD live bid 3639.84 / ask 3640.02 (spread 0.18), equity $9,967.50.",
            tool_calls_made=1,
            tool_evidence=[{"tool": "get_market_quote", "symbols": ["XAUUSD"], "prices": [3639.84, 3639.93, 3640.02]}],
        ).passed
        is True
    )
    assert extract_requested_symbols(
        "kenapa ga ambil harga terkini ?",
        prior_messages=[{"role": "user", "content": "bagaimana dengan xauusd ?"}],
    ) == ["XAUUSD"]
    # Suppressed/failed tool calls (tool_calls_made > 0 but tool_evidence == []) must still fail grounding
    assert (
        audit_grounding_and_coverage(
            user_query="bagaimana dengan xauusd ?",
            reply_text="XAUUSD saat ini di kisaran 2645.00 - 2650.00.",
            tool_calls_made=2,
            tool_evidence=[],
        ).passed
        is False
    )
    # Multi-turn ToolGuardrailController.reset_interactive_turn clears anti_oscillation while keeping plan_mode
    from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController

    gc = ToolGuardrailController({})
    gc.plan_mode.is_plan_mode = True
    gc.record_tool_call("get_market_quote", {"symbol": "XAUUSD"})
    assert gc.validate_tool_call("get_market_quote", {"symbol": "XAUUSD"}).allowed is True
    gc.record_tool_call("get_market_quote", {"symbol": "XAUUSD"})
    assert gc.validate_tool_call("get_market_quote", {"symbol": "XAUUSD"}).allowed is False
    gc.reset_interactive_turn()
    assert gc.validate_tool_call("get_market_quote", {"symbol": "XAUUSD"}).allowed is True
    assert gc.plan_mode.is_plan_mode is True

    # Markdown-bold indicators, ratios, macro expectations, and scale-coherence on high-priced assets
    assert (
        extract_claimed_prices(
            "**RSI 14**: **58.40**, **ATR 14**: **$24.60**, **Ekspektasi**: **49.20**, R:R >= **1.50** (1.5:1)"
        )
        == []
    )
    assert (
        audit_grounding_and_coverage(
            user_query="maksudku prediksi untuk xauusd !",
            reply_text="XAUUSD live **$3,639.93** (RSI **58.40**, ATR **$24.60**, R:R **1.67**, risk $32.39, TP **$3,690.00**).",
            tool_calls_made=2,
            tool_evidence=[{"tool": "get_market_quote", "symbols": ["XAUUSD"], "prices": [3639.84, 3639.93, 3640.02]}],
        ).passed
        is True
    )
    # Hallucinated XAUUSD 2645.00 AND hallucinated EURUSD 1.1500 must BOTH still be caught
    assert (
        audit_grounding_and_coverage(
            user_query="cek EURUSD",
            reply_text="EURUSD saat ini diperdagangkan di 1.1500.",
            tool_calls_made=1,
            tool_evidence=[{"tool": "get_market_quote", "symbols": ["EURUSD"], "prices": [1.0842]}],
        ).passed
        is False
    )
    # Compound-interest personal-finance math with "saldo akhirnya" must NOT trigger live-price rejection
    assert (
        audit_grounding_and_coverage(
            user_query="Hitung bunga majemuk Rp 15.000.000 selama 12 tahun, berapa saldo akhirnya?",
            reply_text="Saldo akhirnya adalah Rp 41,452,076.62 setelah 12 tahun dengan bunga 8.50% per tahun.",
            tool_calls_made=0,
            tool_evidence=[],
        ).passed
        is True
    )
    # Hybrid coding+trading routes to interactive chat role & retains both read_file and get_market_quote
    from monika.application.agent.chat.prompt_builder import PromptBuilderMixin
    from monika.application.agent.chat_tool_router import ChatToolRouter
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS

    pb = PromptBuilderMixin()
    assert pb._resolve_domain_intent("Cek src/monika/domain/risk/risk_gate.py dan harga XAUUSD") == (
        "coding",
        "chat_telegram",
    )
    assert pb._resolve_domain_intent(
        "Hitung bunga majemuk Rp 15.000.000, berapa saldo akhirnya? Tanpa istilah trading forex."
    ) == ("general", "chat_telegram")
    router = ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
    hybrid_names = {
        t["name"] for t in router.route_tools_for_query("Cek risk_gate.py dan harga XAUUSD", domain="coding")
    }
    assert {"read_file", "get_market_quote"}.issubset(hybrid_names)
    math_names = {
        t["name"]
        for t in router.route_tools_for_query("Hitung bunga majemuk Rp 15.000.000 selama 12 tahun", domain="general")
    }
    assert "execute_code" in math_names
    # Premature-cutoff stub after live tool calls (e.g., "•" or bare header) must trigger retry
    for stub in ("•", "ANALISIS TERKINI XAUUSD"):
        stub_v = audit_grounding_and_coverage(
            user_query="bagaimana dengan xauusd ?",
            reply_text=stub,
            tool_calls_made=3,
            tool_evidence=[{"tool": "get_market_quote", "symbols": ["XAUUSD"], "prices": [3639.93]}],
        )
        assert stub_v.passed is False
        assert stub_v.reason == "truncated_stub_after_tool_calls"
    # Natural Indonesian past-chat phrasing ("obrolan kemarin") must route session_search directly
    search_names = {
        t["name"]
        for t in router.route_tools_for_query(
            "Lalu cari obrolan kemarin tentang breakout sesi London.", domain="general"
        )
    }
    assert "session_search" in search_names


def test_grounding_provenance_sentence_isolation_macro_scalars_and_retest_targets() -> None:
    """Verify sentence-scoped target checks, macro headcount/survey filtering, and real spot/target hallucination catches."""
    from monika.application.agent.harness._grounding_provenance import audit_grounding_and_coverage

    evidence = [
        {
            "tool": "get_market_quote",
            "symbols": ["BTCUSD"],
            "prices": [66120.0],
            "scalars": [],
        },
        {
            "tool": "web_search",
            "symbols": [],
            "prices": [],
            "scalars": [],
        },
    ]

    # Collect macro jobs string via extract_tool_evidence: "76,000 jobs" must NOT verify $75,000 target!
    from monika.application.agent.harness._grounding_provenance import extract_tool_evidence

    extracted_ev = extract_tool_evidence(
        [
            {
                "role": "tool",
                "name": "web_search",
                "content": (
                    '{"answer": "Konsensus ADP menunjukkan 76,000 jobs dan inflasi 3.1%. Spot BTCUSD 66120.", '
                    '"extra_list": ["215,000 claims minggu lalu"]}'
                ),
            },
            {"role": "tool", "name": "t_prev", "content": '{"preview": "val 0.00 and 12.34"}'},
            {"role": "tool", "name": "t_txt", "content": "plain 0.00 end"},
        ],
    )
    ws_scalars = extracted_ev[0]["scalars"]
    assert 66120.0 in ws_scalars
    assert 76000.0 not in ws_scalars
    assert 215000.0 not in ws_scalars

    # 1. Valid BTCUSD live spot 66120 with Indonesian retest/scenario targets + consensus jobs text -> PASSES
    ok_reply = (
        "BTCUSD saat ini berada di 66,120. Konsensus Bloomberg memperkirakan 50,000 unit indeks NFP. "
        "Dalam skenario breakout, harga berpotensi menguji zona 70,000 atau koreksi retest ke 62,000."
    )
    v_ok = audit_grounding_and_coverage(
        user_query="analisis btcusd hari ini",
        reply_text=ok_reply,
        tool_calls_made=2,
        tool_evidence=evidence,
    )
    assert v_ok.passed is True

    # 2. Target keyword ("pullback") in sentence 1 must NOT bleed into sentence 2 fabricated spot ($58,500)
    bleed_reply = (
        "Waspadai skenario pullback jangka pendek pada sesi ini! "
        "BTCUSD saat ini diperdagangkan di $58,500 berdasarkan data terakhir."
    )
    v_bleed = audit_grounding_and_coverage(
        user_query="analisis btcusd",
        reply_text=bleed_reply,
        tool_calls_made=2,
        tool_evidence=evidence,
    )
    assert v_bleed.passed is False
    assert v_bleed.reason.startswith("numeric_provenance_mismatch")

    # 3. Trailing decimal boundary in sentence scanner (e.g., "level 66.120.") and fabricated out-of-range price ($95,000 target)
    far_target = "BTCUSD berada di 66,120. Target rally jauh berada di $95,000."
    v_far = audit_grounding_and_coverage(
        user_query="analisis btcusd",
        reply_text=far_target,
        tool_calls_made=2,
        tool_evidence=evidence,
    )
    assert v_far.passed is False
    # Semicolon and exclamation delimiters also isolate sentence windows cleanly
    semi_reply = "Ini skenario breakout; BTCUSD saat ini berada di 58,500?"
    v_semi = audit_grounding_and_coverage(
        user_query="analisis btcusd",
        reply_text=semi_reply,
        tool_calls_made=2,
        tool_evidence=evidence,
    )
    assert v_semi.passed is False
