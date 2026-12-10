"""Property-based & unit tests for P5-C Logit Calibration Fortress & Bayesian EV Decay Guard."""

from __future__ import annotations

from decimal import Decimal
import json
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock

from hypothesis import given, settings as hyp_settings, strategies as st
import pytest

from monika.application.analysis.calculators.macro_regime_grounding import build_grounding_packet
from monika.application.calibration.confidence_calibrator import (
    calibrate_probability,
    compute_confidence_calibration,
    evaluate_oos_brier_gate,
    fit_isotonic_pav,
    fit_platt_scaling,
    get_calibrated_confidence,
)
from monika.core.risk.ev_rr_policy import (
    MACRO_COUNCIL_STRATEGY_ID,
    compute_bayesian_live_win_prob,
    resolve_effective_min_rr,
    resolve_effective_min_rr_float,
    validate_ev_positive_rr,
)
from monika.domain.ports.calibration_validation_store_port import ConfidenceOutcomeRecord
from monika.domain.risk.evaluators._council_risk_helpers import evaluate_min_rr_with_council


class _FakeCalStore:
    def __init__(self, records: list[ConfidenceOutcomeRecord], cfg: dict[str, str] | None = None) -> None:
        self.records = records
        self.cfg = cfg or {}

    async def list_confidence_calibration_outcomes(self, **_kwargs) -> list[ConfidenceOutcomeRecord]:
        return self.records

    async def get_system_config_value(self, key: str, tx=None) -> str | None:
        return self.cfg.get(key)


@given(raw=st.floats(allow_nan=True, allow_infinity=True))
@hyp_settings(max_examples=100)
def test_calibrate_probability_fails_closed_on_non_finite_and_bounds(raw: float) -> None:
    out = calibrate_probability(raw, platt_params=(1.5, 0.2))
    if not math.isfinite(raw):
        assert out == 0.0
    else:
        assert 0.0 <= out <= 1.0


@given(
    p1=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    p2=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    slope=st.floats(min_value=0.0, max_value=10.0, allow_nan=False, allow_infinity=False),
    intercept=st.floats(min_value=-5.0, max_value=5.0, allow_nan=False, allow_infinity=False),
)
@hyp_settings(max_examples=100)
def test_logit_platt_and_pav_monotonic_invariant(p1: float, p2: float, slope: float, intercept: float) -> None:
    lo, hi = min(p1, p2), max(p1, p2)
    c_lo = calibrate_probability(lo, platt_params=(slope, intercept), space="logit")
    c_hi = calibrate_probability(hi, platt_params=(slope, intercept), space="logit")
    assert c_lo <= c_hi

    # Even intentionally corrupted/decreasing PAV bins must become monotonic via running-max + linear interp
    corrupt_bins = [
        {"min_x": 0.2, "max_x": 0.3, "calibrated_prob": 0.60},
        {"min_x": 0.7, "max_x": 0.8, "calibrated_prob": 0.40},
    ]
    v_lo = calibrate_probability(lo, pav_bins=corrupt_bins)
    v_hi = calibrate_probability(hi, pav_bins=corrupt_bins)
    assert 0.0 <= v_lo <= v_hi <= 1.0


