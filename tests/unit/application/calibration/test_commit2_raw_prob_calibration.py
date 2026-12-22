"""Unit tests for Commit 2: raw-prob calibration, factual target gating, and live close learning."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analytics.paper_tracker import PaperTracker
from monika.application.calibration.decision_calibrator import (
    DecisionModelCalibrator,
    record_closed_trade_decision_outcomes,
    record_live_closed_position_learning,
    reset_decision_calibrator,
)
from monika.application.graph.nodes.risk_gate_node import _resolve_presized_lots_or_reject
from monika.core.primitives.decision_ensemble import (
    FACTUAL_HAZARD_DECISION_KEYS,
    OUTCOME_HAZARD_DECISION_KEYS,
    RollingBrierTracker,
    get_rolling_brier_tracker,
    resolve_calibration_target,
)
from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort


def test_resolve_calibration_target_guards_factual_detectors() -> None:
    for key in FACTUAL_HAZARD_DECISION_KEYS:
        assert resolve_calibration_target(key, 1) is None
        assert resolve_calibration_target(key, 0) is None
    for key in OUTCOME_HAZARD_DECISION_KEYS:
        assert resolve_calibration_target(key, 1) == 0
        assert resolve_calibration_target(key, 0) == 1
    assert resolve_calibration_target("custom_edge_signal", 1) == 1
    assert resolve_calibration_target("custom_edge_signal", 0) == 0


def test_record_closed_trade_decision_outcomes_prefers_raw_probs() -> None:
    cal = DecisionModelCalibrator()
    brier = RollingBrierTracker()
    trade = {
        "decision_model": "gemini-decision-2",
        "decision_task_role": "track1_quant_audit",
        "decision_probs": {"needs_system2_debate": 0.99},
        "decision_raw_probs": {
            "gemini-decision-2": {
                "has_corporate_poison": 0.05,
                "needs_system2_debate": 0.20,
                "bad_bool": True,
                "bad_nan": float("nan"),
            },
            "opencode/jev-1.13-free": {
                "needs_system2_debate": 0.30,
                "has_short_squeeze_catalyst": 0.02,
            },
            "invalid_entry": "not-a-dict",
        },
    }
    assert record_closed_trade_decision_outcomes(cal, brier, trade, y_win=1) is True
    snap = cal.snapshot()["__observations__"]
    assert "gemini-decision-2|track1_quant_audit|needs_system2_debate" in snap
    assert snap["gemini-decision-2|track1_quant_audit|needs_system2_debate"] == [[0.2, 0]]
    assert "opencode/jev-1.13-free|track1_quant_audit|needs_system2_debate" in snap
    assert "gemini-decision-2|track1_quant_audit|has_corporate_poison" not in snap
    assert "opencode/jev-1.13-free|track1_quant_audit|has_short_squeeze_catalyst" not in snap
    assert brier.get_samples("gemini-decision-2", "track1_quant_audit")[1] == [0]
    assert brier.get_samples("opencode/jev-1.13-free", "track1_quant_audit")[1] == [0]

    # Legacy fallback when decision_raw_probs is absent still gates factual keys
    cal2 = DecisionModelCalibrator()
    brier2 = RollingBrierTracker()
    legacy_trade = {
        "decision_model": "gemini-decision-2",
        "decision_task_role": "stage2_prescreen",
        "decision_probs": {
            "has_corporate_poison": 0.1,
            "is_counter_trend_trap": 0.4,
            "bad_bool": True,
        },
    }
    assert record_closed_trade_decision_outcomes(cal2, brier2, legacy_trade, y_win=1) is True
    snap2 = cal2.snapshot()["__observations__"]
    assert snap2["gemini-decision-2|stage2_prescreen|is_counter_trend_trap"] == [[0.4, 0]]
    assert "gemini-decision-2|stage2_prescreen|has_corporate_poison" not in snap2


def test_resolve_presized_lots_or_reject_all_branches() -> None:
    assert _resolve_presized_lots_or_reject(None, False, 0.25, None) == (0.25, None)
    assert _resolve_presized_lots_or_reject(None, False, 0.0, None)[1] == "missing_positive_lot_size"
    assert _resolve_presized_lots_or_reject(None, False, float("nan"), None)[1] == "missing_positive_lot_size"
    assert _resolve_presized_lots_or_reject(None, False, True, None)[1] == "missing_positive_lot_size"
    assert _resolve_presized_lots_or_reject(None, True, 0.0, RuntimeError("boom")) == (
        0.0,
        "presizing_error:RuntimeError",
    )
    assert _resolve_presized_lots_or_reject(None, True, 0.0, None)[1] == "presizing_zero_or_invalid_lots"
    assert _resolve_presized_lots_or_reject(
        SimpleNamespace(is_valid=False, recommended_lots=0.1, rejection_reason="margin_low"), True, 0.0, None
    ) == (0.0, "margin_low")
    assert (
        _resolve_presized_lots_or_reject(SimpleNamespace(recommended_lots=True), True, 0.0, None)[1]
        == "presizing_zero_or_invalid_lots"
    )
    assert (
        _resolve_presized_lots_or_reject(SimpleNamespace(recommended_lots=float("inf")), True, 0.0, None)[1]
        == "presizing_zero_or_invalid_lots"
    )
    assert _resolve_presized_lots_or_reject(SimpleNamespace(recommended_lots=0.15), True, 0.0, None) == (0.15, None)


@pytest.mark.asyncio
async def test_record_live_closed_position_learning_gates_unreconciled_and_saves_commit_false() -> None:
    reset_decision_calibrator()
    get_rolling_brier_tracker().clear()
    fake_store = MagicMock(spec=CalibrationValidationStorePort)
    fake_store.upsert_system_config_value = AsyncMock()
    fake_decay = MagicMock()
    fake_decay.save_to_db = AsyncMock()

    biases = json.dumps(
        {
            "cognitive_audit": {
                "decision_task_role": "track1_quant_audit",
                "decision_raw_probs": {"gemini-decision-2": {"needs_system2_debate": 0.25}},
            }
        }
    )
    analysis = SimpleNamespace(source_strategy_id="connors_rsi2_equity", specialist_biases_json=biases)

    from monika.core.container import get_container

    container = get_container()
    prev_cal_store = (
        container.get("calibration_validation_store") if container.has("calibration_validation_store") else None
    )
    container.register_instance("calibration_validation_store", fake_store)
    try:
        with patch(
            "monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor",
            return_value=fake_decay,
        ):
            # Unreconciled / unclaimed / non-finite must never record decision calibration
            await record_live_closed_position_learning(
                object(),
                analysis,
                SimpleNamespace(pnl=50.0, accounting_status="unreconciled_missing_deal"),
                claimed_close=True,
            )
            await record_live_closed_position_learning(
                object(), analysis, SimpleNamespace(pnl=50.0, accounting_status="ok"), claimed_close=False
            )
            await record_live_closed_position_learning(
                object(), analysis, SimpleNamespace(pnl=float("nan"), accounting_status="ok"), claimed_close=True
            )
            assert fake_store.upsert_system_config_value.await_count == 0

            # Valid reconciled close persists with commit=False
            await record_live_closed_position_learning(
                object(), analysis, SimpleNamespace(pnl=100.0, accounting_status="ok"), claimed_close=True
            )
            assert fake_store.upsert_system_config_value.await_count == 1
            call_kwargs = fake_store.upsert_system_config_value.await_args.kwargs
            assert call_kwargs["commit"] is False
            saved_payload = json.loads(fake_store.upsert_system_config_value.await_args.args[1])
            assert "__rolling_brier__" in saved_payload
            # Only the 1 valid reconciled finite close reaches StrategyDecayMonitor (unreconciled/unclaimed/NaN gated)
            assert fake_decay.record_trade_outcome.call_count == 1

            # Invalid JSON / missing cognitive_audit fail safely
            await record_live_closed_position_learning(
                object(),
                SimpleNamespace(source_strategy_id=None, specialist_biases_json="{bad"),
                SimpleNamespace(pnl=10.0, accounting_status="ok"),
                claimed_close=True,
            )
            await record_live_closed_position_learning(
                object(),
                SimpleNamespace(source_strategy_id=None, specialist_biases_json="{}"),
                SimpleNamespace(pnl=10.0, accounting_status="ok"),
                claimed_close=True,
            )
            await record_live_closed_position_learning(
                object(),
                SimpleNamespace(source_strategy_id=None, specialist_biases_json=None),
                SimpleNamespace(pnl=10.0, accounting_status="ok"),
                claimed_close=True,
            )
    finally:
        if prev_cal_store is not None:
            container.register_instance("calibration_validation_store", prev_cal_store)
    reset_decision_calibrator()
    get_rolling_brier_tracker().clear()


@pytest.mark.asyncio
async def test_paper_tracker_enrich_propagates_raw_probs_even_when_probs_present() -> None:
    fake_store = MagicMock()
    fake_store.get_analysis_specialist_biases = AsyncMock(
        return_value={
            "cognitive_audit": {
                "decision_model": "gemini-decision-2",
                "decision_task_role": "track1_quant_audit",
                "decision_probs": {"needs_system2_debate": 0.1},
                "decision_raw_probs": {"gemini-decision-2": {"needs_system2_debate": 0.22}},
            }
        }
    )
    tracker = PaperTracker(store=fake_store)
    closed_item = {"analysis_id": 42, "decision_probs": {"needs_system2_debate": 0.1}}
    await tracker._enrich_closed_with_decision_meta(object(), closed_item)
    assert closed_item["decision_raw_probs"] == {"gemini-decision-2": {"needs_system2_debate": 0.22}}
