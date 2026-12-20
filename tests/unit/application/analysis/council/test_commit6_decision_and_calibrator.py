"""Comprehensive unit & DB-backed tests for Commit 6:
- Unconditional deterministic calendar blackout (EQ_EARN ±24h & Tier-1 macro ±2h)
- Per-symbol 48h bounded news port + formatter
- 3-path LLM outage fallback cap (0.50x soft vs 0.0x strict) & ZOMA down_weight in shadow_telemetry
- Corrected ZOMA v2 D2 vs D1/unknown fast_approve thresholds
- Track 1 D2/Jev 0.75/0.25 DecisionEnsemble (selective + always_on + timeout renormalization + JSD escalation)
- Zero-migration Calibrator Producers 1 (NewsItem.metadata_json LEFT JOIN) & 2 (AssetAnalysis.specialist_biases_json)
- Shrunk-in-fold N>=50 & min_per_class>=10 calibrator gate
- Separate news_outcome_tighten key & BREAKING calibration directive
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.council._track1_decision_cascade import (
    format_bounded_symbol_news,
    run_track1_decision_cascade,
)
from monika.application.analysis.council.cognitive_strategy_auditor import audit_edge_candidate
from monika.application.analysis.prefetch.news_digest._classification_metadata import (
    apply_resolved_classification_item,
)
from monika.application.analysis.prefetch.news_digest.verification import NewsClassificationVerificationComponent
from monika.application.analysis.validators.chart_visual_auditor import _score_chart_answers
from monika.application.analytics.news_classification_tracker import (
    compute_and_apply_tier_calibration,
    resolve_pending_news_outcomes,
)
from monika.application.analytics.paper_tracker import PaperTracker
from monika.application.calibration.decision_calibrator import (
    DecisionModelCalibrator,
    _evaluate_shrunk_oos_brier_gate,
    get_decision_calibrator,
)
from monika.application.scheduler._edge_calendar_and_expiry import (
    check_deterministic_calendar_blackout,
    run_penta_calendar_and_cognitive_audit,
)
from monika.core.primitives.decision_ensemble import (
    DecisionEnsembleRuntimeConfig,
    resolve_ensemble_config,
)
from monika.domain.ports.analytics_store_port import NewsOutcomeRecord
from monika.infrastructure.database.models import (
    AssetAnalysis,
    EconomicCalendar,
    NewsClassificationOutcome,
    NewsItem,
)
from monika.infrastructure.database.repositories.analysis_data_repository import SqlAlchemyAnalysisDataRepository
from monika.infrastructure.database.repositories.analytics_query_repository import SqlAlchemyAnalyticsQueryRepository
from monika.infrastructure.database.repositories.paper_tracker_repository import SqlAlchemyPaperTrackerRepository


@pytest.mark.asyncio
async def test_unconditional_calendar_blackout_blocks_even_when_cog_disabled(db_session: Any) -> None:
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    db_session.add_all(
        [
            EconomicCalendar(
                event_name="AAPL Q4 Earnings Release",
                currency="EQ_EARN",
                impact="high",
                event_time=now + timedelta(hours=6),
                fetched_at=now,
            ),
            EconomicCalendar(
                event_name="FOMC Interest Rate Decision",
                currency="USD",
                impact="high",
                event_time=now + timedelta(minutes=45),
                fetched_at=now,
            ),
        ]
    )
    await db_session.commit()

    # Equity blocked by EQ_EARN ±24h even when cognitive auditor is explicitly disabled
    runner_off = SimpleNamespace(settings={"analysis": {"cognitive_auditor": {"enabled": False}}})
    sig_eq = SimpleNamespace(
        strategy_id="connors_rsi2_equity",
        symbol="#AAPL.US",
        direction="buy",
        rationale="oversold",
        meta={},
    )
    blocked_eq, meta_eq = await run_penta_calendar_and_cognitive_audit(
        runner_off,
        db_session,
        sig=sig_eq,
        vals={"entry_price": 220.0, "stop_loss": 212.0, "take_profit": 236.0},
        sig_meta={},
        now_utc=now,
        penta_sleeves=frozenset({"connors_rsi2_equity", "london_gold_breakout", "index_ibs_pullback"}),
    )
    assert blocked_eq is True and meta_eq is None

    # Metals blocked by Tier-1 USD macro ±2h even when cognitive auditor disabled
    blk_xau, reason_xau = await check_deterministic_calendar_blackout(
        db_session, symbol="XAUUSD", strategy_id="london_gold_breakout", now_utc=now
    )
    assert blk_xau is True and "FOMC" in reason_xau

    # Unrelated equity without earnings passes cleanly
    blk_msft, _ = await check_deterministic_calendar_blackout(
        db_session, symbol="#MSFT.US", strategy_id="connors_rsi2_equity", now_utc=now
    )
    assert blk_msft is False

    # Fail closed on missing port or DB/port exception
    blk_none, reason_none = await check_deterministic_calendar_blackout(
        db_session, symbol="#MSFT.US", strategy_id="connors_rsi2_equity", now_utc=now, require_port=False
    )
    assert blk_none is True and "fail-closed" in reason_none

    bad_port = SimpleNamespace(get_economic_calendar=AsyncMock(side_effect=RuntimeError("db down")))
    blk_err, reason_err = await check_deterministic_calendar_blackout(
        db_session, symbol="XAUUSD", strategy_id="metals_donchian_trend", now_utc=now, macro_port=bad_port
    )
    assert blk_err is True and "RuntimeError" in reason_err


@pytest.mark.asyncio
async def test_recent_symbol_news_port_and_bounded_formatter(db_session: Any) -> None:
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    for idx in range(7):
        db_session.add(
            NewsItem(
                source="rss_test",
                title=f"AAPL headline #{idx} " + ("x" * 120),
                summary="details",
                url=f"https://example.com/aapl/{idx}",
                currency_tags="AAPL,USD",
                impact="HIGH",
                fetched_at=now - timedelta(hours=idx + 1),
            )
        )
    db_session.add(
        NewsItem(
            source="rss_test",
            title="AAPL future headline",
            summary="future",
            url="https://example.com/aapl/future",
            currency_tags="AAPL",
            impact="HIGH",
            fetched_at=now + timedelta(hours=2),
        )
    )
    await db_session.commit()

    repo = SqlAlchemyAnalysisDataRepository(db_session)
    rows = await repo.get_recent_symbol_news("#AAPL.US", since_utc=now - timedelta(hours=48), as_of=now, limit=5)
    assert len(rows) == 5
    assert all("future" not in r["title"] for r in rows)

    formatted = format_bounded_symbol_news(rows, max_items=5, max_chars=600)
    assert len(formatted) <= 5
    assert sum(len(s) for s in formatted) <= 600


@pytest.mark.asyncio
async def test_llm_outage_fallback_cap_and_zoma_down_weight_in_shadow_mode() -> None:
    # 1. model_gateway is None -> 0.50x soft vs 0.0x strict
    soft_no_gw = await audit_edge_candidate(
        {"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=None,
        require_cognitive_approval=False,
    )
    assert soft_no_gw["approved"] is True
    assert soft_no_gw["sizing_multiplier"] == pytest.approx(0.50)

    strict_no_gw = await audit_edge_candidate(
        {"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=None,
        require_cognitive_approval=True,
    )
    assert strict_no_gw["approved"] is False
    assert strict_no_gw["sizing_multiplier"] == 0.0

    # 2. effective_res is None -> 0.50x soft vs 0.0x strict
    failing_gw = MagicMock(resolve_client_with_fallback=MagicMock(return_value=None))
    soft_fail = await audit_edge_candidate(
        {"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=failing_gw,
        require_cognitive_approval=False,
    )
    assert soft_fail["status"] == "fallback_deterministic"
    assert soft_fail["approved"] is True
    assert soft_fail["sizing_multiplier"] == pytest.approx(0.50)

    # 3. ZOMA advisory_action == "down_weight" applies defensive rec_mult EVEN in shadow_telemetry mode
    dw_zoma = {
        "XAUUSD": {
            "status": "audited",
            "audit_degraded": False,
            "route": "FAST_VETO",
            "advisory_action": "down_weight",
            "recommended_risk_multiplier": 0.45,
            "p_max": 0.72,
            "decision_model": "gemini-decision-2",
            "decision_task_role": "track2_zoma_visual",
            "decision_probs": {"sr_wall_blocking": 0.72},
        }
    }
    bars = [
        {
            "timestamp": (datetime(2026, 11, 17, 0, 0, tzinfo=UTC) + timedelta(hours=i)).isoformat(),
            "open": 2650.0,
            "high": 2655.0,
            "low": 2645.0,
            "close": 2652.0,
            "volume": 100.0,
        }
        for i in range(12)
    ]
    with patch(
        "monika.application.analysis.council.cognitive_strategy_auditor.audit_charts_batch",
        AsyncMock(return_value=dw_zoma),
    ):
        dw_res = await audit_edge_candidate(
            {
                "symbol": "XAUUSD",
                "strategy_id": "london_gold_breakout",
                "direction": "BUY",
                "entry_price": 2660.0,
                "stop_loss": 2645.0,
                "take_profit": 2690.0,
            },
            settings={"analysis": {"zoma_visual_auditor": {"visual_conviction_sizing_mode": "shadow_telemetry"}}},
            model_gateway=failing_gw,
            bars_by_tf={"H1": bars},
        )
    assert dw_res["approved"] is True
    assert dw_res["verdict"] == "DOWN_WEIGHT"
    assert dw_res["status"] == "zoma_down_weight"
    assert dw_res["sizing_multiplier"] == pytest.approx(0.45)
    assert dw_res["decision_model"] == "gemini-decision-2"
    assert dw_res["decision_task_role"] == "track2_zoma_visual"

    # 4. ZOMA audit_degraded=True + failed System-2 -> 0.50x soft cap
    degraded_zoma = {
        "XAUUSD": {
            "status": "no_response",
            "audit_degraded": True,
            "route": "ESCALATE_SYSTEM2",
            "p_max": 1.0,
        }
    }
    with patch(
        "monika.application.analysis.council.cognitive_strategy_auditor.audit_charts_batch",
        AsyncMock(return_value=degraded_zoma),
    ):
        deg_res = await audit_edge_candidate(
            {
                "symbol": "XAUUSD",
                "strategy_id": "london_gold_breakout",
                "direction": "BUY",
                "entry_price": 2660.0,
                "stop_loss": 2645.0,
                "take_profit": 2690.0,
            },
            model_gateway=failing_gw,
            bars_by_tf={"H1": bars},
            require_cognitive_approval=False,
        )
    assert deg_res["approved"] is True
    assert deg_res["sizing_multiplier"] == pytest.approx(0.50)


@pytest.mark.asyncio
async def test_zoma_v2_d2_vs_d1_fast_approve_thresholds_and_telemetry() -> None:
    borderline_d2_raw = {
        "c1_sr_wall_blocking": 0.30,
        "c1_sl_wick_trap": 0.15,
        "c1_severe_chop_whipsaw": 0.10,
        "c1_htf_d1_h4_aligned": 0.60,  # >= 0.55 for D2, < 0.70 for D1/unknown
        "c1_needs_system2_review": 0.40,  # <= 0.45 for D2, > 0.35 for D1/unknown
        "c1_breakout_quality": 2.0,  # >= 1.75 on 0..3 scale
        "_score_spread_confidences": {"c1_breakout_quality": 0.70},
        "_bimodal_questions": [],
    }
    d2_out = _score_chart_answers(
        borderline_d2_raw,
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.50,
        telemetry={},
        resolved_model_id="gemini-decision-2",
    )
    assert d2_out["route"] == "FAST_APPROVE"
    assert d2_out["decision_model"] == "gemini-decision-2"
    assert d2_out["decision_task_role"] == "track2_zoma_visual"
    assert d2_out["decision_probs"]["htf_d1_h4_aligned"] == pytest.approx(0.60)

    # Same scores under D1 or unknown model MUST fail closed to ESCALATE_SYSTEM2
    d1_out = _score_chart_answers(
        borderline_d2_raw,
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.50,
        telemetry={},
        resolved_model_id="gemini-decision-1",
    )
    unk_out = _score_chart_answers(
        borderline_d2_raw,
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.50,
        telemetry={},
        resolved_model_id=None,
    )
    assert d1_out["route"] == "ESCALATE_SYSTEM2"
    assert unk_out["route"] == "ESCALATE_SYSTEM2"


@pytest.mark.asyncio
async def test_track1_decision_ensemble_defaults_timeout_renorm_and_jsd_escalation() -> None:
    default_cfg = DecisionEnsembleRuntimeConfig()
    assert default_cfg.primary_weight == pytest.approx(0.75)
    assert default_cfg.secondary_weight == pytest.approx(0.25)
    assert default_cfg.jsd_escalation_threshold == pytest.approx(0.12)
    assert default_cfg.smoothing_alpha == pytest.approx(0.05)

    resolved_cfg = resolve_ensemble_config({"llm": {"decision_ensemble": {}}})
    assert resolved_cfg.primary_weight == pytest.approx(0.75)
    assert resolved_cfg.secondary_weight == pytest.approx(0.25)

    # Always-on mode with slow secondary -> timeout renormalizes cleanly to primary 1.00 and counts telemetry
    primary_clean = SimpleNamespace(
        model="gemini-decision-2",
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.05,
                "has_earnings_shock_conflict": 0.04,
                "has_systemic_crash_veto": 0.03,
                "needs_system2_debate": 0.12,
                "contains_prompt_manipulation": 0.02,
                "setup_quality": 2.8,
                "_score_spread_confidences": {"setup_quality": 0.90},
            }
        ),
    )

    async def _slow_secondary(**_kw: Any) -> dict[str, Any]:
        await asyncio.sleep(0.5)
        return {"has_corporate_poison": 0.10}

    sec_slow = SimpleNamespace(model="opencode/jev-1.13-free", classify_json=AsyncMock(side_effect=_slow_secondary))
    gw = MagicMock()
    settings_always = {
        "llm": {
            "decision_ensemble": {
                "enabled": True,
                "mode": "always_on",
                "secondary_timeout_seconds": 0.2,
            }
        }
    }
    res_to = await run_track1_decision_cascade(
        candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        settings=settings_always,
        model_gateway=gw,
        macro_brief={"macro_regime": "RISK_ON"},
        telemetry={"rsi2": 4.2},
        sizing_mode="shadow_telemetry",
        recent_symbol_news=[{"title": "AAPL services growth steady", "impact": "LOW"}],
        primary_client=primary_clean,
        secondary_client=sec_slow,
    )
    assert res_to is not None
    assert res_to["status"] == "system1_fast_approve"
    assert res_to["decision_model"] == "gemini-decision-2"
    assert res_to["decision_task_role"] == "track1_quant_audit"
    assert res_to["ensemble_telemetry"]["secondary_timeout_renormalized"] == 1

    # Selective uncertainty + JSD disagreement -> escalates to System-2 (returns None)
    primary_uncertain = SimpleNamespace(
        model="gemini-decision-2",
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.12,  # inside [0.10, 0.90] -> triggers secondary
                "has_earnings_shock_conflict": 0.04,
                "has_systemic_crash_veto": 0.03,
                "needs_system2_debate": 0.10,
                "contains_prompt_manipulation": 0.01,
                "setup_quality": 2.6,
            }
        ),
    )
    sec_disagree = SimpleNamespace(
        model="opencode/jev-1.13-free",
        classify_json=AsyncMock(
            return_value={
                "has_corporate_poison": 0.95,  # sharp JSD disagreement with primary 0.12
                "has_earnings_shock_conflict": 0.05,
                "has_systemic_crash_veto": 0.05,
                "needs_system2_debate": 0.10,
            }
        ),
    )
    res_jsd = await run_track1_decision_cascade(
        candidate={"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        settings={"llm": {"decision_ensemble": {"enabled": True, "mode": "selective_uncertainty"}}},
        model_gateway=gw,
        macro_brief={},
        telemetry={},
        sizing_mode="shadow_telemetry",
        primary_client=primary_uncertain,
        secondary_client=sec_disagree,
    )
    assert res_jsd is None


@pytest.mark.asyncio
async def test_zero_migration_calibrator_producers_and_shrunk_n50_calibrator(db_session: Any) -> None:
    # Producer 1: NewsItem.metadata_json -> LEFT JOIN -> evaluate_pending_news_outcomes -> calibrator
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    news_row = NewsItem(
        source="rss_test",
        title="CPI jumps unexpectedly",
        summary="Hot print",
        url="https://example.com/cpi",
        currency_tags="USD",
        metadata_json=json.dumps({"existing_key": "keep_me"}),
        fetched_at=now - timedelta(hours=4),
    )
    fake_clf = SimpleNamespace(resolved_model="gemini-decision-2")
    assert (
        apply_resolved_classification_item(
            news_row,
            {"impact": "HIGH", "confidence": 0.88, "sentiments": ["BULLISH_USD"], "currencies": ["USD"]},
            fake_clf,
        )
        is True
    )
    parsed_meta = json.loads(news_row.metadata_json or "{}")
    assert parsed_meta["existing_key"] == "keep_me"
    assert parsed_meta["decision_confidence"] == pytest.approx(0.88)
    assert parsed_meta["decision_model"] == "gemini-decision-2"

    db_session.add(news_row)
    await db_session.flush()
    db_session.add(
        NewsClassificationOutcome(
            news_item_id=news_row.id,
            symbol_checked="EURUSD",
            classified_impact="HIGH",
            classified_at=now - timedelta(hours=3),
            price_at_classification=1.0800,
        )
    )
    await db_session.commit()

    q_repo = SqlAlchemyAnalyticsQueryRepository()
    pending = await q_repo.list_pending_news_outcomes(classified_before=now, tx=db_session)
    assert len(pending) == 1
    assert pending[0].confidence == pytest.approx(0.88)
    assert pending[0].model_name == "gemini-decision-2"

    # End-to-end evaluate_pending_news_outcomes records observation into DecisionModelCalibrator & saves to store
    global_cal = get_decision_calibrator()
    global_cal.clear()
    fake_eval_store = SimpleNamespace(
        list_pending_news_outcomes=AsyncMock(return_value=pending),
        get_news_window_price_extrema=AsyncMock(return_value=(1.0950, 1.0790, 1.0920)),
        get_latest_atr_json=AsyncMock(return_value=None),
        get_latest_h4_atr_json=AsyncMock(return_value=None),
        resolve_news_outcome=AsyncMock(),
        commit_tx=AsyncMock(),
    )
    with patch.object(global_cal, "save_to_store", AsyncMock()) as mock_save:
        resolved_cnt = await resolve_pending_news_outcomes(db_session, store=fake_eval_store)
    assert resolved_cnt == 1
    assert mock_save.await_count == 1
    obs_snap = global_cal.snapshot().get("__observations__", {})
    assert "gemini-decision-2|news_classification|impact" in obs_snap
    global_cal.clear()

    # Producer 2: AssetAnalysis.specialist_biases_json -> PaperTrackerStorePort -> PaperTracker enrichment
    analysis = AssetAnalysis(
        symbol="XAUUSD",
        generated_at=now,
        decision="buy",
        confidence=0.82,
        entry_zone='{"type":"market","price":2650.0}',
        price_at_analysis=2650.0,
        stop_loss=2630.0,
        take_profit=2690.0,
        invalidation="sl",
        rationale="test",
        decision_source="edge_registry",
        source_strategy_id="london_gold_breakout",
        specialist_biases_json=json.dumps(
            {
                "cognitive_audit": {
                    "decision_model": "gemini-decision-2",
                    "decision_task_role": "track2_zoma_visual",
                    "decision_probs": {"sr_wall_blocking": 0.12},
                }
            }
        ),
    )
    db_session.add(analysis)
    await db_session.commit()

    pt_repo = SqlAlchemyPaperTrackerRepository()
    biases = await pt_repo.get_analysis_specialist_biases(analysis.id, tx=db_session)
    assert biases is not None and biases["cognitive_audit"]["decision_task_role"] == "track2_zoma_visual"

    tracker = PaperTracker(settings={}, store=pt_repo)
    closed_dict: dict[str, Any] = {"analysis_id": analysis.id, "symbol": "XAUUSD", "pnl_pct": 1.2}
    await tracker._enrich_closed_with_decision_meta(db_session, closed_dict)
    assert closed_dict["decision_model"] == "gemini-decision-2"
    assert closed_dict["decision_task_role"] == "track2_zoma_visual"
    assert closed_dict["decision_probs"] == {"sr_wall_blocking": 0.12}

    # Shrunk-in-fold N>=50 & min_per_class>=10 calibrator checks
    cal = DecisionModelCalibrator()
    # N < 50 stays raw
    small_p = [0.85 if i % 2 == 0 else 0.15 for i in range(40)]
    small_y = [1 if i % 2 == 0 else 0 for i in range(40)]
    small_entry = cal.fit("gemini-decision-2", "track1_quant_audit", "has_corporate_poison", small_p, small_y)
    assert small_entry.active_method == "raw"

    # N >= 60 but < 10 negatives in train fold -> degenerate class balance stays raw
    imb_p = [0.85] * 55 + [0.15] * 5
    imb_y = [1] * 55 + [0] * 5
    imb_gate = _evaluate_shrunk_oos_brier_gate(imb_p, imb_y)
    assert imb_gate["calibration_active"] is False
    assert imb_gate["reason"] == "degenerate_class_balance"

    # N = 80 strongly miscalibrated (overconfident inverted/shifted) balanced dataset -> activates shrunk calibrator
    probs_80: list[float] = []
    outs_80: list[int] = []
    for i in range(80):
        if i % 2 == 0:
            probs_80.append(0.95)
            outs_80.append(1 if (i % 4 == 0) else 0)  # true freq 0.50 vs raw 0.95 -> huge Brier improvement
        else:
            probs_80.append(0.05)
            outs_80.append(1 if (i % 8 == 1) else 0)  # true freq 0.25 vs raw 0.05
    fit_entry = cal.fit("gemini-decision-2", "track1_quant_audit", "has_corporate_poison", probs_80, outs_80)
    assert fit_entry.active_method in ("platt", "isotonic_pav")
    assert fit_entry.shrinkage_weight == pytest.approx(80.0 / 130.0, rel=1e-4)
    cal_val = cal.calibrate("gemini-decision-2", "track1_quant_audit", "has_corporate_poison", 0.95)
    assert 0.50 <= cal_val < 0.95  # shrunk away from overconfident 0.95!

    # Snapshot round-trip preserves shrinkage_weight
    snap = cal.snapshot()
    cal2 = DecisionModelCalibrator()
    assert cal2.load_snapshot(snap) == 1
    assert cal2.calibrate("gemini-decision-2", "track1_quant_audit", "has_corporate_poison", 0.95) == cal_val


@pytest.mark.asyncio
async def test_news_outcome_tighten_separate_key_and_breaking_directive(db_session: Any) -> None:
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    # BREAKING directive emitted when >= 8 BREAKING outcomes have < 40% match rate
    rows = [NewsOutcomeRecord(i, "EURUSD", "BREAKING", now, 1.08, 1.0801, 0.01, i == 0, now) for i in range(10)] + [
        NewsOutcomeRecord(100 + i, "EURUSD", "HIGH", now, 1.08, 1.09, 0.90, True, now) for i in range(8)
    ]
    fake_store = SimpleNamespace(
        list_resolved_news_outcomes=AsyncMock(return_value=rows),
        upsert_config_value=AsyncMock(),
    )
    res = await compute_and_apply_tier_calibration(None, days_back=21, store=fake_store)
    assert any("BREAKING tier was confirmed" in d for d in res["directives"])

    # Outcome-corroborated anomaly writes news_outcome_tighten (not news_auto_tighten) and verification reads BOTH
    cfg_map: dict[str, str] = {"news_auto_tighten": "0", "news_outcome_tighten": "1"}
    fake_data_port = SimpleNamespace(
        get_system_config=AsyncMock(side_effect=lambda k: cfg_map.get(k)),
        set_system_config=AsyncMock(side_effect=lambda k, v: cfg_map.__setitem__(k, v)),
        get_recent_breaking_news_titles=AsyncMock(return_value=[]),
    )
    ver = NewsClassificationVerificationComponent()
    ver.settings = {}
    fake_news = SimpleNamespace(
        id=1,
        title="Routine central bank remarks",
        summary="",
        fetched_at=now - timedelta(minutes=10),
        currency_tags="USD",
    )
    item_res = {
        "index": 1,
        "impact": "BREAKING",
        "confidence": 0.95,
        "surprise_magnitude": "large",
        "currencies": ["USD"],
        "sentiments": [],
    }
    with patch(
        "monika.application.analysis.prefetch.news_digest.verification.get_analysis_data_port",
        return_value=fake_data_port,
    ):
        validated = await ver._validate_classification_batch(
            db_session, [item_res], [fake_news], now, [], {"count": 0, "max": 8}, {}
        )
    assert validated[0]["impact"] == "HIGH"
    assert validated[0]["_downgraded_reason"] == "auto_tightening_active"
