"""Regression tests for Wave 1 Schema, Validator, Debate & Stage fail-closed invariants."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from monika.application.analysis.debate.deterministic_risk import analyze_risk_aggressive
from monika.application.analysis.debate.macro_bear_analyst import run_bear_analyst
from monika.application.analysis.debate.macro_bull_analyst import run_bull_analyst
from monika.application.analysis.debate.multi_persona_risk_llm import MULTI_PERSONA_SYS_PROMPT
from monika.application.analysis.debate.neutral_risk_llm import analyze_risk_neutral_llm
from monika.application.analysis.schemas.analysis_schemas import SubmitAssetAnalysisSchema
from monika.application.analysis.schemas.brief_schemas import SubmitFundamentalBriefSchema
from monika.application.analysis.schemas.common import coerce_float
from monika.application.analysis.stages.per_asset.specialist_council import SpecialistCouncil
from monika.application.analysis.stages.per_asset.specialist_pipeline import SpecialistPipeline
from monika.application.analysis.subagent.adhoc_manager import AdHocSubagentManager
from monika.application.analysis.validators.market_snapshot import VerifiedMarketSnapshot
from monika.application.analysis.validators.precommit_gate import TradePreCommitGate


def test_brief_schema_rejects_missing_confidence_without_fabrication():
    """SubmitFundamentalBriefSchema must not auto-fabricate confidence=0.75 or priced_in_score=5."""
    payload = {
        "macro_narrative": "Fed holds rates steady with hawkish dot plot.",
        "currency_bias": {"USD": "bullish"},
        "macro_regime": "risk_on",
        "risk_sentiment": "risk-on",
    }
    with pytest.raises(ValidationError):
        SubmitFundamentalBriefSchema(**payload)


def test_asset_schema_rejects_inverted_geometry_and_confidence_over_1():
    """SubmitAssetAnalysisSchema must reject BUY with SL >= Entry and confidence > 1.0."""
    base = {
        "symbol": "EURUSD",
        "decision": "buy",
        "confidence": 1.5,
        "entry_condition": {"type": "market", "price": 1.1000, "detail": "Market"},
        "stop_loss": 1.1050,  # Inverted SL > Entry for BUY
        "take_profit": 1.1200,
        "confluence_score": 14,
        "priced_in_score": 4,
        "invalidation_price": 1.1050,
        "invalidation_direction": "below",
        "invalidation": "Price drops below 1.1050",
        "reevaluation_trigger": {"type": "time", "hours": 4, "detail": "4h"},
        "rationale": "Test rationale",
    }
    with pytest.raises(ValidationError):
        SubmitAssetAnalysisSchema(**base)

    base["confidence"] = 0.80
    with pytest.raises(ValidationError):
        SubmitAssetAnalysisSchema(**base)


def test_common_coerce_float_supports_eu_us_and_rejects_bool():
    assert coerce_float(True) is None
    assert coerce_float(False) is None
    assert coerce_float("1,234.56") == 1234.56
    assert coerce_float("1.234,56") == 1234.56
    assert coerce_float("1,0850") == 1.085


@pytest.mark.asyncio
async def test_precommit_gate_fails_closed_on_zero_entry():
    gate = TradePreCommitGate(settings={"trading": {"risk": {"min_rr_ratio": 1.5}}})
    mock_session = MagicMock()
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = None
    mock_res.scalars.return_value.all.return_value = []
    mock_session.execute = AsyncMock(return_value=mock_res)

    passed, failures = await gate.verify_precommit(
        mock_session,
        {"decision": "buy", "entry_price": 0.0, "stop_loss": 1.0950, "take_profit": 1.1150},
        "EURUSD",
    )
    assert passed is False
    assert any("entry" in f.lower() for f in failures)


def test_market_snapshot_tight_drift_tolerance():
    """2.5% drift on market order must be rejected (no longer 10% tolerance)."""
    snap = {"latest_close": 1.1000, "atr_14": 0.0050}
    plan = {
        "decision": "buy",
        "order_type": "MARKET",
        "entry_price": 1.1300,  # +2.7% drift
        "stop_loss": 1.0900,
        "take_profit": 1.1500,
    }
    valid, issues = VerifiedMarketSnapshot.validate_plan_against_snapshot(plan, snap)
    assert valid is False
    assert any("drift" in i.lower() or "diverge" in i.lower() for i in issues)


def test_debate_deterministic_risk_sl_beyond_structure_fails_closed():
    res = analyze_risk_aggressive({"rr_ratio": 2.0, "confluence_score": 10})
    assert res["veto_trade"] is True


def test_multi_persona_prompt_uses_1_to_10_priced_in_scale():
    assert "priced_in_score <= 4" in MULTI_PERSONA_SYS_PROMPT
    assert "priced_in_score < 0.40" not in MULTI_PERSONA_SYS_PROMPT


@pytest.mark.asyncio
async def test_neutral_risk_llm_missing_veto_trade_fails_closed():
    client = MagicMock()
    client.generate_content = AsyncMock(return_value='{"recommended_multiplier": 1.0, "risk_profile_assessment": "ok"}')
    res = await analyze_risk_neutral_llm(client, "EURUSD", {"min_rr_ratio": 1.5})
    assert res["veto_trade"] is True


@pytest.mark.asyncio
async def test_macro_bull_and_bear_error_fallback_sets_degraded_flag():
    from unittest.mock import patch

    client = MagicMock()
    client.classify_json = AsyncMock(side_effect=RuntimeError("boom"))
    client.generate = AsyncMock(side_effect=RuntimeError("boom2"))
    with (
        patch("monika.application.analysis.debate.macro_bull_analyst.get_client_for_task", return_value=client),
        patch("monika.application.analysis.debate.macro_bear_analyst.get_client_for_task", return_value=client),
    ):
        bull_res = await run_bull_analyst("ctx", {})
        bear_res = await run_bear_analyst("ctx", {})
    assert bull_res.get("degraded_fallback") is True
    assert bear_res.get("degraded_fallback") is True


@pytest.mark.asyncio
async def test_adhoc_manager_missing_client_fails_closed():
    from unittest.mock import patch

    mgr = AdHocSubagentManager(settings={})
    with patch("monika.application.analysis.subagent.adhoc_manager.get_client_for_task", return_value=None):
        verdict = await mgr.run_investigation("EURUSD", "flash_crash", {})
    assert verdict.recommendation in ("halt", "reduce_risk")


def test_specialist_pipeline_does_not_mutate_raw_bundle_bars():
    pipe = SpecialistPipeline(settings={})
    bars = [{"close": 1.10 + i * 0.001, "high": 1.11, "low": 1.09} for i in range(15)]
    raw_bundle = {"get_price_history_H4": {"bars": bars}}
    _ = pipe._build_structured_specialist_view(raw_bundle, "technical")
    assert isinstance(raw_bundle["get_price_history_H4"]["bars"], list)
    assert len(raw_bundle["get_price_history_H4"]["bars"]) == 15


def test_specialist_council_missing_est_rr_fails_closed():
    council = SpecialistCouncil(settings={"trading": {"risk": {"min_rr_ratio": 1.5}}})
    vote = council._evaluate_risk_arbitrator("EURUSD", "TRENDING", "BUY", [], {})
    assert vote.veto is True
