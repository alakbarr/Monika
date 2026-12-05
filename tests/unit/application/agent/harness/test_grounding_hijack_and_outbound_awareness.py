"""Regression tests for Pillar 1: Symbol Hijack Prevention, Prompt Wrapper Stripping, Outbound Anchors & Anti-Slop."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat._coordinator_response_verifier import verify_and_finalize_chat_response
from monika.application.agent.chat_intent_fusion import strip_internal_routing_wrappers
from monika.application.agent.harness._grounding_provenance import (
    audit_grounding_and_coverage,
    extract_requested_symbols,
    extract_trusted_outbound_anchors,
    is_synthetic_harness_user_message,
    strip_internal_prompt_wrappers,
)
from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate
from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor


def test_strip_internal_prompt_wrappers_and_synthetic_detection() -> None:
    raw = (
        "[SESSION PLAN]\nGoal: Analyze\n---\n"
        "<loaded_tool_schemas>\n"
        '{"get_chart": {"symbol": "e.g. XAUUSD"}}\n'
        "</loaded_tool_schemas>\n"
        '<recent_system_outbound scope="last_6h" count="1">\n'
        "[05:00 UTC | daily_desk_report] DAILY DESK REPORT\n"
        "Quant Tearsheet (7d)\nSharpe: 4.97 | Max DD: 0.00%\n"
        "</recent_system_outbound>\n"
        "Apa itu Quant Tearsheet (7d) di laporan itu?\n\n"
        "<epistemic_verification_and_stopping_rubric>\n"
        "Ground every live price and tool evidence.\n"
        "</epistemic_verification_and_stopping_rubric>"
    )
    cleaned = strip_internal_prompt_wrappers(raw)
    assert cleaned == "Apa itu Quant Tearsheet (7d) di laporan itu?"
    assert "XAUUSD" not in cleaned
    assert "live price" not in cleaned

    assert is_synthetic_harness_user_message("<loaded_tool_schemas>\n{}\n</loaded_tool_schemas>") is True
    assert is_synthetic_harness_user_message("[Visual tool output attached from get_chart]") is True
    assert is_synthetic_harness_user_message("Tolong jelaskan Sharpe 4.97") is False


def test_extract_requested_symbols_blocks_conv1_xauusd_hijack() -> None:
    known = {"XAUUSD", "EURUSD", "BTCUSD"}
    # Conv 1 exact reproduction: prior XAUUSD turn + wrapper noise + self-check "live price"
    prior = [
        {"role": "user", "content": "Cek harga XAUUSD sekarang"},
        {"role": "assistant", "content": "Harga XAUUSD saat ini $3793.50."},
        {"role": "user", "content": "<loaded_tool_schemas>\ne.g. XAUUSD\n</loaded_tool_schemas>"},
    ]
    conv1_query = (
        "Apa itu Quant Tearsheet (7d) di laporan itu?\n\n"
        "<epistemic_verification_and_stopping_rubric>live price check</epistemic_verification_and_stopping_rubric>"
    )
    assert extract_requested_symbols(conv1_query, prior_messages=prior, extra_symbols=known) == []

    # General educational trading question with no symbol mentioned must NOT carry over prior XAUUSD
    assert (
        extract_requested_symbols(
            "Apa perbedaan Buy Order Block dan Sell Order Block?",
            prior_messages=[{"role": "user", "content": "Analisis XAUUSD H4"}],
            extra_symbols=known,
        )
        == []
    )

    # True immediate follow-up about price action DOES carry over 1 real user turn back
    assert extract_requested_symbols(
        "Bagaimana kelanjutannya dan harga saat ini?",
        prior_messages=[{"role": "user", "content": "Analisis XAUUSD H4"}],
        extra_symbols=known,
    ) == ["XAUUSD"]

    # Stale symbol >1 real user turn back does NOT carry over even with pronoun
    assert (
        extract_requested_symbols(
            "Bagaimana kelanjutannya?",
            prior_messages=[
                {"role": "user", "content": "Analisis XAUUSD H4"},
                {"role": "user", "content": "Tolong jelaskan apa itu Sharpe Ratio"},
            ],
            extra_symbols=known,
        )
        == []
    )

    # Direct wrapper string passed alone
    assert (
        extract_requested_symbols("<loaded_tool_schemas>e.g. XAUUSD</loaded_tool_schemas>", extra_symbols=known) == []
    )
    assert (
        strip_internal_routing_wrappers(
            '<recent_system_outbound scope="last_6h">DAILY 4.97</recent_system_outbound>\n'
            '<replied_message_context source="tg">OB 3793.5</replied_message_context>\n'
            "Apa maksudnya?"
        )
        == "Apa maksudnya?"
    )


def test_trusted_outbound_anchors_and_zero_tool_grounding() -> None:
    outbound_ctx = (
        '<recent_system_outbound scope="last_6h" count="1">\n'
        "[05:00 UTC | daily_desk_report] DAILY DESK REPORT\n"
        "• Sharpe: 4.97 · Sortino: 8.12 · Max DD: 0.00% · Profit Factor: 3.45 · Expectancy: +1.85R (+$42.10)\n"
        "</recent_system_outbound>\n"
        '<replied_message_context source="telegram_reply_to">\n'
        "Bear OB 3880.50-3895.00 | Last close 3793.25\n"
        "</replied_message_context>"
    )
    anchors = extract_trusted_outbound_anchors(outbound_ctx)
    assert {4.97, 8.12, 3.45, 1.85, 42.1, 3880.5, 3895.0, 3793.25}.issubset(anchors)
    assert extract_trusted_outbound_anchors("no tags here") == []

    # Exact quote from outbound report must pass zero-tool grounding
    verdict_ok = audit_grounding_and_coverage(
        user_query="Apa itu Quant Tearsheet (7d) di laporan itu?",
        reply_text=(
            "Quant Tearsheet (7d) pada Daily Desk Report mencatat Sharpe 4.97, Sortino 8.12, dan Profit Factor 3.45."
        ),
        tool_calls_made=0,
        tool_evidence=[],
        raw_user_context=outbound_ctx,
    )
    assert verdict_ok.passed is True

    # Fabricated unanchored price must still fail closed even when outbound context exists
    verdict_bad = audit_grounding_and_coverage(
        user_query="Berapa harga XAUUSD sekarang?",
        reply_text="Harga live saat ini untuk XAUUSD diperdagangkan di $9876.50 dan terus menguat.",
        tool_calls_made=0,
        tool_evidence=[],
        raw_user_context=outbound_ctx,
    )
    assert verdict_bad.passed is False


def test_anti_slop_gate_word_boundary_and_interactive_edu_exemption() -> None:
    # Substring bug regression (>= 250 chars): 'slightly' contains 'sl', must NOT satisfy Stop Loss requirement!
    directional_without_sl = (
        "Directional call: BUY XAUUSD at 3793.50 targeting Take Profit 3830.00 after strong Asian accumulation and "
        "London breakout impulse. Volatility is slightly elevated above rolling median across DXY proxies, while "
        "institutional liquidity sweep confirms upside continuation toward resistance targets this week."
    )
    assert len(directional_without_sl.strip()) >= 250
    res_stage2 = AntiSlopQualityGate.evaluate(directional_without_sl, stage_name="stage2_asset_analysis")
    assert res_stage2.passed is False
    assert any("falsification" in v or "invalidation" in v or "risk" in v for v in res_stage2.violations)

    # Interactive educational query mentioning Buy/Sell Order Blocks without proposing a trade must NOT trigger directional TP/SL block
    edu_smc_explanation = (
        "Pada chart SMC, Buy Order Block (Teal) adalah zona demand terakhir sebelum impuls rally, sedangkan Sell Order Block (Merah) "
        "adalah zona supply institusional. Saat harga retest ke area Order Block yang belum termitigasi, trader umumnya memantau "
        "reaksi struktur mikro di timeframe lebih rendah sebelum menarik kesimpulan arah pergerakan."
    )
    assert len(edu_smc_explanation.strip()) >= 250
    res_edu = AntiSlopQualityGate.evaluate(
        edu_smc_explanation,
        stage_name="tier_medium",
        user_query="Tolong jelaskan arti zona Order Block di chart SMC itu?",
    )
    assert res_edu.passed is True

    # Real directional trade proposal in interactive chat (>= 250 chars) MUST still fail without invalidation/risk!
    interactive_proposal = (
        "Rekomendasi sinyal trading: BUY XAUUSD sekarang di kisaran 3793.50 dengan ukuran 0.05 lot dan target Take Profit di 3835.00 "
        "karena momentum breakout H4 terlihat sangat kuat disertai konfirmasi FVG bullish yang masih terbuka pada struktur intraday sesi ini."
    )
    assert len(interactive_proposal.strip()) >= 250
    res_prop = AntiSlopQualityGate.evaluate(
        interactive_proposal,
        stage_name="tier_medium",
        user_query="Kasih sinyal entry XAUUSD sekarang, sebaiknya buy atau sell?",
    )
    assert res_prop.passed is False


@pytest.mark.asyncio
async def test_turn_stop_auditor_and_coordinator_verifier_respect_outbound_anchors() -> None:
    outbound_blk = (
        '<recent_system_outbound scope="last_6h" count="1">\n'
        "Quant Tearsheet (7d): Sharpe 4.97 · Sortino 8.12 · Max DD 0.00%\n"
        "</recent_system_outbound>"
    )
    current_messages = [
        {"role": "user", "content": "Cek XAUUSD"},
        {"role": "user", "content": "<loaded_tool_schemas>\ne.g. XAUUSD\n</loaded_tool_schemas>"},
        {
            "role": "user",
            "content": f"{outbound_blk}\n\nApa itu Quant Tearsheet (7d) di laporan itu?",
        },
    ]
    harness = SimpleNamespace(
        guard_context={"original_user_query": "Apa itu Quant Tearsheet (7d) di laporan itu?"},
        _last_proposed_action=None,
        settings={},
        config=SimpleNamespace(extra_symbols=["XAUUSD"]),
        domain_profile="trading",
    )
    stop_ctx = SimpleNamespace(pending_proposed_action=None)

    directive, fail_closed = TurnStopAuditor._evaluate_interactive_grounding_guard(
        harness=harness,
        final_text="Quant Tearsheet (7d) mencatat Sharpe 4.97 dan Sortino 8.12 pada sistem paper trading.",
        current_messages=current_messages,
        tool_calls_made=0,
        stop_gate_context=stop_ctx,
    )
    assert directive is None and fail_closed is None

    # Coordinator outer verifier also allows quoting outbound anchors without zero-tool retry
    class _SessCtx:
        async def __aenter__(self):
            return SimpleNamespace()

        async def __aexit__(self, *_a):
            return False

    agent = SimpleNamespace(
        interface="telegram",
        settings={},
        _save_message=AsyncMock(),
        consume_turn_pending_actions=lambda: [],
        pop_extra_pending_actions=lambda: [],
        _last_intercepted_pending=None,
    )
    reply, pending = await verify_and_finalize_chat_response(
        agent,
        clean_message="Apa itu Quant Tearsheet (7d) di laporan itu?",
        response={
            "reply": "Quant Tearsheet (7d) menunjukkan Sharpe Ratio 4.97 dan Max DD 0.00%.",
            "grounding_verified": False,
            "tool_calls_made": 0,
        },
        preference="tier_medium",
        domain_profile="trading",
        resolved_task_role="chat_medium",
        model_label="gemini-flash",
        system_prompt=("sys", outbound_blk),
        history=[],
        session_id="s1",
        get_session_fn=lambda: _SessCtx(),
        tool_executor_cls=MagicMock(),
    )
    assert "4.97" in reply
    assert pending is None

    # Additional branch coverage on _grounding_anchors helper edge paths
    assert extract_trusted_outbound_anchors("") == []
    prior_mixed = [
        {"role": "user", "content": "Bagaimana kondisi pasar hari ini?"},
        {"role": "user", "content": "<volatile_overlay>\nXAUUSD\n</volatile_overlay>"},
        {"role": "user", "content": "[SYSTEM MANDATE] XAUUSD"},
        {"role": "user", "content": "[SYSTEM: skip]"},
        {"role": "assistant", "content": "XAUUSD lagi tenang."},
    ]
    assert extract_requested_symbols("analisisnya gimana yang tadi?", prior_messages=prior_mixed) == []
    assert (
        extract_requested_symbols(
            "analisisnya gimana yang tadi?",
            prior_messages=[
                {"role": "user", "content": "<volatile_overlay>only wrapper</volatile_overlay>"},
                {"role": "user", "content": "[SYSTEM: synthetic only]"},
            ],
        )
        == []
    )
    # Empty prior list / non-matching follow-up still returns empty
    assert extract_requested_symbols("analisisnya gimana yang tadi?", prior_messages=[]) == []
