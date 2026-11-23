"""Cycle 1C tests: Stage 2 & Risk confluence 0-20 SSoT standardization."""

from __future__ import annotations

import inspect
from pathlib import Path

from monika.application.agent.harness.tool_repair import coerce_tool_arguments
from monika.application.analysis.debate.conservative_risk_llm import analyze_risk_conservative_llm
from monika.application.analysis.debate.multi_persona_risk_llm import MULTI_PERSONA_SYS_PROMPT
from monika.application.analysis.debate.neutral_risk_llm import analyze_risk_neutral_llm
from monika.application.analysis.stages.per_asset.context_builder import (
    _STAGE2_SYNERGY_AND_EXECUTION_RULES,
    ContextBuilder,
)
from monika.application.analysis.stages.per_asset.runner_mixins.recovery import RecoveryMixin
from monika.application.analysis.stages.per_asset.runner_mixins.single_asset import (
    SingleAssetAnalysisMixin,
)
from monika.application.analysis.tools.definitions.intelligence import UPDATE_SCRATCHPAD
from monika.application.analysis.tools.handlers.macro.regime import handle_get_market_regime
from monika.application.analysis.validators.adversarial_check import run_adversarial_check
from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE


def test_tool_repair_coerces_confluence_score_to_ssot_20() -> None:
    schema = {
        "type": "object",
        "properties": {
            "confluence_score": {"type": "integer"},
            "priced_in_score": {"type": "integer"},
        },
    }
    coerced_numeric = coerce_tool_arguments(
        {"confluence_score": 18.0, "priced_in_score": 12.0},
        schema,
    )
    assert coerced_numeric["confluence_score"] == 18
    assert coerced_numeric["priced_in_score"] == 10

    coerced_str = coerce_tool_arguments(
        {"confluence_score": "19", "priced_in_score": "0"},
        schema,
    )
    assert coerced_str["confluence_score"] == 19
    assert coerced_str["priced_in_score"] == 1

    clamped = coerce_tool_arguments(
        {"confluence_score": 25, "priced_in_score": 7},
        schema,
    )
    assert clamped["confluence_score"] == DEFAULT_MAX_CONFLUENCE_SCORE
    assert clamped["priced_in_score"] == 7


def test_stage2_and_risk_modules_have_no_14_denominator_drift() -> None:
    assert DEFAULT_MAX_CONFLUENCE_SCORE == 20

    intel_desc = UPDATE_SCRATCHPAD["input_schema"]["properties"]["confluence_score"]["description"]
    assert "/20" in intel_desc or "out of 20" in intel_desc
    assert "out of 14" not in intel_desc
    assert "/14" not in intel_desc

    assert "/14" not in MULTI_PERSONA_SYS_PROMPT
    assert "/ 14.0" not in MULTI_PERSONA_SYS_PROMPT
    assert f"/{DEFAULT_MAX_CONFLUENCE_SCORE}" in MULTI_PERSONA_SYS_PROMPT

    for target in (
        ContextBuilder,
        RecoveryMixin,
        SingleAssetAnalysisMixin,
        analyze_risk_conservative_llm,
        analyze_risk_neutral_llm,
        handle_get_market_regime,
        run_adversarial_check,
    ):
        src = inspect.getsource(target)
        assert "/14" not in src, f"Stale /14 found in {target}"
        assert "0-14" not in src, f"Stale 0-14 found in {target}"


def test_context_builder_deduplicates_stage2_synergy_rules_with_ssot_20() -> None:
    assert f"0-{DEFAULT_MAX_CONFLUENCE_SCORE}" in _STAGE2_SYNERGY_AND_EXECUTION_RULES
    helpers_text = Path("src/monika/application/analysis/stages/per_asset/context_helpers.py").read_text(
        encoding="utf-8"
    )
    fetch_text = Path("src/monika/application/analysis/stages/per_asset/context_data_fetch.py").read_text(
        encoding="utf-8"
    )
    assert "_STAGE2_SYNERGY_AND_EXECUTION_RULES" in helpers_text
    assert helpers_text.count("ZERO-ARITHMETIC BRACKET ADOPTION") == 1
    assert helpers_text.count("def _format_stage2_synergy_and_execution_rules(") == 1
    assert fetch_text.count("_format_stage2_synergy_and_execution_rules(") == 2
