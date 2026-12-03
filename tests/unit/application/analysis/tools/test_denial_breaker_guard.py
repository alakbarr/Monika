"""
Unit tests for DenialCircuitBreakerGuard and ToolGuardrailController integration.
"""

from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController, DenialCircuitBreakerGuard


def test_denial_circuit_breaker_standalone():
    breaker = DenialCircuitBreakerGuard(threshold=3)

    v1 = breaker.evaluate("submit_asset_analysis")
    assert v1.allowed is True

    # Record 2 denials -> still not tripped
    assert breaker.record_denial() is False
    assert breaker.record_denial() is False
    assert breaker.evaluate("submit_asset_analysis").allowed is True

    # 3rd denial -> trips breaker
    assert breaker.record_denial() is True
    v_tripped = breaker.evaluate("submit_asset_analysis")
    assert v_tripped.allowed is False
    assert v_tripped.action == "reject"
    assert "Circuit breaker tripped" in v_tripped.reason

    # Reset
    breaker.reset()
    assert breaker.evaluate("submit_asset_analysis").allowed is True


def test_tool_guardrail_controller_denial_breaker_integration():
    controller = ToolGuardrailController({"denial_breaker_threshold": 3})

    # Record 3 denials
    controller.record_denial()
    controller.record_denial()
    controller.record_denial()

    verdict = controller.validate_tool_call("get_price_history", {"symbol": "XAUUSD"})
    assert verdict.allowed is False
    assert verdict.guard_name == "DenialCircuitBreakerGuard"

    # Successful advancing call resets counter
    controller.reset_all()
    controller.denial_breaker.reset()
    verdict_after = controller.validate_tool_call("get_price_history", {"symbol": "XAUUSD"})
    assert verdict_after.allowed is True


def test_denial_circuit_breaker_stage_aware_guidance_and_submission_bypass():
    """Verify Stage 1 gets submit_fundamental_brief guidance instead of WAIT and allows terminal brief call."""
    breaker = DenialCircuitBreakerGuard(threshold=2)
    breaker.record_denial()
    breaker.record_denial()

    v_fund = breaker.evaluate("get_market_quote", stage_name="fundamental")
    assert v_fund.allowed is False
    assert "submit_fundamental_brief" in v_fund.reason
    assert "submit_fundamental_brief" in (v_fund.suggested_fix or "")
    assert "WAIT verdict" not in v_fund.reason

    v_s1 = breaker.evaluate("get_market_quote", stage_name="stage1_macro")
    assert v_s1.allowed is False
    assert "submit_fundamental_brief" in v_s1.reason

    v_asset = breaker.evaluate("get_market_quote", stage_name="per_asset")
    assert v_asset.allowed is False
    assert "WAIT verdict" in v_asset.reason

    controller = ToolGuardrailController({"denial_breaker_threshold": 2})
    controller.record_denial()
    controller.record_denial()
    ctrl_fund = controller.validate_tool_call(
        "get_market_quote",
        {"symbol": "EURUSD"},
        context={"stage_name": "fundamental"},
    )
    assert ctrl_fund.allowed is False
    assert ctrl_fund.guard_name == "DenialCircuitBreakerGuard"
    assert "submit_fundamental_brief" in ctrl_fund.reason

    ctrl_submit = controller.validate_tool_call(
        "submit_fundamental_brief",
        {"macro_regime": "risk_on"},
        context={"stage_name": "fundamental"},
    )
    assert ctrl_submit.allowed is True