def test_platt_pav_filtering_and_oos_gate_branches() -> None:
    # Identity property in logit space: (1.0, 0.0) maps p -> p across interior [0.05..0.95]
    for p in (0.15, 0.50, 0.85):
        assert calibrate_probability(p, platt_params=(1.0, 0.0), space="logit") == pytest.approx(p, abs=1e-4)

    # Boolean / NaN / inf / string cleaned safely
    bad_confs = [True, float("nan"), 0.2, 0.3, 0.7, 0.8, 0.9]
    a, b = fit_platt_scaling(bad_confs, [0, 1, 0, 0, 1, 1, 1])
    assert a >= 0.0
    assert isinstance(b, float)
    assert calibrate_probability(float("nan")) == 0.0
    bad_scalar: object = "bad"
    assert calibrate_probability(bad_scalar) == 0.0

    # OOS gate insufficient data vs active PASS vs conservative_fallback FAIL
    assert evaluate_oos_brier_gate([0.7] * 10, [1] * 10)["calibration_active"] is False

    # Construct 40-trade monotonic increasing calibration curve where OOS raw overconfident fails vs PAV/Platt
    c_good = [0.60 if i % 2 == 0 else 0.90 for i in range(40)]
    y_good = [0 if i % 2 == 0 else 1 for i in range(40)]
    res_oos = evaluate_oos_brier_gate(c_good, y_good, min_oos=10)
    assert res_oos["calibration_active"] is True
    assert res_oos["active_method"] in ("isotonic_pav", "platt")


@pytest.mark.asyncio
async def test_compute_calibration_pnl_pct_market_reasons_and_active_gate() -> None:
    # Records containing invalid confidence & MARKET_OUTCOME_EXIT_REASONS + pnl_pct outcomes
    recs = [ConfidenceOutcomeRecord(float("nan"), "tp_hit", "trending", pnl_pct=1.0) for _ in range(5)]
    recs += [ConfidenceOutcomeRecord(0.75, "time_exit", "ranging", pnl_pct=-0.8) for _ in range(16)]
    store_insuff = _FakeCalStore(recs)
    # Total len >= 20, but valid after filtering is 16 < 20 -> insufficient_data
    res_ins = await compute_confidence_calibration(None, store=store_insuff)
    assert res_ins["status"] == "insufficient_data"

    # Full dataset exercising time_exit + pnl_pct + trailing_stop_win fallback (pnl_pct=None)
    recs_full = [ConfidenceOutcomeRecord(float("nan"), "tp_hit", "neutral", pnl_pct=1.0)]
    for _ in range(15):
        recs_full.append(ConfidenceOutcomeRecord(0.62, "time_exit", "neutral", pnl_pct=-1.0))
    for _ in range(15):
        recs_full.append(ConfidenceOutcomeRecord(0.85, "trailing_stop_win", "neutral", pnl_pct=None))
    store_full = _FakeCalStore(recs_full)
    res_full = await compute_confidence_calibration(None, store=store_full)
    assert res_full["status"] == "calibrated"
    assert res_full["platt_space"] == "logit"

    # Fail-closed when calibration_active is False in SystemConfig; active isotonic_pav vs platt when True
    cfg_inactive = {
        "calibration_model_params": json.dumps({"calibration_active": False, "platt_scaling": {"a": 2.0, "b": 2.0}})
    }
    assert await get_calibrated_confidence(object(), 0.85, store=_FakeCalStore([], cfg_inactive)) == 0.70
    assert await get_calibrated_confidence(None, float("nan")) == 0.0

    cfg_pav = {
        "calibration_model_params": json.dumps(
            {
                "calibration_active": True,
                "active_method": "isotonic_pav",
                "isotonic_pav_bins": [{"min_x": 0.7, "max_x": 0.9, "calibrated_prob": 0.66}],
                "regime_models": {
                    "trending": {
                        "calibration_active": True,
                        "active_method": "isotonic_pav",
                        "isotonic_pav_bins": [{"min_x": 0.7, "max_x": 0.9, "calibrated_prob": 0.74}],
                    }
                },
            }
        )
    }
    assert await get_calibrated_confidence(object(), 0.80, regime="trending", store=_FakeCalStore([], cfg_pav)) == 0.74

    # Regime lacks active method & falls back to raw PAV bins without platt_scaling
    cfg_fallback_pav = {
        "calibration_model_params": json.dumps(
            {
                "calibration_active": True,
                "isotonic_pav_bins": [{"min_x": 0.7, "max_x": 0.9, "calibrated_prob": 0.61}],
                "regime_models": {"trending": {"calibration_active": False}},
            }
        )
    }
    assert (
        await get_calibrated_confidence(object(), 0.80, regime="trending", store=_FakeCalStore([], cfg_fallback_pav))
        == 0.61
    )


