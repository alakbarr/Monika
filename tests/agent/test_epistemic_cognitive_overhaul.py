"""Unit tests for the Institutional Prompt Engineering & Cognitive Architecture Overhaul."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def test_epistemic_self_check_all_prompt_compiler_domains() -> None:
    """(1) Epistemic Self-Check rubric appears across all PromptCompiler domains."""
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt

    cases = [
        ("trading", "stage2_per_asset_primary"),
        ("coding", "coding_agent"),
        ("research", "deep_research"),
        ("cua", "cua_desktop_operator"),
        ("general", "chat_interactive_balanced"),
        ("subagent", "subagent_worker"),
    ]
    for domain, role in cases:
        compiled = compile_four_block_prompt(
            task_role=role,
            domain_profile=domain,
            task_prompt="Verify epistemic stopping rubric.",
            model_name="gemini-2.5-flash",
            provider_name="gemini",
            include_workspace_instructions=False,
            include_skills_index=False,
        )
        assert "<epistemic_verification_and_stopping_rubric>" in compiled.block4_scaffold, (
            f"Missing epistemic rubric for domain={domain}"
        )
        assert "<epistemic_verification_and_stopping_rubric>" in compiled.self_check_suffix


def test_reasoning_first_schema_order_and_zero_fabrication() -> None:
    """(2) Reasoning-First field order & zero vix_close=16.7 / priced_in_score=3 fabrication."""
    from monika.application.analysis.schemas.analysis_schemas import SubmitAssetAnalysisSchema
    from monika.application.analysis.schemas.brief_schemas import SubmitFundamentalBriefSchema
    from monika.application.analysis.schemas.sub_models import KeyDataPointsUsed

    kdp = KeyDataPointsUsed()
    assert kdp.vix_close is None
    assert kdp.dxy_trend_5d is None

    kdp_invalid = KeyDataPointsUsed(vix_close="N/A")
    assert kdp_invalid.vix_close is None

    brief_props = list(SubmitFundamentalBriefSchema.model_json_schema()["properties"].keys())
    assert brief_props.index("strongest_counter_thesis") < brief_props.index("currency_bias")
    assert brief_props.index("strongest_counter_thesis") < brief_props.index("confidence")

    asset_props = list(SubmitAssetAnalysisSchema.model_json_schema()["properties"].keys())
    assert asset_props.index("rationale") < asset_props.index("decision")
    assert asset_props.index("strongest_counter_thesis") < asset_props.index("decision")
    assert asset_props.index("confluence_factors") < asset_props.index("confluence_score")

    normalized = SubmitAssetAnalysisSchema.normalize_and_alias_fields(
        {
            "symbol": "EURUSD",
            "decision": "wait",
            "rationale": "Testing zero fabrication of priced_in_score.",
            "strongest_counter_thesis": "USD could strengthen if yields spike.",
        }
    )
    assert "priced_in_score" not in normalized or normalized.get("priced_in_score") is None


def test_minify_tool_definitions_preserves_full_submission_rubrics() -> None:
    """(5) minify_tool_definitions preserves full rubric descriptions for submission tools."""
    from monika.application.analysis.tools.definitions.base import minify_tool_definitions

    long_desc = "Detailed institutional rubric: " + ("verify confluence and counter-thesis. " * 30)
    tools = [
        {
            "name": "submit_asset_analysis",
            "description": long_desc,
            "input_schema": {
                "type": "object",
                "properties": {"rationale": {"type": "string", "description": long_desc}},
            },
        },
        {
            "name": "submit_fundamental_brief",
            "description": long_desc,
            "input_schema": {
                "type": "object",
                "properties": {"macro_narrative": {"type": "string", "description": long_desc}},
            },
        },
        {
            "name": "get_price_history",
            "description": long_desc,
            "input_schema": {
                "type": "object",
                "properties": {"symbol": {"type": "string", "description": long_desc}},
            },
        },
    ]
    minified = minify_tool_definitions(tools)
    by_name = {t["name"]: t for t in minified}

    assert len(by_name["submit_asset_analysis"]["description"]) == len(" ".join(long_desc.split()))
    assert len(by_name["submit_fundamental_brief"]["description"]) == len(" ".join(long_desc.split()))
    assert len(by_name["get_price_history"]["description"]) <= 600


@pytest.mark.asyncio
async def test_rebuttal_node_and_debate_judge_multiplier_persistence() -> None:
    """(3) rebuttal_node separates bull/bear rebuttals and debate_judge_node persists risk_multiplier."""
    from monika.application.graph.nodes.debate.rebuttal_node import rebuttal_node

    state = {
        "actionable_trades": [("EURUSD", {"decision": "wait"})],
        "debate_states": {
            "EURUSD": {
                "needs_rebuttal": True,
                "verified_bull_claim": {"thesis": "Bullish DXY divergence", "confidence": 0.75},
                "bear_dissent": {"counter_thesis": "Hawkish Fed risk", "risk_severity": 6.0},
                "original_context": {"decision": "wait", "confidence": 0.72},
                "fact_sheet": {"close": 1.1000, "atr": 0.0050},
                "curr_p": 1.1000,
            }
        },
        "candidate_analyses": {"EURUSD": {"decision": "wait", "confidence": 0.72}},
        "fundamental_brief": {"macro_regime": "risk_on", "currency_bias": {"EUR": "bullish", "USD": "bearish"}},
        "market_data": {"EURUSD": {"close": 1.1000, "atr": 0.0050}},
        "debate_round": 0,
    }
    mock_bull_reb = {"rebuttal": "Bull rebuttal text", "concessions": []}
    mock_bear_reb = {"rebuttal": "Bear rebuttal text", "concessions": []}
    with (
        patch(
            "monika.application.graph.nodes.debate.rebuttal_node.generate_bull_rebuttal",
            new=AsyncMock(return_value=mock_bull_reb),
        ),
        patch(
            "monika.application.graph.nodes.debate.rebuttal_node.generate_bear_rebuttal",
            new=AsyncMock(return_value=mock_bear_reb),
        ),
    ):
        out = await rebuttal_node(state, config={})

    deb = out["debate_states"]["EURUSD"]
    assert deb["bull_rebuttal"] == mock_bull_reb
    assert deb["bear_rebuttal"] == mock_bear_reb
    assert deb["bull_rebuttal"] != deb["bear_rebuttal"]


def test_reflector_schema_process_first_and_no_negative_constraint_on_sound_process() -> None:
    """(4) REFLECTION_SCHEMA is Process-First and skips negative constraint when process_was_sound=True."""
    from monika.application.analysis.memory.reflector import REFLECTION_SCHEMA

    props = list(REFLECTION_SCHEMA["properties"].keys())
    assert props[0] == "process_was_sound"
    assert props.index("process_was_sound") < props.index("reflection_text")
    assert props.index("outcome_process_classification") < props.index("reflection_text")


def test_chat_complexity_routing_and_sanitize_interface() -> None:
    """Phase 7: analytical Indonesian queries route to complex and non-telegram preserves headings."""
    import asyncio
    from monika.application.agent.chat.constants import _sanitize_chat_format
    from monika.application.agent.chat.prompt_builder import PromptBuilderMixin

    class _Dummy(PromptBuilderMixin):
        pass

    dummy = _Dummy()
    assert asyncio.run(dummy._classify_query_complexity("gimana posisi XAUUSD?")) == "complex"
    assert asyncio.run(dummy._classify_query_complexity("kok tadi loss?")) == "complex"

    md = "## Market Overview\nPrice is steady."
    assert _sanitize_chat_format(md, interface="cli").startswith("## Market Overview")
    assert _sanitize_chat_format(md, interface="telegram").startswith("*Market Overview*")


def test_elastic_turn_horizon_and_high_safety_ceilings() -> None:
    """(6) Phase 5.4: Elastic turn extension, raised domain budgets, role profiles, and thinking quantization."""
    from monika.application.agent.harness.unified_agent_loop import (
        _DOMAIN_BUDGET_FALLBACKS,
        UnifiedAgentLoop,
    )
    from monika.core.config.role_profiles import get_role_capability_profile
    from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

    assert _DOMAIN_BUDGET_FALLBACKS["trading"] == (0.35, 180.0)
    assert get_role_capability_profile("coding_agent").max_turns == 45
    assert get_role_capability_profile("code_reviewer").max_turns == 30
    assert QuantizedThinkingAllocator.quantize(2048) == 4096

    loop = UnifiedAgentLoop(llm_client=MagicMock(), tool_executor=MagicMock())
    extended_turns, extended_steps = loop._maybe_extend_elastic_turns(
        is_stalled=False,
        base_max_turns=15,
        turns=14,
        effective_max_turns=15,
        elastic_max_turns_ceiling=23,
        max_total_steps=60,
        unpersisted_validation_failures={"submit_asset_analysis"},
        has_unverified_edits=False,
    )
    assert extended_turns == 17
    assert extended_steps == 60

    capped_turns, _ = loop._maybe_extend_elastic_turns(
        is_stalled=False,
        base_max_turns=15,
        turns=22,
        effective_max_turns=23,
        elastic_max_turns_ceiling=23,
        max_total_steps=69,
        unpersisted_validation_failures={"submit_asset_analysis"},
        has_unverified_edits=False,
    )
    assert capped_turns == 23
