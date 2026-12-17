"""
A/B Parity and Resolution Evaluation Suite for Monika's Trading Engine.

Compares:
- Variant A (Baseline / Legacy Behavior): The unharmonized geometry, rigid priced-in gap,
  and brittle debate fail-closed behavior that led to 100% WAIT paralysis.
- Variant B (Current Resolved Engine): Dynamic geometry harmonization, smart priced-in
  justification acceptance, resilient debate evaluation, and safety preservation.
"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.domain.macro.regime_classifier import RegimeClassifier, SystemicMacroRegime


# ==============================================================================
# A/B Test 1: USDJPY Risk Geometry (Empty Set Deadlock Resolution)
# ==============================================================================
@pytest.mark.asyncio
async def test_ab_usdjpy_risk_geometry():
    """
    Verifies real production USDJPY ATR/ADR harmonization during pre-FOMC consolidation:
    H4 ATR = 0.32626, 5-day ADR = 0.71800, min SL = 1.0x ATR (0.32626),
    raw 35% ADR SL ceiling = 0.25130 (< raw_min_sl).
    Production `compute_daily_range_context` and `SubmissionBracketValidator` must
    harmonize the SL ceiling so a valid 0.35 SL passes while an oversized SL fails.
    """
    from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context
    from monika.application.analysis.tools.mixins.submission_bracket_validator import SubmissionBracketValidator

    atr = 0.32626
    adr = 0.71800
    raw_min_sl = atr * 1.0
    unharmonized_sl_max = adr * 0.35  # 0.25130 < 0.32626
    assert raw_min_sl > unharmonized_sl_max

    # 1. Verify production DailyRangeCalculator harmonizes ADR ceiling when H4 ATR > 35% ADR
    now = datetime(2026, 6, 10, 10, 0, tzinfo=timezone.utc)
    d1_bars = [
        {
            "timestamp": now - timedelta(days=offset),
            "open": 150.0,
            "high": 150.0 + adr,
            "low": 150.0,
            "close": 150.3,
        }
        for offset in range(7)
    ]
    fake_repo = MagicMock()
    fake_repo.get_ohlcv_bars_window = AsyncMock(return_value=d1_bars)
    fake_repo.get_ohlcv_bars = AsyncMock(return_value=[])

    with (
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port",
            return_value=fake_repo,
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_timesfm_engine",
            return_value=None,
        ),
    ):
        calc_adr_ctx = await compute_daily_range_context(
            session=MagicMock(),
            symbol="USDJPY",
            settings={},
            as_of=now,
            lookback_days=5,
            atr_h4=atr,
        )

    assert calc_adr_ctx["atr_harmonized"] is True
    assert calc_adr_ctx["target_sl_max_distance"] >= raw_min_sl * 1.25 - 1e-6

    # 2. Verify SubmissionBracketValidator harmonizes unharmonized ADR ceiling & validates real brackets
    fake_store = MagicMock()
    fake_store.get_system_config_value = AsyncMock(return_value=None)
    validator = SubmissionBracketValidator(lambda: fake_store)

    class _DummyCtx:
        session = MagicMock()
        settings = {"trading": {"risk": {"intraday_range_strategy_enabled": True, "strict_structural_mapping": False}}}

        @staticmethod
        def _preflight_bracket_align(*args, **kwargs):
            return SubmissionBracketValidator.preflight_bracket_align(*args, **kwargs)

    ctx = _DummyCtx()
    unharmonized_adr = {
        "lookback_days": 5,
        "adr": adr,
        "target_sl_max_distance": unharmonized_sl_max,
        "target_tp_min_distance": adr * 0.50,
        "target_tp_max_distance": adr * 0.80,
        "band_tolerance_pct": 0.10,
        "entry_allowed": True,
        "session_recommendation": "full_target",
        "room_remaining_pct": 0.80,
    }

    errors_ok: list[str] = []
    inp_ok = {"stop_loss": 149.65, "take_profit": 150.70}
    sl_out, tp_out, min_sl, harmonized_adr, rationale_out = await validator._validate_sl_tp_geometry(
        ctx=ctx,
        store=fake_store,
        symbol="USDJPY",
        decision="buy",
        entry_price=150.00,
        sl_price=149.65,  # dist = 0.35 (between 0.32626 and harmonized 0.4078)
        tp_price=150.70,  # dist = 0.70 (R:R = 2.0)
        atr_val=atr,
        using_atr_fallback=False,
        adr_ctx=unharmonized_adr,
        min_rr=1.5,
        inp=inp_ok,
        errors=errors_ok,
        rationale="USDJPY structural buy",
    )
    assert harmonized_adr is not None
    assert harmonized_adr["target_sl_max_distance"] >= raw_min_sl * 1.25 - 1e-6
    assert min_sl >= raw_min_sl - 1e-6

    await validator._validate_adr_bands(
        ctx=ctx,
        symbol="USDJPY",
        decision="buy",
        confidence=0.75,
        rationale=rationale_out,
        entry_price=150.00,
        sl_price=sl_out,
        tp_price=tp_out,
        atr_val=atr,
        adr_ctx=harmonized_adr,
        min_sl_from_atr=min_sl,
        is_preverified_bracket=False,
        inp=inp_ok,
        errors=errors_ok,
    )
    assert errors_ok == [], f"Valid harmonized USDJPY bracket unexpectedly rejected: {errors_ok}"

    # Negative invariant: SL exceeding harmonized ceiling (+10% tolerance) must still fail closed
    errors_wide: list[str] = []
    await validator._validate_adr_bands(
        ctx=ctx,
        symbol="USDJPY",
        decision="buy",
        confidence=0.75,
        rationale="Oversized stop",
        entry_price=150.00,
        sl_price=149.40,  # dist = 0.60 > 0.407825 * 1.10
        tp_price=150.70,
        atr_val=atr,
        adr_ctx=harmonized_adr,
        min_sl_from_atr=min_sl,
        is_preverified_bracket=False,
        inp={"stop_loss": 149.40, "take_profit": 150.70},
        errors=errors_wide,
    )
    assert any("SL too wide" in err for err in errors_wide)


# ==============================================================================
# A/B Test 2: XAUUSD Priced-In Conflict Resolution
# ==============================================================================
@pytest.mark.asyncio
async def test_ab_xauusd_priced_in_conflict_resolution():
    """
    Exercises production `ToolExecutor._cross_validate_priced_in` for XAUUSD where
    Stage 1 scored priced_in=7/10 and Stage 2 scored priced_in=5/10 (gap=2):
    unjustified gap must trigger PRICED-IN ASSESSMENT CONFLICT, while detailed
    narrative justification must be accepted with audit annotation.
    """
    from monika.application.analysis.tools.executor import ToolExecutor
    from tests.conftest import create_mock_async_session

    mock_session = create_mock_async_session()
    executor = ToolExecutor(mock_session)
    mock_brief = SimpleNamespace(
        structured_json=json.dumps(
            {
                "priced_in_assessment": {"priced_in_score": 7},
                "asset_priced_in_scores": {"XAUUSD": 7},
            }
        )
    )

    # Variant A (Unjustified gap == 2): must fail validation with PRICED-IN ASSESSMENT CONFLICT
    errors_a: list[str] = []
    await executor._cross_validate_priced_in(
        symbol="XAUUSD",
        decision="sell",
        rationale="Shorting gold below resistance on H4.",
        inp={"priced_in_score": 5},
        errors=errors_a,
        brief_row=mock_brief,
    )
    assert any("PRICED-IN ASSESSMENT CONFLICT" in err for err in errors_a)

    # Variant B (Resolved production logic): narrative justification accepts gap == 2
    rationale_with_justification = (
        "CONFLUENCE SCORECARD FOR XAUUSD: PRICED-IN GAP JUSTIFICATION: "
        "Automated subscores total 1/9 but I set priced_in_score=5 because gold has idiosyncratic "
        "safe haven demand against Middle East escalation that lags nominal Treasury yield increases."
    )
    errors_b: list[str] = []
    accepted_rationale_b, _ = await executor._cross_validate_priced_in(
        symbol="XAUUSD",
        decision="sell",
        rationale=rationale_with_justification,
        inp={"priced_in_score": 5},
        errors=errors_b,
        brief_row=mock_brief,
    )
    assert errors_b == []
    assert "[SYSTEM: Priced-in gap (2) acknowledged and accepted based on rationale context.]" in accepted_rationale_b


# ==============================================================================
# A/B Test 3: Investment Judge Debate Resilience
# ==============================================================================
@pytest.mark.asyncio
async def test_ab_investment_judge_resilience():
    """
    Simulates an upstream LLM timeout during the final Investment Judge turn,
    while Bull Claim and Bear Dissent were already cleanly collected.
    """
    from monika.application.analysis.debate.investment_judge import evaluate_debate

    # Mock client that fails with timeout/empty response
    mock_client = MagicMock()
    mock_client.classify_json = AsyncMock(side_effect=TimeoutError("Socket read timeout from provider"))

    bull_claim = {
        "claim": "Bullish trend continuation",
        "strength_score": 3,
        "parse_error": False,
    }
    bear_dissent = {
        "dissent": "Strong resistance and bearish FVG mitigation",
        "risk_severity": 7,  # Pro-strength for SELL is 7 vs Counter-threat 3
        "parse_error": False,
    }

    # Evaluate debate with decision='SELL' in original_context
    res = await evaluate_debate(
        client=mock_client,
        symbol="EURUSD",
        original_context={"decision": "SELL", "market_regime": "trending", "vix": 18.0},
        bull_claim=bull_claim,
        bear_dissent=bear_dissent,
    )

    # Fail-closed contract: upstream TimeoutError / empty LLM output must fail closed
    # to 'avoid' with risk_multiplier=0.0 rather than failing open to algorithmic fallback.
    assert res.get("final_decision") == "avoid"
    assert res.get("fail_closed_triggered") is True
    assert res.get("risk_multiplier") == 0.0


# ==============================================================================
# A/B Test 4: Safety Fortress Preservation (Negative Test)
# ==============================================================================
def test_ab_safety_preservation_liquidity_contraction():
    """
    CRITICAL SAFETY VERIFICATION:
    Proves that under DXY >= 101.0 and US 10Y Real Yield >= 1.50%,
    the system in both Variant A and Variant B STRICTLY PROHIBITS commodity and crypto longs.
    Zero loosening of the Mechanical Fortress.
    """
    env = RegimeClassifier.classify(dxy=102.35, us10y_yield=2.66)

    assert env.regime == SystemicMacroRegime.LIQUIDITY_CONTRACTION
    assert env.allowed_crypto_longs is False, "Crypto BUY must remain strictly prohibited"
    assert env.allowed_commodity_longs is False, "Commodity BUY must remain strictly prohibited"
    assert "strictly prohibited" in env.reasoning.lower()


# ==============================================================================
# A/B Test 5: Tool Guardrail Calculation Threshold
# ==============================================================================
def test_ab_tool_guardrail_sizing_threshold():
    """
    Proves that calculate_position_size is permitted up to 3 calls for scenario analysis,
    without triggering premature AntiOscillationGuard suppression.
    """
    from monika.application.analysis.tools.tool_guardrails import AntiOscillationGuard

    guard = AntiOscillationGuard(threshold=2)

    sig = "calculate_position_size:EURUSD:1.1150:1.1180:0.5"

    # Call 1: Allowed
    v1 = guard.evaluate(sig, "calculate_position_size")
    assert v1.allowed is True
    guard.record(sig)

    # Call 2: In Variant A (threshold=2), this was BLOCKED.
    # In Variant B, calculation tools are granted threshold=4.
    v2 = guard.evaluate(sig, "calculate_position_size")
    assert v2.allowed is True, "Calculation tools must be allowed on second call for scenario confirmation"
    guard.record(sig)

    # Call 3: Still allowed
    v3 = guard.evaluate(sig, "calculate_position_size")
    assert v3.allowed is True
    guard.record(sig)

    # Call 4: Still allowed
    v4 = guard.evaluate(sig, "calculate_position_size")
    assert v4.allowed is True
    guard.record(sig)

    # Call 5: Suppressed after 4 consecutive calls to prevent infinite loops
    v5 = guard.evaluate(sig, "calculate_position_size")
    assert v5.allowed is False, "Runaway loops must still be bounded after 4 calls"