@given(
    wins=st.integers(min_value=0, max_value=100),
    losses=st.integers(min_value=0, max_value=100),
)
@hyp_settings(max_examples=80)
def test_bayesian_beta_binomial_posterior_bounds(wins: int, losses: int) -> None:
    post = compute_bayesian_live_win_prob(Decimal("0.85"), live_wins=wins, live_losses=losses)
    assert Decimal("0") < post < Decimal("1")


def test_bayesian_ev_decay_guard_and_council_callers() -> None:
    # Fail closed on invalid prior or invalid counts
    assert compute_bayesian_live_win_prob(Decimal("0"), live_wins=1) == Decimal("0")
    assert compute_bayesian_live_win_prob(Decimal("1.2"), live_wins=1) == Decimal("0")
    assert compute_bayesian_live_win_prob(Decimal("0.85"), live_wins=-1) == Decimal("0")
    bad_loss: object = True
    assert compute_bayesian_live_win_prob(Decimal("0.85"), live_losses=bad_loss) == Decimal("0")

    cfg = {
        "trading": {
            "risk": {
                "min_rr_ratio": 1.5,
                "strategy_min_rr_overrides": {MACRO_COUNCIL_STRATEGY_ID: 0.25},
                "max_spread_to_tp_ratio": 0.06,
            }
        }
    }
    # Invalid negative counts fail closed to global 1.50
    assert resolve_effective_min_rr(cfg, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID, live_wins=-1) == Decimal("1.5")

    # Zero-Exception 1.50 R:R invariant: min_rr remains 1.50 regardless of deprecated overrides
    assert resolve_effective_min_rr_float(
        cfg, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID, live_wins=10, live_losses=1, prior_prob=Decimal("0.89")
    ) == pytest.approx(1.5)
    assert resolve_effective_min_rr(
        cfg, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID, live_wins=0, live_losses=10, prior_prob=Decimal("0.89")
    ) == Decimal("1.5")

    # Healthy 1.50+ R:R passes; sub-1.50 R:R and decayed live losses (< p_cal floor) reject fail-closed
    ok_healthy, _ = validate_ev_positive_rr(
        entry_price="100.0",
        stop_loss="90.0",
        take_profit="115.0",
        direction="buy",
        spread_cost="0.1",
        asset_class="Crypto",
        archetype_id="A2_RSI2_EXT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
        live_wins=0,
        live_losses=0,
    )
    assert ok_healthy is True

    ok_sub_rr, reason_sub_rr = validate_ev_positive_rr(
        entry_price="100.0",
        stop_loss="90.0",
        take_profit="105.0",
        direction="buy",
        spread_cost="0.1",
        asset_class="Crypto",
        archetype_id="A2_RSI2_EXT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
        live_wins=0,
        live_losses=0,
    )
    assert ok_sub_rr is False and "min_rr=1.5000" in reason_sub_rr

    ok_decayed, reason_decayed = validate_ev_positive_rr(
        entry_price="100.0",
        stop_loss="90.0",
        take_profit="115.0",
        direction="buy",
        spread_cost="0.1",
        asset_class="Crypto",
        archetype_id="A2_RSI2_EXT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
        live_wins=0,
        live_losses=10,
    )
    assert ok_decayed is False and "p_cal=" in reason_decayed

    # Evaluate via _council_risk_helpers with explicit live_wins/live_losses and precedents fallback
    sizing = SimpleNamespace(rr_ratio=0.50, entry_price=100.0, stop_loss=90.0, take_profit=105.0, direction="buy")
    ana_decayed = {
        "source_strategy_id": MACRO_COUNCIL_STRATEGY_ID,
        "decision_source": "hybrid_macro_council",
        "confluence_factors_json": json.dumps(
            {
                "macro_council_scorecard": {
                    "asset_class": "Crypto",
                    "archetype_id": "A2_RSI2_EXT_BUY",
                    "precedents_count": 10,
                    "precedents_win_rate": 0.0,
                }
            }
        ),
    }
    ok_gate, msg_gate = evaluate_min_rr_with_council(sizing, ana_decayed, cfg)
    assert ok_gate is False and "1.50" in msg_gate

    # Also test explicit live_wins/live_losses keys in scorecard (covers _council_risk_helpers L248)
    ana_explicit = {
        "source_strategy_id": MACRO_COUNCIL_STRATEGY_ID,
        "decision_source": "hybrid_macro_council",
        "confluence_factors_json": json.dumps(
            {
                "macro_council_scorecard": {
                    "asset_class": "Crypto",
                    "archetype_id": "A2_RSI2_EXT_BUY",
                    "live_wins": 0,
                    "live_losses": 10,
                }
            }
        ),
    }
    ok_exp, msg_exp = evaluate_min_rr_with_council(sizing, ana_explicit, cfg)
    assert ok_exp is False and "1.50" in msg_exp


