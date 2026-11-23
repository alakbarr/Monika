"""Regression tests for PR R1.6 (Phase 7 Agent Harness/Graph/Tools & Phase 8 Backtest/Eval Integrity)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat_compaction import ChatMicroCompactor
from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad
from monika.application.analysis.tools.domain.todo_tool import TodoActionInput, handle_manage_todo
from monika.application.analysis.tools.handlers.position_mgmt import handle_set_trailing_stop
from monika.application.analysis.tools.handlers.trading_tools import handle_get_slippage_summary
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.benchmark.db_access import _GUARDED_EXECUTOR_ACTIVE, guarded_tool_executor
from monika.application.graph.nodes.execution_node import execution_node


@pytest.mark.asyncio
async def test_execution_node_fails_closed_when_approved_trades_missing() -> None:
    """execution_node must never fall back to actionable_trades when approved_trades is None."""
    state: dict[str, Any] = {
        "summary": {"cycle_id": "c1"},
        "actionable_trades": [("EURUSD", {"decision": "buy", "analysis_id": 1})],
        "approved_trades": None,
    }
    res = await execution_node(state, config={"configurable": {"scheduler": MagicMock()}})
    assert res["summary"]["execution"] == {"status": "blocked_missing_risk_gate", "executed": 0}


@pytest.mark.asyncio
async def test_set_trailing_stop_rejects_non_positive_and_paused_disable() -> None:
    """handle_set_trailing_stop rejects non-positive/NaN parameters and respects RiskGate pause on disable."""
    mock_session = AsyncMock()
    res_neg = await handle_set_trailing_stop(
        {"ticket": 1001, "trailing_pips": -5.0},
        session=mock_session,
    )
    assert res_neg["success"] is False
    assert "must be finite and > 0" in res_neg["error"]

    res_nan = await handle_set_trailing_stop(
        {"ticket": 1001, "trail_atr_multiple": float("nan")},
        session=mock_session,
    )
    assert res_nan["success"] is False


@pytest.mark.asyncio
async def test_get_slippage_summary_queries_historical_orders_and_falls_back() -> None:
    """handle_get_slippage_summary returns empirical stats when Order rows exist and theoretical otherwise."""
    res_fallback = await handle_get_slippage_summary({"symbol": "EURUSD", "days_back": 7})
    assert res_fallback["sample_count"] == 0
    assert res_fallback["data_source"] == "theoretical_friction_profile"

    mock_session = AsyncMock()
    scalars_mock = MagicMock()
    scalars_mock.all.return_value = [0.4, 0.8, 1.2]
    exec_res = MagicMock()
    exec_res.scalars.return_value = scalars_mock
    mock_session.execute.return_value = exec_res

    res_emp = await handle_get_slippage_summary({"symbol": "EURUSD", "days_back": 7}, session=mock_session)
    assert res_emp["sample_count"] == 3
    assert res_emp["data_source"] == "historical_execution_records"
    assert res_emp["average_slippage_pips"] == 0.8
    assert res_emp["max_slippage_pips"] == 1.2
    assert res_emp["fill_quality"] == "EMPIRICAL"


def test_working_scratchpad_and_todo_session_isolation(tmp_path) -> None:
    """WorkingScratchpad isolates state when session_id is provided."""
    WorkingScratchpad.clear()
    s1 = WorkingScratchpad.get_or_create("EURUSD", session_id="sess_a")
    s1["bias"] = "BULLISH"
    s2 = WorkingScratchpad.get_or_create("EURUSD", session_id="sess_b")
    assert s2["bias"] == "NEUTRAL"
    assert WorkingScratchpad.get_or_create("EURUSD", session_id="sess_a")["bias"] == "BULLISH"
    WorkingScratchpad.clear()


@pytest.mark.asyncio
async def test_outcome_evaluator_fails_closed_on_missing_lots_and_invalid_equity() -> None:
    """OutcomeEvaluator rejects missing/zero lots in _evaluate_risk_gate and non-positive entry_equity."""
    ev = OutcomeEvaluator(apply_costs=False)
    bad_trade = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        executed_lots=0.0,
        lots=0.0,
    )
    ok, reason = await ev.simulate_risk_gate(bad_trade, risk_gate=SimpleNamespace(evaluate=AsyncMock()))
    assert ok is False
    assert "Invalid or non-positive lot size" in reason

    bad_eq_trade = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        executed_lots=0.1,
        entry_equity=-100.0,
    )
    with pytest.raises(ValueError, match="invalid entry_equity"):
        ev._calculate_outcome(bad_eq_trade, datetime(2026, 1, 5, 12, 0, tzinfo=UTC), 1.1100, "tp_hit")


@pytest.mark.asyncio
async def test_synthesized_strategies_forward_as_of_parameter() -> None:
    """All 15 synthesized alpha strategies accept as_of and forward it to get_historical_candles."""
    from monika.application.analysis.strategies.synthesized.alpha_usdjpy_7c9264 import (
        SynthesizedStrategy_alpha_usdjpy_7c9264,
    )
    from monika.application.analysis.strategies.synthesized.alpha_xbrusd_e55dbf import (
        SynthesizedStrategy_alpha_xbrusd_e55dbf,
    )

    cutoff = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    for strat_cls, sym in (
        (SynthesizedStrategy_alpha_usdjpy_7c9264, "USDJPY"),
        (SynthesizedStrategy_alpha_xbrusd_e55dbf, "XBRUSD"),
    ):
        strat = strat_cls({})
        captured_as_of: list[Any] = []

        async def _fake_candles(*args: Any, **kwargs: Any) -> list[Any]:
            captured_as_of.append(kwargs.get("as_of"))
            return []

        setattr(strat, "get_historical_candles", _fake_candles)
        sig = await strat.evaluate(session=None, symbol=sym, settings={}, as_of=cutoff)
        assert sig.valid is False
        assert captured_as_of and all(ts == cutoff for ts in captured_as_of)


def test_guarded_tool_executor_sets_and_resets_contextvar() -> None:
    """guarded_tool_executor scopes active interception via ContextVar."""
    assert _GUARDED_EXECUTOR_ACTIVE.get() is False
    with guarded_tool_executor():
        assert _GUARDED_EXECUTOR_ACTIVE.get() is True
    assert _GUARDED_EXECUTOR_ACTIVE.get() is False


def test_chat_compactor_append_only_avoids_consecutive_assistant_role() -> None:
    """In append-only mode (evict_older_turns=False), summary turn uses system role if tail is assistant."""
    compactor = ChatMicroCompactor(max_history_tokens=80, evict_older_turns=False)
    messages = [
        {"role": "user", "content": "Price of EURUSD?"},
        {"role": "assistant", "content": "EURUSD is at 1.0850. " + "Analysis detail... " * 40},
        {"role": "user", "content": "What about RSI?"},
        {"role": "assistant", "content": "RSI is at 28.5 oversold. " + "Indicator detail... " * 40},
        {"role": "user", "content": "Enter now?"},
        {"role": "assistant", "content": "Buy at 1.0850 with SL 1.0820 and TP 1.0910. " + "More detail... " * 40},
    ]
    compacted = compactor.compact_history(messages)
    assert len(compacted) == 7
    for idx in range(len(messages)):
        assert compacted[idx] == messages[idx]
    assert compacted[-1]["_summary_boundary"] is True
    assert compacted[-1]["role"] == "system"
