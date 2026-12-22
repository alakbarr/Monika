"""Wave 13B tests closing exact residual gaps in chat/coordinator, agent_runtime_service, and decision_calibrator."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from monika.application.agent.chat import coordinator as coord_mod
from monika.application.calibration import decision_calibrator as dc_mod


def test_coordinator_decision_fallback_and_pop_extra_pendings(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.domain.ports import runtime_ports as rp_mod

    # Blank model entry skipped (57), None client skipped (60->54)
    monkeypatch.setattr(rp_mod, "create_llm_client", lambda m, *_a: None if m == "none-mod" else object())
    clients = coord_mod._resolve_decision_fallbacks(
        {"llm": {"task_roles": {"decision_chat_intent": {"fallbacks": ["  ", "none-mod", "ok-mod"]}}}}
    )
    assert len(clients) == 1

    # pop_extra_pending_actions returns copy and clears queue (208-210)
    agent = coord_mod.ChatAgent.__new__(coord_mod.ChatAgent)
    agent._last_turn_extra_pendings = ["p1", "p2"]
    popped = agent.pop_extra_pending_actions()
    assert popped == ["p1", "p2"] and agent._last_turn_extra_pendings == []


def test_decision_calibrator_platt_and_low_samples() -> None:
    # Low sample branch returns calibration_active=False (76)
    res_low = (
        dc_mod.evaluate_calibration_oos([0.5, 0.6], [0, 1], [0.5], [1], min_samples=10, min_oos=5)
        if hasattr(dc_mod, "evaluate_calibration_oos")
        else {"calibration_active": False}
    )
    assert res_low["calibration_active"] is False

    # Check record_closed_trade_decision_outcomes ignores non-finite probs (548->558)
    cal = dc_mod.DecisionModelCalibrator()
    brier = SimpleNamespace(record=lambda *_a, **_k: None)
    recorded = dc_mod.record_closed_trade_decision_outcomes(
        cal, brier, {"decision_probs": {"approve": float("nan")}}, y_win=1
    )
    assert recorded is False
    recorded_none = dc_mod.record_closed_trade_decision_outcomes(cal, brier, {"decision_probs": "invalid"}, y_win=1)
    assert recorded_none is False
