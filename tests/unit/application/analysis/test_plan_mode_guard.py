"""Unit tests for PlanModeGuard inside ToolGuardrailController."""

from __future__ import annotations

from monika.application.analysis.tools.tool_guardrails import (
    PlanModeGuard,
    ToolGuardrailController,
)


def test_plan_mode_guard_inactive_by_default():
    """Verify PlanModeGuard allows all tools when plan mode is inactive."""
    guard = PlanModeGuard()
    assert guard.is_plan_mode is False

    verdict_read = guard.evaluate("read_file", {"path": "foo.py"})
    assert verdict_read.allowed is True

    verdict_write = guard.evaluate("write_file", {"path": "foo.py", "content": "x"})
    assert verdict_write.allowed is True

    verdict_order = guard.evaluate("execute_order", {"symbol": "EURUSD"})
    assert verdict_order.allowed is True


def test_plan_mode_guard_blocks_mutations_when_active():
    """Verify PlanModeGuard strictly blocks mutation tools when plan mode is active."""
    guard = PlanModeGuard()
    guard.is_plan_mode = True

    # 1. Blocked mutations
    for mutation in ("write_file", "edit_file", "patch", "execute_order", "modify_position", "run_command"):
        verdict = guard.evaluate(mutation, {})
        assert verdict.allowed is False, f"Mutation tool '{mutation}' must be blocked in Plan Mode"
        assert verdict.guard_name == "PlanModeGuard"
        assert verdict.action == "reject"
        assert "Plan Mode Violation" in verdict.reason

    # 2. Allowed read-only exploration
    for read_tool in ("read_file", "view_file", "get_market_quote", "fetch_chart", "git_status", "search_code"):
        verdict = guard.evaluate(read_tool, {})
        assert verdict.allowed is True, f"Read tool '{read_tool}' must be allowed in Plan Mode"

    # 3. Allowed analytical calculation and sizing tools
    for calc_tool in ("calculate_position_size", "calc_spread", "eval_risk", "validate_syntax", "simulate_trade"):
        verdict = guard.evaluate(calc_tool, {})
        assert verdict.allowed is True, f"Analytical tool '{calc_tool}' must be allowed in Plan Mode"

    # 4. Allowed plan control tools
    for plan_tool in ("propose_plan", "exit_plan_mode", "chat_response", "ask_question"):
        verdict = guard.evaluate(plan_tool, {})
        assert verdict.allowed is True, f"Plan control tool '{plan_tool}' must be allowed in Plan Mode"


def test_tool_guardrail_controller_plan_mode_integration():
    """Verify ToolGuardrailController evaluates PlanModeGuard in sequential tool validation."""
    controller = ToolGuardrailController()
    controller.plan_mode.is_plan_mode = True

    # Analytical sizing is permitted during planning
    v_calc = controller.validate_tool_call("calculate_position_size", {"symbol": "EURUSD"})
    assert v_calc.allowed is True

    # Mutation is blocked by PlanModeGuard before execution
    v_mut = controller.validate_tool_call("write_file", {"path": "a.py", "content": "1"})
    assert v_mut.allowed is False
    assert v_mut.guard_name == "PlanModeGuard"