@pytest.mark.asyncio
async def test_macro_regime_grounding_forwards_live_losses_and_emits_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    fake_setup = {
        "archetype_id": "A2_RSI2_EXT_BUY",
        "direction": "buy",
        "entry_price": 100.0,
        "stop_loss": 90.0,
        "take_profit": 115.0,
    }
    monkeypatch.setattr(
        "monika.application.analysis.calculators.macro_regime_grounding.detect_council_archetype",
        lambda *_a, **_kw: dict(fake_setup),
    )

    class _FakeAnalysisData:
        async def get_ohlcv_bars(self, *_a, **_kw):
            return []

    class _FakeMacroData:
        async def get_macro_metrics_by_type(self, *_a, **_kw):
            return []

        async def get_vix_series(self, *_a, **_kw):
            return []

        async def get_latest_dxy(self, *_a, **_kw):
            return []

        async def get_fear_greed_series(self, *_a, **_kw):
            return []

        async def get_cot_reports(self, *_a, **_kw):
            return []

        async def has_upcoming_high_impact_event(self, *_a, **_kw):
            return False

    monkeypatch.setattr(
        "monika.application.analysis.calculators.macro_regime_grounding.compute_macro_regime_pillars",
        lambda *_a, **_kw: {"macro_regime": "RISK_ON"},
    )

    cfg = {
        "trading": {
            "risk": {
                "min_rr_ratio": 1.5,
                "strategy_min_rr_overrides": {MACRO_COUNCIL_STRATEGY_ID: 0.25},
                "max_spread_to_tp_ratio": 0.06,
            }
        }
    }
    mem_losing = SimpleNamespace(
        list_settled_council_precedents=AsyncMock(return_value=[{"was_profitable": False} for _ in range(10)])
    )
    analysis_port = _FakeAnalysisData()
    macro_port = _FakeMacroData()
    res_rej = await build_grounding_packet(
        symbol="BTCUSD",
        settings=cfg,
        decision_time_utc=datetime(2026, 6, 1, tzinfo=UTC),
        analysis_data=analysis_port,
        macro_data=macro_port,
        memory_store=mem_losing,
        spread_cost=0.1,
    )
    assert res_rej is None

    mem_winning = SimpleNamespace(
        list_settled_council_precedents=AsyncMock(return_value=[{"was_profitable": True} for _ in range(5)])
    )
    res_ok = await build_grounding_packet(
        symbol="BTCUSD",
        settings=cfg,
        decision_time_utc=datetime(2026, 6, 1, tzinfo=UTC),
        analysis_data=analysis_port,
        macro_data=macro_port,
        memory_store=mem_winning,
        spread_cost=0.1,
    )
    assert res_ok is not None
    assert res_ok["live_wins"] == 5
    assert res_ok["live_losses"] == 0
