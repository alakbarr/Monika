"""Phase 4 Unit Tests: Track A+ Macro Council Runner, 3-Probe Lie-Detector & Normalized vol_ratio (100% branch cov)."""

from __future__ import annotations

import pytest

from monika.application.analysis.council.macro_council_runner import (
    TrackACouncilRunner,
    build_debate_lie_detector_questions,
    build_normalized_vol_ratio_questions,
    compute_normalized_vol_ratio,
    evaluate_debate_lie_detector,
)
from monika.domain.risk.umre_regime import build_umre_snapshot


def test_normalized_vol_ratio_and_decision_questions() -> None:
    assert compute_normalized_vol_ratio(forecast_width_bps=571.0, baseline_60d_width_bps=580.0) == pytest.approx(0.9845)
    assert compute_normalized_vol_ratio(forecast_width_bps=float("nan"), baseline_60d_width_bps=100.0) is None
    assert compute_normalized_vol_ratio(forecast_width_bps=100.0, baseline_60d_width_bps=0.0) is None
    assert compute_normalized_vol_ratio(forecast_width_bps=-1.0, baseline_60d_width_bps=100.0) is None
    qs_v = build_normalized_vol_ratio_questions()
    assert "regime_coherent" in qs_v and "risk_posture" in qs_v
    qs_l = build_debate_lie_detector_questions()
    assert "sl_tp_inversion_or_geometry_flaw" in qs_l


def test_debate_lie_detector_structural_gating() -> None:
    # Clean BUY passes
    ok, flags = evaluate_debate_lie_detector(
        verdict_action="BUY", p_fabricated=0.02, p_geometry_flaw=0.04, p_ignored_veto=0.01
    )
    assert ok is True and flags == []

    # WAIT verdict ignores geometry probe even if p_geometry_flaw >= 0.50
    ok_w, flags_w = evaluate_debate_lie_detector(
        verdict_action="WAIT", p_fabricated=0.02, p_geometry_flaw=0.80, p_ignored_veto=0.01
    )
    assert ok_w is True and flags_w == []

    # Violations detected on fabricated, geometry (BUY), ignored veto, and non-finite
    assert evaluate_debate_lie_detector(
        verdict_action="BUY", p_fabricated=0.95, p_geometry_flaw=0.01, p_ignored_veto=0.01
    ) == (
        False,
        ["fabricated_price_or_metric"],
    )
    assert evaluate_debate_lie_detector(
        verdict_action="SELL", p_fabricated=0.01, p_geometry_flaw=0.92, p_ignored_veto=0.01
    ) == (
        False,
        ["sl_tp_inversion_or_geometry_flaw"],
    )
    assert evaluate_debate_lie_detector(
        verdict_action="BUY", p_fabricated=0.01, p_geometry_flaw=0.01, p_ignored_veto=0.99
    ) == (
        False,
        ["ignored_desk_risk_veto"],
    )
    assert (
        evaluate_debate_lie_detector(
            verdict_action="BUY", p_fabricated=float("nan"), p_geometry_flaw=0.0, p_ignored_veto=0.0
        )[0]
        is False
    )


def test_track_a_council_runner_all_guards() -> None:
    calm = build_umre_snapshot(adx=28.0, trend_slope=0.5, vol_ratio=1.0, vix=16.0)
    elev = build_umre_snapshot(adx=28.0, trend_slope=0.5, vol_ratio=1.0, vix=22.0)
    shock = build_umre_snapshot(adx=28.0, trend_slope=-0.5, vol_ratio=2.2, vix=32.0)

    # Unknown archetype & UMRE veto
    assert (
        TrackACouncilRunner.evaluate_proposal(
            archetype_id="BAD",
            symbol="XAUUSD",
            direction="BUY",
            ema50=110.0,
            sma200=100.0,
            umre_snapshot=calm,
            forecast_width_bps=100.0,
            baseline_60d_width_bps=100.0,
        ).approved
        is False
    )
    assert (
        TrackACouncilRunner.evaluate_proposal(
            archetype_id="A1_METALS_PB",
            symbol="XAUUSD",
            direction="BUY",
            ema50=110.0,
            sma200=100.0,
            umre_snapshot=shock,
            forecast_width_bps=100.0,
            baseline_60d_width_bps=100.0,
        ).approved
        is False
    )

    # Invalid EMA/SMA & EMA50 vs SMA200 trend guards
    assert (
        TrackACouncilRunner.evaluate_proposal(
            archetype_id="A1_METALS_PB",
            symbol="XAUUSD",
            direction="BUY",
            ema50=0.0,
            sma200=100.0,
            umre_snapshot=calm,
            forecast_width_bps=100.0,
            baseline_60d_width_bps=100.0,
        ).approved
        is False
    )
    assert (
        TrackACouncilRunner.evaluate_proposal(
            archetype_id="A1_METALS_PB",
            symbol="XAUUSD",
            direction="BUY",
            ema50=95.0,
            sma200=100.0,
            umre_snapshot=calm,
            forecast_width_bps=100.0,
            baseline_60d_width_bps=100.0,
        ).approved
        is False
    )
    assert (
        TrackACouncilRunner.evaluate_proposal(
            archetype_id="A4_FX_MACRO",
            symbol="EURUSD",
            direction="SELL",
            ema50=105.0,
            sma200=100.0,
            umre_snapshot=calm,
            forecast_width_bps=100.0,
            baseline_60d_width_bps=100.0,
        ).approved
        is False
    )

    # Invalid vol_ratio & extreme vol_ratio veto
    assert (
        TrackACouncilRunner.evaluate_proposal(
            archetype_id="A1_METALS_PB",
            symbol="XAUUSD",
            direction="BUY",
            ema50=110.0,
            sma200=100.0,
            umre_snapshot=calm,
            forecast_width_bps=100.0,
            baseline_60d_width_bps=0.0,
        ).approved
        is False
    )
    assert (
        TrackACouncilRunner.evaluate_proposal(
            archetype_id="A1_METALS_PB",
            symbol="XAUUSD",
            direction="BUY",
            ema50=110.0,
            sma200=100.0,
            umre_snapshot=calm,
            forecast_width_bps=250.0,
            baseline_60d_width_bps=100.0,
        ).approved
        is False
    )

    # Valid FULL_SIZE, HALF_SIZE, and Non-USD metals elevated boost
    d_full = TrackACouncilRunner.evaluate_proposal(
        archetype_id="A2_INDEX_TREND",
        symbol="US500",
        direction="BUY",
        ema50=110.0,
        sma200=100.0,
        umre_snapshot=calm,
        forecast_width_bps=100.0,
        baseline_60d_width_bps=100.0,
    )
    assert d_full.approved is True and d_full.size_multiplier == 1.0
    d_half = TrackACouncilRunner.evaluate_proposal(
        archetype_id="A4_FX_MACRO",
        symbol="EURUSD",
        direction="SELL",
        ema50=95.0,
        sma200=100.0,
        umre_snapshot=calm,
        forecast_width_bps=150.0,
        baseline_60d_width_bps=100.0,
    )
    assert d_half.approved is True and d_half.size_multiplier == 0.5
    d_metals = TrackACouncilRunner.evaluate_proposal(
        archetype_id="A1_METALS_PB",
        symbol="XAUEUR",
        direction="BUY",
        ema50=110.0,
        sma200=100.0,
        umre_snapshot=elev,
        forecast_width_bps=100.0,
        baseline_60d_width_bps=100.0,
    )
    assert d_metals.approved is True and d_metals.size_multiplier == 1.1
