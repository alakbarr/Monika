"""Regression tests for Phase 3 prompt calibration, Stage 2 token compactness, and debate regime resolution."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.debate.bull_analyst import generate_bull_advocacy
from monika.application.analysis.debate.investment_judge import (
    evaluate_debate,
    has_degraded_or_parse_error,
    resolve_regime_weights,
)
from monika.application.analysis.prefetch.stage2_prefetcher import Stage2DataBundler
from monika.application.analysis.prompt.prompt_assembler import build_stage2_agentic_prompt
from monika.application.analysis.stages.per_asset.context_builder import SPECIALIST_PROMPTS
from monika.infrastructure.llm.prompt_tiers import (
    _STANDARD_CHAR_LIMIT,
    filter_tool_schemas_for_capacity,
    resolve_adaptive_compact_tool_budget,
)


def test_flash_lite_exempt_from_8_tool_cap_and_standard_limit_raised() -> None:
    assert _STANDARD_CHAR_LIMIT >= 36000
    assert resolve_adaptive_compact_tool_budget("gemini-3.5-flash-lite", provider_name="gemini") == 14
    tools = [{"name": f"t_{i}", "description": f"Tool {i}", "parameters": {"type": "object"}} for i in range(14)]
    filtered = filter_tool_schemas_for_capacity(tools, model_name="gemini-3.5-flash-lite", provider_name="gemini")
    assert len(filtered) == 14


def test_build_stage2_agentic_prompt_omits_zero_prefetch_when_bundle_present() -> None:
    sys_no_bundle, _ = build_stage2_agentic_prompt(settings={}, symbol="EURUSD", has_prefetched_bundle=False)
    assert "You start with ZERO pre-fetched data." in sys_no_bundle

    sys_with_bundle, _ = build_stage2_agentic_prompt(settings={}, symbol="EURUSD", has_prefetched_bundle=True)
    assert "You start with ZERO pre-fetched data." not in sys_with_bundle
    assert "compact pre-fetched market & range telemetry bundle" in sys_with_bundle


def test_specialist_prompts_aligned_to_ssot_rr_and_word_target() -> None:
    assert "R:R >= 1.5" in SPECIALIST_PROMPTS["technical"]
    assert "R:R >= 2.0" not in SPECIALIST_PROMPTS["technical"]
    for role in ("technical", "sentiment", "macro"):
        assert "220 to 300 words" in SPECIALIST_PROMPTS[role]


def test_judge_resolve_regime_weights_from_fact_sheet_and_detects_is_fallback() -> None:
    assert has_degraded_or_parse_error({"_is_fallback": True}) is True
    assert has_degraded_or_parse_error({"is_fallback": True}) is True

    rw_imp = resolve_regime_weights({}, fact_sheet={"regime_classification": "BULLISH_IMPULSE_BREAKOUT", "vix": 16.0})
    assert rw_imp["detected_regime"] == "trending"

    rw_acc = resolve_regime_weights({}, fact_sheet={"regime_classification": "DISCOUNT_ACCUMULATION_ZONE"})
    assert rw_acc["detected_regime"] == "trending"

    rw_chop = resolve_regime_weights({}, fact_sheet={"regime_classification": "EQUILIBRIUM_DEAD_ZONE_CHOP"})
    assert rw_chop["detected_regime"] == "ranging"


@pytest.mark.asyncio
async def test_bull_analyst_wait_mode_does_not_leak_literal_numbers_and_is_balanced() -> None:
    captured: dict = {}

    async def fake_invoke(**kwargs):
        captured["prompt"] = kwargs["prompt"]
        captured["schema"] = kwargs["schema"]
        return {"evidence_cited": ["DXY=104.2", "ATR=0.005"], "bull_thesis": "Neutral chop", "strength_score": 3}

    with patch(
        "monika.infrastructure.providers.structured_fallback.invoke_validated_json_with_repair",
        side_effect=fake_invoke,
    ):
        out = await generate_bull_advocacy(
            MagicMock(model="gemini-3.5-flash-lite"),
            "EURUSD",
            original_context={"decision": "wait"},
            fact_sheet={"regime_classification": "EQUILIBRIUM_DEAD_ZONE_CHOP"},
        )
    assert out["strength_score"] == 3
    desc = captured["schema"]["properties"]["evidence_cited"]["description"]
    assert "ATR_14(H4)=2.45" not in desc
    assert "stand aside" in captured["prompt"].lower()


@pytest.mark.asyncio
async def test_stage2_bundler_read_only_skips_db_writes() -> None:
    mock_sess = AsyncMock()
    mock_exec = MagicMock()
    mock_exec.session = mock_sess
    mock_exec.settings = {"analysis": {"stage2_max_bundle_chars": 14000}}
    bundler = Stage2DataBundler(mock_sess, settings=mock_exec.settings, read_only=True)
    assert bundler.read_only is True


@pytest.mark.asyncio
async def test_judge_passes_resolved_fact_sheet_into_regime_weights() -> None:
    class SpyClient:
        model = "gemini-3.5-flash-lite"
        provider_name = "gemini"

        async def classify_json(self, **kwargs):
            return {"reason": "OK", "risk_multiplier": 0.75, "final_decision": "buy"}

    with patch(
        "monika.application.analysis.debate.investment_judge.execute_two_phase_judge",
        new=AsyncMock(return_value={"reason": "OK", "risk_multiplier": 0.75, "final_decision": "buy"}),
    ):
        res = await evaluate_debate(
            SpyClient(),
            "EURUSD",
            original_context={"decision": "buy"},
            bull_claim={"bull_thesis": "Strong impulse"},
            bear_dissent={"bear_dissent": "Minor resistance"},
            fact_sheet={"regime_classification": "BULLISH_IMPULSE_BREAKOUT", "vix": 15.0},
        )
    assert res["regime_weights_used"]["detected_regime"] == "trending"
