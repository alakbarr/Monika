"""Wave 14E tests closing exact residual gaps in dynamic_tool_loader and decision_calibrator."""

from __future__ import annotations

from collections import deque
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
from monika.application.calibration import decision_calibrator as dc_mod


def _tool(name: str) -> dict[str, object]:
    return {"name": name, "description": name, "input_schema": {"type": "object", "properties": {}}}


def test_dynamic_tool_loader_lru_evict_protected_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers lines 285-305 (evict non-LRU active tool + retrieve_spilled_context breaks deadlock + normal call breaks)
    monkeypatch.setattr(DynamicToolLoader, "resolve_compact_tool_cap", classmethod(lambda _cls, *_a: 4))

    # Case 1: active has 4 tools, LRU is empty, last tool is evictable -> hits 285-289
    active1 = [
        _tool("search_tools"),
        _tool("read_file"),
        _tool("get_price"),
        _tool("misc_old_tool"),
    ]
    names1 = {t["name"] for t in active1}
    prom1 = DynamicToolLoader.promote_dynamic_tools_with_lru(None, {}, active1, names1, [_tool("new_tool")], deque())
    assert [t["name"] for t in prom1] == ["new_tool"]
    assert "misc_old_tool" not in names1

    # Case 2: all 4 active are protected except one non-submit tool (or all protected via submit_*)
    active2 = [
        _tool("submit_a"),
        _tool("submit_b"),
        _tool("submit_c"),
        _tool("submit_d"),
    ]
    names2 = {t["name"] for t in active2}
    # Normal tool cannot evict submit_* -> hits line 306-307 break
    prom2 = DynamicToolLoader.promote_dynamic_tools_with_lru(
        None, {}, active2, names2, [_tool("ordinary_tool")], deque()
    )
    assert prom2 == []

    # Case 3: retrieve_spilled_context breaks deadlock by evicting protected read_file (hits 292-305)
    active3 = [
        _tool("search_tools"),
        _tool("describe_tool"),
        _tool("load_tool_category"),
        _tool("read_file"),
    ]
    names3 = {t["name"] for t in active3}
    prom3 = DynamicToolLoader.promote_dynamic_tools_with_lru(
        None, {}, active3, names3, [_tool("retrieve_spilled_context")], deque()
    )
    assert [t["name"] for t in prom3] == ["retrieve_spilled_context"]
    assert "read_file" not in names3


@pytest.mark.asyncio
async def test_decision_calibrator_oos_platt_raw_and_live_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 76 (insufficient_samples), 361-366 (platt & raw branches), 595->exit (no observation recorded)
    gate_res = dc_mod._evaluate_shrunk_oos_brier_gate([0.5, 0.6], [0, 1], min_samples=10, min_oos=5)
    assert gate_res["calibration_active"] is False and gate_res["reason"] == "insufficient_samples"

    cal = dc_mod.DecisionModelCalibrator()
    confs = [0.2 + (i % 5) * 0.15 for i in range(60)]
    outs = [1 if i % 2 == 0 else 0 for i in range(60)]

    # Platt branch (361-363)
    monkeypatch.setattr(
        dc_mod,
        "_evaluate_shrunk_oos_brier_gate",
        lambda *_a, **_k: {"calibration_active": True, "active_method": "platt"},
    )
    e_platt = cal.fit("m1", "r1", "q1", confs, outs, min_samples=10, min_per_class=2, min_oos=5)
    assert e_platt.active_method == "platt"

    # Raw fallback branch (364-366)
    monkeypatch.setattr(
        dc_mod,
        "_evaluate_shrunk_oos_brier_gate",
        lambda *_a, **_k: {"calibration_active": False, "active_method": "conservative_fallback"},
    )
    e_raw = cal.fit("m2", "r1", "q1", confs, outs, min_samples=10, min_per_class=2, min_oos=5)
    assert e_raw.active_method == "raw"

    # Line 595->exit (record_closed_trade_decision_outcomes returns False -> save_to_store NOT called)
    fake_cal = SimpleNamespace(refit_all_from_observations=lambda: None, save_to_store=AsyncMock())
    monkeypatch.setattr(dc_mod, "get_decision_calibrator", lambda: fake_cal)
    monkeypatch.setattr(dc_mod, "record_closed_trade_decision_outcomes", lambda *_a, **_k: False)
    db_pos = SimpleNamespace(accounting_status="ok", pnl=10.0, source_strategy_id=None)
    related = SimpleNamespace(specialist_biases_json=json.dumps({"cognitive_audit": {"confidence": 0.7}}))
    await dc_mod.record_live_closed_position_learning(
        object(), db_pos=db_pos, related_analysis=related, claimed_close=True
    )
    assert fake_cal.save_to_store.await_count == 0
