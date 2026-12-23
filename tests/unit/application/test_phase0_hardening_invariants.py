"""Phase 0 Hardening Regression Tests (D1-D13 invariants)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from monika.application.analysis.calculators.timesfm_alpha import TimesFMAlphaCalculator
from monika.application.analysis.stages.preflight_gate import (
    ACTIVE_SPREAD_HARD_CEILINGS,
    EMPIRICAL_ACTIVE_MEDIANS,
)
from monika.application.scheduler._edge_calendar_and_expiry import check_deterministic_calendar_blackout
from monika.core.config._strategy_profile_catalog import HYPER_FORTRESS_9_UNIVERSE, STRATEGY_PROFILES
from monika.core.config.profile_applicator import _DECISION_MICRO_ROLES
from monika.core.risk.sleeve_policy import SLEEVE_POLICIES
from monika.domain.risk.timesfm_math import evaluate_causal_wf_decision
from monika.infrastructure.llm.rate_limiting._payload_pacing import compute_payload_qps_and_pace_wait
from monika.infrastructure.ml.timesfm.engine import TimesFMEngine


def test_phase0_d1_d2_d3_d4_d6_d10_invariants() -> None:
    # D2: E8 exit_style matches calibrated hyper_fortress_9 catalog
    e8_cat = STRATEGY_PROFILES["hyper_fortress_9"].strategies["equity_gap_fade_bear_short"]["exit_style"]
    assert e8_cat == "equity_intraday_eod"
    assert SLEEVE_POLICIES["equity_gap_fade_bear_short"].exit_mode == "equity_sma5_d1"

    # D4: index_ibs_pullback reaches its dedicated branch when defensive_only_strategies is cleared
    ok, mult, reason = evaluate_causal_wf_decision(
        strategy_id="index_ibs_pullback",
        frame_metrics={"dt_ens3": 1.95, "d1_ens3": 0.0, "vr_ens2": 2.20, "clean_sota_score": -1.0},
        prior_scores=[],
        gate_cfg={},
        sizing_cfg={"defensive_only_strategies": []},
    )
    assert ok is True and mult == 0.50 and reason == "index_ibs_extreme_vol"

    # D4: TimesFMEngine defaults to sota_4expert_pool
    eng = TimesFMEngine(settings={})
    assert eng.representation == "sota_4expert_pool"

    # D4: TimesFMAlphaCalculator preserves raw_drift_atr from sota_meta when q50 == current_price
    q_zero = {"q10": [2480.0], "q50": [2500.0], "q90": [2530.0]}
    res_atr = TimesFMAlphaCalculator.calculate_skew_from_quantiles(
        q_zero, current_price=2500.0, sota_meta={"raw_drift_atr": 2.0, "baseline_atr": 25.0}
    )
    assert res_atr["valid"] is True and res_atr["drift_pct"] == pytest.approx(2.0, abs=1e-3)
    res_pct = TimesFMAlphaCalculator.calculate_skew_from_quantiles(
        q_zero, current_price=2500.0, sota_meta={"raw_drift_pct": 1.25}
    )
    assert res_pct["drift_pct"] == pytest.approx(1.25, abs=1e-3)

    # D5: predict_batch_contexts uses native predict_batch when available and falls back cleanly
    class _BatchModel:
        def predict_batch(self, *, contexts: list[np.ndarray], horizon: int, return_quantiles: bool) -> list[int]:
            assert horizon == 6 and return_quantiles is True
            return [len(c) for c in contexts]

    class _SeqModel:
        def predict(self, *, context: np.ndarray, horizon: int, return_quantiles: bool) -> int:
            return len(context) + horizon

    ctxs = [np.ones(16), np.ones(32)]
    assert TimesFMEngine.predict_batch_contexts(None, ctxs) == []
    assert TimesFMEngine.predict_batch_contexts(_BatchModel(), []) == []
    assert TimesFMEngine.predict_batch_contexts(_BatchModel(), ctxs, horizon=6) == [16, 32]
    assert TimesFMEngine.predict_batch_contexts(_SeqModel(), ctxs, horizon=4) == [20, 36]

    # D6: All 13 Decision Model roles are protected in _DECISION_MICRO_ROLES
    assert len(_DECISION_MICRO_ROLES) >= 13
    for role in ("adjudication_verifier", "adversarial_check", "fundamental_verifier", "stage2_prescreen"):
        assert role in _DECISION_MICRO_ROLES

    # D7: Per-key payload pacing scales down cleanly with pool_size
    _, wait_1 = compute_payload_qps_and_pace_wait(
        payload_qps_until={},
        payload_last_dispatch={("gemini-decision-2", "fp1"): 100.0},
        canon="gemini-decision-2",
        payload_fingerprint="fp1",
        payload_pacing_seconds=0.25,
        now_mono=100.05,
        pool_size=1,
    )
    _, wait_25 = compute_payload_qps_and_pace_wait(
        payload_qps_until={},
        payload_last_dispatch={("gemini-decision-2", "fp1"): 100.0},
        canon="gemini-decision-2",
        payload_fingerprint="fp1",
        payload_pacing_seconds=0.25,
        now_mono=100.05,
        pool_size=25,
    )
    assert wait_1 == pytest.approx(0.20, abs=1e-4)
    assert wait_25 == 0.0

    # D10: All HYPER_FORTRESS_9_UNIVERSE symbols exist in EMPIRICAL_ACTIVE_MEDIANS & ACTIVE_SPREAD_HARD_CEILINGS
    missing_med = set(HYPER_FORTRESS_9_UNIVERSE) - set(EMPIRICAL_ACTIVE_MEDIANS)
    missing_ceil = set(HYPER_FORTRESS_9_UNIVERSE) - set(ACTIVE_SPREAD_HARD_CEILINGS)
    assert missing_med == set() and missing_ceil == set()


@pytest.mark.asyncio
async def test_phase0_d11_universal_calendar_blackout_fail_closed() -> None:
    # Custom/satellite strategies must NOT silently bypass macro calendar blackout when macro port is missing
    blocked, reason = await check_deterministic_calendar_blackout(
        None,
        symbol="XAUUSD",
        strategy_id="custom_sat_gold_breakout_v1",
        now_utc=datetime.now(timezone.utc),
        require_port=True,
    )
    assert blocked is True
    assert "fail-closed" in reason

    # Empty strategy_id still returns False
    blk_empty, _ = await check_deterministic_calendar_blackout(
        None,
        symbol="XAUUSD",
        strategy_id="",
        now_utc=datetime.now(timezone.utc),
        require_port=True,
    )
    assert blk_empty is False


def test_phase0_d1_d3_d13_source_wiring_invariants() -> None:
    sizing_src = Path("src/monika/application/execution/service/executors/_analysis_preflight_sizing.py").read_text(
        encoding="utf-8"
    )
    for sid in ("fx_yield_carry_jpy", "crypto_asymmetric_trend", "equity_gap_fade_bear_short", "london_gold_breakout"):
        assert f'"{sid}"' in sizing_src
    assert "timesfm_risk_multiplier" in sizing_src

    rgn_src = Path("src/monika/application/graph/nodes/risk_gate_node.py").read_text(encoding="utf-8")
    assert "timesfm_risk_multiplier" in rgn_src

    ppb_src = Path("src/monika/application/analytics/paper_position_book.py").read_text(encoding="utf-8")
    ol_src = Path("src/monika/application/analysis/memory/outcome_linker.py").read_text(encoding="utf-8")
    assert 'f"analysis:{int(trade.analysis_id)}"' in ppb_src
    assert 'f"analysis:{int(analysis_id)}"' in ol_src
