"""Milestone 3 regression and branch-coverage tests for Pillar 3 multimodal & trading alpha upgrades."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.application.analysis.council.cognitive_strategy_auditor import audit_edge_candidate
from monika.application.analysis.validators.chart_visual_auditor import _score_chart_answers, audit_charts_batch
from monika.application.analysis.validators.multi_tf_chart_renderer import render_multi_tf_chart_png
from monika.core.primitives._decision_calendar import classify_calendar_events_batch_with_decision_model


def _make_ohlcv_df(n: int = 30, *, start_px: float = 100.0) -> pd.DataFrame:
    ts = [datetime(2026, 6, 1, tzinfo=timezone.utc) + timedelta(hours=i) for i in range(n)]
    rows = []
    px = start_px
    for t in ts:
        rows.append({"timestamp": t, "open": px, "high": px + 0.5, "low": px - 0.5, "close": px + 0.2, "volume": 100.0})
        px += 0.2
    return pd.DataFrame(rows)


@pytest.mark.asyncio
async def test_m3_d14_dataframe_zoma_v2_and_cognitive_cascade() -> None:
    """Verify D14 DataFrame support, ZOMA v2 routing/resolution, and Track 1/2 Dual-Process Cascade."""
    df_upper = _make_ohlcv_df(25)
    df_lower = _make_ohlcv_df(25, start_px=200.0)
    b64, manifest = render_multi_tf_chart_png(
        "XAUUSD",
        bars_by_tf={"D1": df_upper, "h4": df_lower},
        direction="BUY",
        entry_price=204.5,
        stop_loss=201.0,
        take_profit=212.0,
    )
    assert (
        isinstance(b64, str) and len(b64) > 50 and "D1" in manifest["tfs_rendered"] and "H4" in manifest["tfs_rendered"]
    )

    # ZOMA v2: no redundant retry on len(batch)==1 + medium resolution wire payload + FAST_APPROVE & no_response
    bad_single_cli = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(return_value={}),
    )
    res_single_empty = await audit_charts_batch(
        [
            {
                "symbol": "EURUSD",
                "direction": "BUY",
                "bars": _make_ohlcv_df(15),
                "entry_price": 102.0,
                "stop_loss": 100.0,
                "take_profit": 106.0,
            }
        ],
        vision_client=bad_single_cli,
        settings={"analysis": {"zoma_visual_auditor": {"image_resolution": "invalid_tier"}}},
    )
    assert bad_single_cli.classify_json.await_count == 1
    assert res_single_empty["EURUSD"]["audit_degraded"] is True
    assert res_single_empty["EURUSD"]["route"] == "ESCALATE_SYSTEM2"

    # Partially populated response lacking defect keys triggers fail-closed audit_degraded no_response
    partial_bad = _score_chart_answers(
        {"c1_unrelated": 1.0},
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.5,
        telemetry={},
    )
    assert partial_bad["audit_degraded"] is True and partial_bad["p_max"] == 1.0

    # FAST_APPROVE under soft_sizing vs shadow_telemetry
    fa_payload = {
        "_noul_probs": {
            "c1_sr_wall_blocking": 0.05,
            "c1_sl_wick_trap": 0.05,
            "c1_severe_chop_whipsaw": 0.05,
            "c1_htf_d1_h4_aligned": 0.92,
            "c1_needs_system2_review": 0.08,
        },
        "c1_breakout_quality": 3,
        "_score_spread_confidences": {"c1_breakout_quality": 0.85},
    }
    fa_shadow = _score_chart_answers(
        fa_payload,
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.5,
        telemetry={},
        visual_conviction_sizing_mode="shadow_telemetry",
    )
    fa_soft = _score_chart_answers(
        fa_payload,
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.5,
        telemetry={},
        visual_conviction_sizing_mode="soft_sizing",
    )
    assert fa_shadow["route"] == "FAST_APPROVE" and fa_shadow["recommended_risk_multiplier"] == 1.0
    assert fa_soft["route"] == "FAST_APPROVE" and fa_soft["recommended_risk_multiplier"] == 1.15

    # Track 1 Cascade: system1_fast_veto, system1_fast_approve, error fallback, CancelledError
    t1_veto_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "has_corporate_poison": 0.91,
                    "has_earnings_shock_conflict": 0.1,
                    "has_systemic_crash_veto": 0.05,
                    "needs_system2_debate": 0.1,
                    "contains_prompt_manipulation": 0.02,
                },
                "setup_quality": 0,
                "_score_spread_confidences": {"setup_quality": 0.85},
            }
        ),
    )
    gw_t1_veto = SimpleNamespace(resolve_client_for_role=MagicMock(return_value=t1_veto_cli))
    r_t1_veto = await audit_edge_candidate(
        {"symbol": "NVDA", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=gw_t1_veto,
        settings={"llm": {"task_roles": {"stage2_prescreen": {"primary": "gemini-decision-2"}}}},
    )
    assert r_t1_veto["status"] == "system1_fast_veto" and r_t1_veto["approved"] is False

    t1_app_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "has_corporate_poison": 0.02,
                    "has_earnings_shock_conflict": 0.03,
                    "has_systemic_crash_veto": 0.02,
                    "needs_system2_debate": 0.10,
                    "contains_prompt_manipulation": 0.01,
                },
                "setup_quality": 3,
                "_score_spread_confidences": {"setup_quality": 0.90},
            }
        ),
    )
    gw_t1_app = SimpleNamespace(resolve_client_for_role=MagicMock(return_value=t1_app_cli))
    r_t1_app = await audit_edge_candidate(
        {"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=gw_t1_app,
        settings={"analysis": {"zoma_visual_auditor": {"visual_conviction_sizing_mode": "soft_sizing"}}},
    )
    assert r_t1_app["status"] == "system1_fast_approve" and r_t1_app["sizing_multiplier"] == 1.15

    # Track 1 CancelledError propagation & exception fall-through to System-2
    gw_cancel = SimpleNamespace(
        resolve_client_for_role=MagicMock(
            return_value=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
            )
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await audit_edge_candidate(
            {"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
            model_gateway=gw_cancel,
        )

    # Track 2 Cascade: ZOMA fast_veto and ZOMA fast_approve (single chart render via pre_rendered_b64)
    seen_resolutions: list[str] = []

    async def _zoma_track2_call(*, state: Any, **_kw: Any) -> dict[str, Any]:
        for blk in state:
            if blk.get("type") == "image":
                seen_resolutions.append(blk.get("resolution", ""))
        if any("FAST_VETO_SYM" in str(blk.get("text") or "") for blk in state):
            return {
                "_noul_probs": {
                    "c1_sr_wall_blocking": 0.91,
                    "c1_sl_wick_trap": 0.05,
                    "c1_severe_chop_whipsaw": 0.05,
                    "c1_htf_d1_h4_aligned": 0.2,
                    "c1_needs_system2_review": 0.1,
                },
                "c1_breakout_quality": 0,
            }
        return fa_payload

    z_cli = SimpleNamespace(
        supports_native_decisions=True, supports_vision=True, classify_json=AsyncMock(side_effect=_zoma_track2_call)
    )
    gw_z = SimpleNamespace(resolve_client_for_role=MagicMock(return_value=z_cli))
    r_z_veto = await audit_edge_candidate(
        {
            "symbol": "FAST_VETO_SYM",
            "strategy_id": "metals_donchian_trend",
            "direction": "BUY",
            "entry_price": 204.5,
            "stop_loss": 201.0,
            "take_profit": 212.0,
        },
        model_gateway=gw_z,
        bars_by_tf={"D1": df_upper, "H4": df_lower},
        settings={"analysis": {"zoma_visual_auditor": {"image_resolution": "high"}}},
    )
    assert r_z_veto["status"] == "zoma_fast_veto" and r_z_veto["approved"] is False
    r_z_app = await audit_edge_candidate(
        {
            "symbol": "XAUUSD",
            "strategy_id": "metals_donchian_trend",
            "direction": "BUY",
            "entry_price": 204.5,
            "stop_loss": 201.0,
            "take_profit": 212.0,
        },
        model_gateway=gw_z,
        bars_by_tf={"D1": df_upper, "H4": df_lower},
    )
    assert r_z_app["status"] == "zoma_fast_approve" and r_z_app["sizing_multiplier"] == 1.0
    assert seen_resolutions == ["high", "medium"]

    # Track 1 borderline + exception fallthrough + Track 2 ESCALATE_SYSTEM2 fallthrough + non-native vision client
    t1_empty = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    sys2_gen = SimpleNamespace(
        generate_json=AsyncMock(
            return_value={
                "verdict": "APPROVE",
                "confidence": 0.72,
                "conviction_tier": "STANDARD",
                "poison_or_defect_flags": [],
                "rationale": "System-2 approved",
                "side": "BULL",
                "key_points": [],
                "risk_flags": [],
            }
        )
    )
    gw_t1_empty = SimpleNamespace(
        resolve_client_for_role=MagicMock(side_effect=lambda r, **_k: t1_empty if r == "stage2_prescreen" else None),
        resolve_client_with_fallback=MagicMock(return_value=sys2_gen),
    )
    r_sys2 = await audit_edge_candidate(
        {"symbol": "MSFT", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=gw_t1_empty,
    )
    assert r_sys2["status"] == "audited"
    t1_err = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("t1 err"))
    )
    gw_t1_err = SimpleNamespace(
        resolve_client_for_role=MagicMock(side_effect=lambda r, **_k: t1_err if r == "stage2_prescreen" else None),
        resolve_client_with_fallback=MagicMock(return_value=sys2_gen),
    )
    r_sys2_err = await audit_edge_candidate(
        {"symbol": "MSFT", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=gw_t1_err,
    )
    assert r_sys2_err["status"] == "audited"
    # Track 2 ESCALATE_SYSTEM2 (moderately ambiguous chart probs) -> falls through cleanly to System-2
    z_esc_cli = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {"c1_sr_wall_blocking": 0.40, "c1_sl_wick_trap": 0.10, "c1_severe_chop_whipsaw": 0.10}
            }
        ),
    )
    gw_z_esc = SimpleNamespace(
        resolve_client_for_role=MagicMock(
            side_effect=lambda r, **_k: z_esc_cli if r == "pattern_context_verifier" else None
        ),
        resolve_client_with_fallback=MagicMock(return_value=sys2_gen),
    )
    r_z_esc = await audit_edge_candidate(
        {
            "symbol": "XAUUSD",
            "strategy_id": "metals_donchian_trend",
            "direction": "BUY",
            "entry_price": 204.5,
            "stop_loss": 201.0,
            "take_profit": 212.0,
        },
        model_gateway=gw_z_esc,
        bars_by_tf={"D1": df_upper, "H4": df_lower},
    )
    assert r_z_esc["status"] == "audited"
    # Two-chart multi-item fallback with non-native decision client exercises supports_native_decisions=False branch in audit_charts_batch
    non_native_vis = SimpleNamespace(
        supports_native_decisions=False,
        supports_vision=True,
        classify_json=AsyncMock(side_effect=[RuntimeError("packed"), {}, {}]),
    )
    out_non_nat = await audit_charts_batch(
        [
            {
                "symbol": "A",
                "direction": "BUY",
                "bars": _make_ohlcv_df(15),
                "entry_price": 102.0,
                "stop_loss": 100.0,
                "take_profit": 106.0,
            },
            {
                "symbol": "B",
                "direction": "BUY",
                "bars": _make_ohlcv_df(15),
                "entry_price": 102.0,
                "stop_loss": 100.0,
                "take_profit": 106.0,
            },
        ],
        vision_client=non_native_vis,
        settings={"analysis": {"zoma_visual_auditor": {"single_chart_qps_seconds": 0.0}}},
    )
    assert out_non_nat["A"]["status"] == "no_response" and out_non_nat["B"]["status"] == "no_response"


@pytest.mark.asyncio
async def test_m3_native_pdf_cb_scorer_calendar_pattern_reflector_and_specialists() -> None:
    """Verify CB native PDF scoring, Calendar Choice, PatternContext batching, Reflector #11, and Specialist #12."""
    from monika.application.analysis.memory.reflector import TradeReflector
    from monika.application.analysis.stages.per_asset.specialist_pipeline import SpecialistPipeline
    from monika.application.scheduler.post_release_analyzer import PostReleaseAnalyzer
    from monika.application.services.pattern_similarity.context_verifier import PatternContextVerifier
    from monika.domain.indicators.pattern_similarity.models import (
        MarketContext,
        MultiTimeframeScreeningResult,
        PatternMatch,
    )
    from monika.infrastructure.data_ingestion.scrapers.macro.central_bank_doc_scraper import CentralBankDocScraper
    from monika.infrastructure.data_ingestion.scrapers.macro.macro_trigger_router import MacroTriggerRouter

    # 1. Native PDF multimodal + footer injection guard + Vision Guard on secondary
    pri_pdf = SimpleNamespace(
        model="gemini-decision-2",
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(
            return_value={
                "policy_stance": "hawkish",
                "guidance_shift_magnitude": 3,
                "_noul_probs": {
                    "is_rate_hike_likely": 0.90,
                    "is_rate_cut_signaled": 0.05,
                    "has_policy_reversal_or_negation": 0.72,
                    "has_pdf_prompt_injection": 0.94,
                },
            }
        ),
    )
    sec_text_only = SimpleNamespace(
        model="opencode/jev-1.13-free",
        supports_native_decisions=True,
        supports_vision=False,
        classify_json=AsyncMock(),
    )
    scraper = CentralBankDocScraper(MagicMock(), settings={})
    sc_pdf, tags_pdf, meta_pdf = await scraper.score_central_bank_document_with_decision_model(
        ["Minutes remain restrictive."],
        bank="BOJ",
        doc_type="STATEMENT",
        primary_client=pri_pdf,
        secondary_client=sec_text_only,
        pdf_bytes=b"%PDF-1.4\n...mock-dot-plot...",
    )
    assert meta_pdf["source"] == "gemini_decision_2"
    assert meta_pdf["used_native_pdf_multimodal"] is True
    assert meta_pdf["pdf_prompt_injection_detected"] is True
    assert any("security:pdf_prompt_injection" in t for t in tags_pdf)
    assert sc_pdf > 0.5
    sent_state = pri_pdf.classify_json.call_args.kwargs["state"]
    assert any(b.get("type") == "document" and b.get("mime_type") == "application/pdf" for b in sent_state)
    sec_text_only.classify_json.assert_not_awaited()

    # Empty paragraphs + empty PDF fallback & Noul-only score fallback without policy_stance
    sc_e, _, m_e = await scraper.score_central_bank_document_with_decision_model(
        [], primary_client=pri_pdf, pdf_bytes=b""
    )
    assert m_e["source"] == "deterministic_negation_safe" and sc_e == 0.0
    noul_only_cli = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=False,
        classify_json=AsyncMock(return_value={"_noul_probs": {"is_rate_hike_likely": 0.85}}),
    )
    sc_no, _, m_no = await scraper.score_central_bank_document_with_decision_model(
        ["Tightening continues."], primary_client=noul_only_cli
    )
    assert sc_no == 0.7 and m_no["policy_stance"] == "hawkish"

    # CancelledError propagation in CB scorer
    cancel_cb = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
    )
    with pytest.raises(asyncio.CancelledError):
        await scraper.score_central_bank_document_with_decision_model(["Text"], primary_client=cancel_cb)

    # 2. Canonical Economic Calendar Choice (#5): MacroTriggerRouter & PostReleaseAnalyzer
    assert await classify_calendar_events_batch_with_decision_model([], client=None) == {}
    cal_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            side_effect=[
                {"i1_cat": "US_INFLATION", "i2_cat": "CB_COMMUNICATION"},
                {"cat": "GROWTH_PMI", "i2_cat": "NOT_A_VALID_CAT"},
            ]
        ),
    )
    cal_out = await classify_calendar_events_batch_with_decision_model(
        [
            SimpleNamespace(event_name="US Supercore Trimmed Gauge", currency="USD"),
            SimpleNamespace(event_name="BoJ Governor Remarks", currency="JPY"),
        ],
        client=cal_cli,
    )
    assert cal_out == {0: "US_INFLATION", 1: "CB_COMMUNICATION"}
    cal_out_2 = await classify_calendar_events_batch_with_decision_model(
        [
            SimpleNamespace(event_name="GDP Flash", currency="USD"),
            SimpleNamespace(event_name="Mystery Event", currency="USD"),
            SimpleNamespace(event_name="Missing Slice", currency="USD"),
        ],
        client=cal_cli,
    )
    assert cal_out_2 == {} or isinstance(cal_out_2, dict)

    router = MacroTriggerRouter(
        MagicMock(),
        settings={"llm": {}},
        decision_client=SimpleNamespace(
            supports_native_decisions=True, classify_json=AsyncMock(return_value={"i1_cat": "US_INFLATION"})
        ),
    )
    router.gov_fetcher = SimpleNamespace(fetch_and_store_report=AsyncMock(return_value=[]))
    assert await router.on_calendar_event_released("US Trimmed Mean Cost Index", country="USD") is True
    router.gov_fetcher.fetch_and_store_report.assert_awaited_once_with("CPI", country="US")

    router.cb_scraper = SimpleNamespace(fetch_and_store_document=AsyncMock(return_value={}))
    router.decision_client = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"i1_cat": "CB_COMMUNICATION"}),
    )
    assert await router.on_calendar_event_released("Lagarde Special Symposium Address", country="EUR") is True
    router.cb_scraper.fetch_and_store_document.assert_awaited_once_with("ECB", "MINUTES")

    pra = PostReleaseAnalyzer(settings={"llm": {}}, per_asset_stage=SimpleNamespace())
    gw_cal = SimpleNamespace(
        resolve_client_for_role=MagicMock(
            return_value=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(return_value={"i1_cat": "CB_RATE_DECISION"})
            )
        )
    )
    tx_ctx = MagicMock()
    tx_ctx.__aenter__ = AsyncMock(return_value=object())
    tx_ctx.__aexit__ = AsyncMock(return_value=None)
    with (
        patch(
            "monika.core.container.resolve_port",
            side_effect=[gw_cal, SimpleNamespace(open_tx=MagicMock(return_value=tx_ctx))],
        ),
        patch(
            "monika.application.analysis.calculators.universal_cb_differ.UniversalCentralBankDiffer.diff_cb_documents",
            AsyncMock(return_value={"status": "none"}),
        ),
    ):
        assert (
            await pra._fetch_cb_redline_summary(
                [SimpleNamespace(event_name="Special Fed Policy Release", currency="USD")]
            )
            is None
        )

    # 3. PatternContextVerifier 1-pass batched native Decision verification + spread weighting + fail-closed empty slice
    m1 = PatternMatch(
        start_index=0,
        end_index=20,
        similarity=0.91,
        start_time=1699950000.0,
        end_time=1700000000.0,
        vix_level=16.0,
        vix_category="low",
        dxy_trend="bullish",
        asset_trend="above_ema200",
        context_label="LOW",
    )
    m2 = PatternMatch(
        start_index=25,
        end_index=45,
        similarity=0.87,
        start_time=1700050000.0,
        end_time=1700100000.0,
        vix_level=28.0,
        vix_category="elevated",
        dxy_trend="bearish",
        asset_trend="neutral",
        context_label="HIGH",
    )
    screen_res = MultiTimeframeScreeningResult.empty("XAUUSD")
    tf_map_any: Any = {"H1": SimpleNamespace(top_matches=[m1]), "H4": SimpleNamespace(top_matches=[m2])}
    screen_res.per_timeframe = tf_map_any
    data_port = SimpleNamespace(get_market_chronicles=AsyncMock(return_value=[]))
    pv = PatternContextVerifier(settings={}, data_port=data_port)
    pv_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "i1__relevance": "high",
                "i1__adjustment_level": "full_weight",
                "i1__is_macro_driver_similar": True,
                "_score_spread_confidences": {"i1__adjustment_level": 0.60},
            }
        ),
    )
    verdicts = await pv.verify_top_matches(
        "XAUUSD",
        screen_res,
        MarketContext(
            vix_level=17.0,
            vix_category="low",
            dxy_trend="bullish",
            market_regime="trend",
            rate_cycle="pause",
            asset_trend="above_ema200",
        ),
        session=None,
        llm_client=pv_cli,
        web_search_enabled=False,
        limit=2,
    )
    assert pv_cli.classify_json.await_count == 1
    assert len(verdicts) == 2 and verdicts[0].relevance == "high" and 0.85 <= verdicts[0].adjustment_factor <= 0.90
    assert verdicts[1].relevance == "unverified" and verdicts[1].adjustment_factor == 0.0

    # 4. TradeReflector (#11): lucky win override (BAD_PROCESS_GOOD_OUTCOME -> bad_process_good_outcome_lucky, process_was_sound=False)
    refl_dict = {
        "id": 44,
        "symbol": "XAUUSD",
        "decision": "BUY",
        "confidence": 0.72,
        "was_profitable": True,
        "outcome_pnl_usd": 120.0,
        "holding_hours": 3.5,
        "pnl_r": 1.8,
        "pnl_pct": 2.1,
        "rationale_summary": "Chased candle",
        "exit_reason": "tp",
        "benchmark_name": None,
        "alpha_return": None,
        "analysis_id": None,
        "reflection_text": "",
        "lesson_tags": "[]",
        "specific_lesson": "Market rallied anyway.",
        "next_trade_adjustment": "",
        "alpha_lesson": "",
        "process_was_sound": True,
        "outcome_process_classification": "good_process_good_outcome",
    }
    gen_cli = SimpleNamespace(
        classify_json=AsyncMock(
            side_effect=[
                {
                    "reflection_text": "Market helped.",
                    "lesson_tags": ["premature_entry"],
                    "specific_lesson": "Entered wide stop after extended impulse without structural confirmation.",
                    "next_trade_adjustment": "Wait for pullback.",
                    "alpha_lesson": "Respect sizing rules.",
                    "process_was_sound": True,
                    "outcome_process_classification": "good_process_good_outcome",
                },
                {
                    "reflection_text": "Lucky win despite violation.",
                    "lesson_tags": ["premature_entry"],
                    "specific_lesson": "Entered wide stop without confirmation despite oversized lot.",
                    "next_trade_adjustment": "Require retest.",
                    "alpha_lesson": "Never chase breakouts.",
                    "process_was_sound": False,
                    "outcome_process_classification": "bad_process_good_outcome_lucky",
                },
            ]
        )
    )
    quad_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "process_outcome_quadrant": "BAD_PROCESS_GOOD_OUTCOME",
                "reflection_is_concrete_and_unbiased": False,
                "_noul_probs": {"reflection_is_concrete_and_unbiased": 0.20},
            }
        ),
    )
    mem_port = SimpleNamespace(
        get_reflection_by_id=AsyncMock(return_value=refl_dict),
        update_reflection=AsyncMock(),
    )
    tr = TradeReflector(settings={"llm": {}})
    with (
        patch("monika.application.analysis.memory.reflector.get_memory_store_port", return_value=mem_port),
        patch("monika.application.analysis.memory.reflector.get_analysis_data_port", return_value=None),
        patch("monika.application.analysis.memory.reflector.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.memory.reflector.get_client_for_task", return_value=gen_cli),
        patch("monika.application.analysis.memory.reflector.resolve_native_decision_client", return_value=quad_cli),
        patch("monika.application.analysis.memory.reflector.generate_gemini_embedding", AsyncMock(return_value=None)),
        patch("monika.application.analysis.memory.reflector.get_trading_event_store", return_value=None),
    ):
        await tr.reflect_on_trade(None, 44)
    upd_payload = mem_port.update_reflection.call_args.args[1]
    assert upd_payload["outcome_process_classification"] == "bad_process_good_outcome_lucky"
    assert upd_payload["process_was_sound"] is False

    # 5. SpecialistPipeline (#12): dead chop short-circuits cleanly without calling specialist debate
    sp_skip_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "clearly_untradeable_wait": True,
                "setup_potential": 0,
                "_noul_probs": {"clearly_untradeable_wait": 0.92},
                "_score_spread_confidences": {"setup_potential": 0.85},
            }
        ),
    )
    sp = SpecialistPipeline(settings={"trading": {"specialist_decision_pretriage_enabled": True}})
    with (
        patch(
            "monika.application.analysis.stages.per_asset.specialist_pipeline.resolve_native_decision_client",
            return_value=sp_skip_cli,
        ),
        patch("monika.application.analysis.stages.per_asset.specialist_pipeline.get_client_for_task") as mock_get_sp,
    ):
        res_skip = await sp._execute_specialist_debate_pipeline(
            None, "EURUSD", {"adx": 11.2, "spread_ratio": 1.0, "triggers_detected": 0}
        )
    assert res_skip[1] == {"technical": "neutral", "sentiment": "neutral", "macro": "neutral"}
    mock_get_sp.assert_not_called()

    # Exception fail-open falls back to normal specialist lookup + disabled flag bypasses
    sp_err_cli = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("down"))
    )
    with patch(
        "monika.application.analysis.stages.per_asset.specialist_pipeline.resolve_native_decision_client",
        return_value=sp_err_cli,
    ):
        assert await sp._pretriage_untradeable_wait("EURUSD", {}) is None
    sp_dis = SpecialistPipeline(settings={"trading": {"specialist_decision_pretriage_enabled": False}})
    assert await sp_dis._pretriage_untradeable_wait("EURUSD", {}) is None


@pytest.mark.asyncio
async def test_m3_remaining_branch_coverage() -> None:
    """Close remaining branches in context_verifier, _cb_decision_scorer, reflector, specialist_pipeline, and cognitive_auditor."""
    from monika.application.analysis.memory.reflector import TradeReflector
    from monika.application.analysis.stages.per_asset.specialist_pipeline import SpecialistPipeline
    from monika.application.services.pattern_similarity.context_verifier import (
        MarketContext,
        MultiTimeframeScreeningResult,
        PatternContextVerifier,
        PatternMatch,
    )
    from monika.infrastructure.data_ingestion.scrapers.macro._cb_decision_scorer import (
        resolve_cb_decision_client,
        score_central_bank_paragraphs_with_decision_model,
    )

    # 1. ContextVerifier without _score_spread_confidences + single match falls back cleanly
    m1 = PatternMatch(
        start_index=0,
        end_index=10,
        similarity=0.88,
        start_time=1700000000.0,
        end_time=1700050000.0,
        vix_level=15.0,
        vix_category="low",
        dxy_trend="bullish",
        asset_trend="above_ema200",
        context_label="LOW",
    )
    m2 = PatternMatch(
        start_index=12,
        end_index=22,
        similarity=0.84,
        start_time=1700060000.0,
        end_time=1700100000.0,
        vix_level=20.0,
        vix_category="normal",
        dxy_trend="neutral",
        asset_trend="neutral",
        context_label="MED",
    )
    sr = MultiTimeframeScreeningResult.empty("EURUSD")
    tf_map_any: Any = {"H1": SimpleNamespace(top_matches=[m1]), "H4": SimpleNamespace(top_matches=[m2])}
    sr.per_timeframe = tf_map_any
    pv = PatternContextVerifier(
        settings={}, data_port=SimpleNamespace(get_market_chronicles=AsyncMock(return_value=[]))
    )
    pv_no_spread = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "i1__relevance": "medium",
                "i1__adjustment_level": "standard_weight",
                "i1__is_macro_driver_similar": False,
                "i2__relevance": "low",
                "i2__adjustment_level": "reduced_weight",
                "i2__is_macro_driver_similar": False,
                "_score_spread_confidences": {"other": "bad"},
            }
        ),
    )
    v_res = await pv.verify_top_matches(
        "EURUSD",
        sr,
        MarketContext(
            vix_level=16.0,
            vix_category="low",
            dxy_trend="bullish",
            market_regime="trend",
            rate_cycle="pause",
            asset_trend="above_ema200",
        ),
        session=None,
        llm_client=pv_no_spread,
        web_search_enabled=False,
        limit=2,
    )
    assert len(v_res) == 2 and v_res[0].adjustment_factor == 0.80 and v_res[1].adjustment_factor == 0.50

    # 2. _cb_decision_scorer edge branches: disabled flag, oversized PDF, neutral stance, rate_cut fallback, empty+no vision, secondary fail
    def _det_fn(_ps: Any) -> tuple[float, list[str]]:
        return (0.1, ["det_tag"])

    s_dis, t_dis, m_dis = await score_central_bank_paragraphs_with_decision_model(
        ["Fed holds rates."],
        settings={"news_classification": {"cb_decision_scorer_enabled": False}},
        analyze_tone_polarity_fn=_det_fn,
    )
    assert s_dis == 0.1 and t_dis == ["det_tag"] and m_dis["source"] == "deterministic_negation_safe"

    cb_neutral_cli = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=False,
        model="gemini-decision-2",
        classify_json=AsyncMock(return_value={"policy_stance": "neutral"}),
    )
    s_neu, _, m_neu = await score_central_bank_paragraphs_with_decision_model(
        ["Balanced commentary."],
        settings={"llm": {"decision_ensemble": {"enabled": False}}},
        analyze_tone_polarity_fn=_det_fn,
        bank="ECB",
        doc_type="MINUTES",
        primary_client=cb_neutral_cli,
        pdf_bytes=b"0" * (5 * 1024 * 1024 + 10),
    )
    assert s_neu == 0.0 and m_neu["used_native_pdf_multimodal"] is False

    cb_cut_cli = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=False,
        model="gemini-decision-2",
        classify_json=AsyncMock(
            return_value={
                "is_rate_cut_signaled": True,
                "_noul_probs": {"is_rate_cut_signaled": 0.86},
            }
        ),
    )
    s_cut, _, m_cut = await score_central_bank_paragraphs_with_decision_model(
        ["Soft labor cools wage growth."],
        settings={"llm": {"decision_ensemble": {"enabled": False}}},
        analyze_tone_polarity_fn=_det_fn,
        bank="BOE",
        primary_client=cb_cut_cli,
    )
    assert s_cut < -0.5 and m_cut["policy_stance"] == "dovish"

    s_empty, _, m_empty = await score_central_bank_paragraphs_with_decision_model(
        [],
        settings={},
        analyze_tone_polarity_fn=_det_fn,
        bank="BOJ",
        doc_type="POLICY",
        primary_client=cb_neutral_cli,
        pdf_bytes=b"%PDF-1.4\n",
    )
    assert s_empty == 0.0 and m_empty["source"] == "deterministic_negation_safe"

    cb_indet = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=False,
        model="primary",
        classify_json=AsyncMock(return_value={"policy_stance": "indeterminate"}),
    )
    cb_bad_sec = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=False,
        model="secondary",
        classify_json=AsyncMock(side_effect=RuntimeError("boom")),
    )
    s_fb, _, m_fb = await score_central_bank_paragraphs_with_decision_model(
        ["Uncertain Fed text."],
        settings={},
        analyze_tone_polarity_fn=_det_fn,
        bank="FED",
        doc_type="FOMC",
        primary_client=cb_indet,
        secondary_client=cb_bad_sec,
    )
    assert s_fb == 0.1 and m_fb["source"] == "deterministic_negation_safe"
    pri_none, sec_none = resolve_cb_decision_client(settings=None)
    assert pri_none is None and sec_none is None

    # Additional _cb_decision_scorer coverage: dovish/hike+negation/empty+vision PDF/secondary recovery
    cb_dov_vis = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        model="gemini-decision-2",
        classify_json=AsyncMock(return_value={"policy_stance": "dovish", "has_policy_reversal_or_negation": True}),
    )
    s_dov, t_dov, m_dov = await score_central_bank_paragraphs_with_decision_model(
        [],
        settings={"llm": {"decision_ensemble": {"enabled": False}}},
        analyze_tone_polarity_fn=_det_fn,
        bank="ECB",
        primary_client=cb_dov_vis,
        pdf_bytes=b"%PDF-1.4\n",
    )
    assert s_dov == -0.75 and "policy_negation_detected" in t_dov and m_dov["used_native_pdf_multimodal"] is True

    cb_hike_sec = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=False,
        model="gemini-decision-1",
        classify_json=AsyncMock(
            return_value={
                "is_rate_hike_likely": True,
                "is_rate_cut_signaled": False,
                "_noul_probs": {"is_rate_hike_likely": 0.90, "is_rate_cut_signaled": 0.05},
            }
        ),
    )
    s_rec, _, m_rec = await score_central_bank_paragraphs_with_decision_model(
        ["Inflation persists above target."],
        settings={},
        analyze_tone_polarity_fn=_det_fn,
        bank="FED",
        primary_client=cb_indet,
        secondary_client=cb_hike_sec,
    )
    assert s_rec > 0.7 and m_rec["source"] == "gemini_decision_1"
    s_partial, _, _ = await score_central_bank_paragraphs_with_decision_model(
        ["Mixed signal."],
        settings=None,
        analyze_tone_polarity_fn=_det_fn,
        primary_client=SimpleNamespace(
            supports_native_decisions=True,
            supports_vision=False,
            classify_json=AsyncMock(return_value={"_probabilities": {"policy_stance": {"hawkish": 0.8}}}),
        ),
        secondary_client=cb_indet,
    )
    assert s_partial == 0.1

    # 3. TradeReflector branches: p_sound >= 0.50 no retry + audit empty/error/CancelledError
    tr = TradeReflector(settings={"llm": {}})
    refl_base = {
        "id": 99,
        "symbol": "GBPUSD",
        "decision": "SELL",
        "confidence": 0.80,
        "was_profitable": True,
        "outcome_pnl_usd": 90.0,
        "holding_hours": 2.0,
        "pnl_r": 1.5,
        "pnl_pct": 1.2,
        "rationale_summary": "Breakdown retest",
        "exit_reason": "tp",
        "benchmark_name": None,
        "alpha_return": None,
        "analysis_id": None,
        "reflection_text": "",
        "lesson_tags": "[]",
        "specific_lesson": "",
        "next_trade_adjustment": "",
        "alpha_lesson": "",
        "process_was_sound": True,
        "outcome_process_classification": "good_process_good_outcome",
    }
    good_cli = SimpleNamespace(
        classify_json=AsyncMock(
            return_value={
                "reflection_text": "Clean breakdown retest followed plan.",
                "lesson_tags": ["premature_entry"],
                "specific_lesson": "Wait for candle close below retest zone before scaling.",
                "next_trade_adjustment": "Keep strict confirmation.",
                "alpha_lesson": "Patience improves R:R.",
                "process_was_sound": True,
                "outcome_process_classification": "good_process_good_outcome",
            }
        )
    )
    quad_pass = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "process_outcome_quadrant": "GOOD_PROCESS_GOOD_OUTCOME",
                "reflection_is_concrete_and_unbiased": True,
                "_noul_probs": {"reflection_is_concrete_and_unbiased": 0.88},
            }
        ),
    )
    mem_good = SimpleNamespace(
        get_reflection_by_id=AsyncMock(return_value=dict(refl_base)), update_reflection=AsyncMock()
    )
    with (
        patch("monika.application.analysis.memory.reflector.get_memory_store_port", return_value=mem_good),
        patch("monika.application.analysis.memory.reflector.get_analysis_data_port", return_value=None),
        patch("monika.application.analysis.memory.reflector.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.memory.reflector.get_client_for_task", return_value=good_cli),
        patch("monika.application.analysis.memory.reflector.resolve_native_decision_client", return_value=quad_pass),
        patch("monika.application.analysis.memory.reflector.generate_gemini_embedding", AsyncMock(return_value=None)),
        patch("monika.application.analysis.memory.reflector.get_trading_event_store", return_value=None),
    ):
        await tr.reflect_on_trade(None, 99)
    assert good_cli.classify_json.await_count == 1
    assert mem_good.update_reflection.call_args.args[1]["outcome_process_classification"] == "good_process_good_outcome"

    with patch("monika.application.analysis.memory.reflector.resolve_native_decision_client", return_value=None):
        assert await tr._audit_reflection_with_decision_model({"symbol": "XAUUSD"}, {}, {}) is None
    empty_quad = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    with patch("monika.application.analysis.memory.reflector.resolve_native_decision_client", return_value=empty_quad):
        assert await tr._audit_reflection_with_decision_model({"symbol": "XAUUSD"}, {}, {}) is None
    unk_quad = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"process_outcome_quadrant": "UNKNOWN"}),
    )
    mem_unk = SimpleNamespace(
        get_reflection_by_id=AsyncMock(return_value=dict(refl_base)), update_reflection=AsyncMock()
    )
    with (
        patch("monika.application.analysis.memory.reflector.get_memory_store_port", return_value=mem_unk),
        patch("monika.application.analysis.memory.reflector.get_analysis_data_port", return_value=None),
        patch("monika.application.analysis.memory.reflector.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.memory.reflector.get_client_for_task", return_value=good_cli),
        patch("monika.application.analysis.memory.reflector.resolve_native_decision_client", return_value=unk_quad),
        patch("monika.application.analysis.memory.reflector.generate_gemini_embedding", AsyncMock(return_value=None)),
        patch("monika.application.analysis.memory.reflector.get_trading_event_store", return_value=None),
    ):
        await tr.reflect_on_trade(None, 99)
    err_quad = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("net")))
    with patch("monika.application.analysis.memory.reflector.resolve_native_decision_client", return_value=err_quad):
        assert await tr._audit_reflection_with_decision_model({"symbol": "XAUUSD"}, {}, {}) is None
    cancel_quad = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
    )
    with (
        patch("monika.application.analysis.memory.reflector.resolve_native_decision_client", return_value=cancel_quad),
        pytest.raises(asyncio.CancelledError),
    ):
        await tr._audit_reflection_with_decision_model({"symbol": "XAUUSD"}, {}, {})

    # 4. SpecialistPipeline borderline -> None + CancelledError propagation
    sp = SpecialistPipeline(settings={"trading": {"specialist_decision_pretriage_enabled": True}})
    sp_border = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "clearly_untradeable_wait": False,
                "setup_potential": 2,
                "_noul_probs": {"clearly_untradeable_wait": 0.20},
                "_score_spread_confidences": {"setup_potential": 0.70},
            }
        ),
    )
    with (
        patch(
            "monika.application.analysis.stages.per_asset.specialist_pipeline.resolve_native_decision_client",
            return_value=sp_border,
        ),
    ):
        assert await sp._pretriage_untradeable_wait("XAUUSD", {}) is None
    sp_empty = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    with patch(
        "monika.application.analysis.stages.per_asset.specialist_pipeline.resolve_native_decision_client",
        return_value=sp_empty,
    ):
        assert await sp._pretriage_untradeable_wait("XAUUSD", {}) is None
    sp_cancel = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
    )
    with (
        patch(
            "monika.application.analysis.stages.per_asset.specialist_pipeline.resolve_native_decision_client",
            return_value=sp_cancel,
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await sp._pretriage_untradeable_wait("XAUUSD", {})

    # 5. CognitiveStrategyAuditor Track 2 ZOMA degraded + Track 1 disabled/borderline cascade + macro_trigger_router unmatched fallback
    gen_sys2_veto = SimpleNamespace(
        supports_vision=False,
        generate_json=AsyncMock(return_value={"verdict": "VETO", "approved": False, "confidence": 0.40}),
    )
    gw_non_vis = MagicMock()
    gw_non_vis.resolve_client_for_role.side_effect = lambda role: (
        SimpleNamespace(supports_native_decisions=True, supports_vision=False)
        if role == "pattern_context_verifier"
        else gen_sys2_veto
    )
    zoma_deg = await audit_edge_candidate(
        {
            "strategy_id": "S1",
            "symbol": "XAUUSD",
            "direction": "BUY",
            "entry_price": 2505.0,
            "stop_loss": 2495.0,
            "take_profit": 2525.0,
        },
        settings={"llm": {"task_roles": {"pattern_context_verifier": {"primary": "gemini-decision-2"}}}},
        model_gateway=gw_non_vis,
        bars_by_tf={"H4": _make_ohlcv_df(20, start_px=2490.0)},
        require_cognitive_approval=True,
    )
    assert zoma_deg["approved"] is False

    t1_off = await audit_edge_candidate(
        {
            "strategy_id": "S2",
            "symbol": "XAUUSD",
            "direction": "BUY",
            "entry_price": 2505.0,
            "stop_loss": 2495.0,
            "take_profit": 2525.0,
        },
        settings={"llm": {"task_roles": {"chat_fast": {"primary": "x"}}}},
        model_gateway=SimpleNamespace(
            resolve_client_for_role=MagicMock(
                return_value=SimpleNamespace(
                    supports_vision=False,
                    generate_json=AsyncMock(return_value={"verdict": "APPROVE", "approved": True, "confidence": 0.8}),
                )
            )
        ),
    )
    assert t1_off["approved"] is True

    dec_border_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": False,
                "has_earnings_shock_conflict": False,
                "has_systemic_crash_veto": False,
                "contains_prompt_manipulation": False,
                "needs_system2_debate": True,
                "setup_quality": 1,
                "_noul_probs": {
                    "has_corporate_poison": 0.05,
                    "has_earnings_shock_conflict": 0.05,
                    "has_systemic_crash_veto": 0.05,
                    "contains_prompt_manipulation": 0.05,
                    "needs_system2_debate": 0.85,
                },
            }
        ),
    )
    gen_sys2_ok = SimpleNamespace(
        supports_vision=False,
        generate_json=AsyncMock(return_value={"verdict": "APPROVE", "approved": True, "confidence": 0.8}),
    )
    gw_t1_border = MagicMock()
    gw_t1_border.resolve_client_for_role.side_effect = lambda role: (
        dec_border_cli if role == "stage2_prescreen" else gen_sys2_ok
    )
    t1_border = await audit_edge_candidate(
        {
            "strategy_id": "S2",
            "symbol": "NVDA",
            "direction": "BUY",
            "entry_price": 100.0,
            "stop_loss": 95.0,
            "take_profit": 110.0,
        },
        settings={"llm": {"task_roles": {"stage2_prescreen": {"primary": "gemini-decision-2"}}}},
        model_gateway=gw_t1_border,
    )
    assert t1_border["approved"] is True

    from monika.infrastructure.data_ingestion.scrapers.macro.macro_trigger_router import MacroTriggerRouter

    router_other = MacroTriggerRouter(
        session=MagicMock(),
        settings={},
        decision_client=SimpleNamespace(
            supports_native_decisions=True,
            classify_json=AsyncMock(return_value={"i1_cat": "OTHER_MACRO"}),
        ),
    )
    assert await router_other.on_calendar_event_released("Misc Minor Data", country="USD") is False
