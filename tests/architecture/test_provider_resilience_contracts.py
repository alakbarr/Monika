"""Regression and amplification tests for Fase 3 (Small/Free/Local Intelligence Multiplier)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from monika.application.agent.harness.tool_repair import build_diagnostic_error_feedback
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.analysis.prompt.prompt_assembler import (
    build_stage1_agentic_prompt,
    build_stage2_agentic_prompt,
)
from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
from monika.infrastructure.providers.runtime_model_registry import DEFAULT_TIER_MODELS, get_tier_models
from monika.application.evals.runner import OfflineEvalRunner
from monika.infrastructure.llm.prompt_tiers import PromptCapacityTier, resolve_prompt_capacity_tier
from monika.infrastructure.providers.capabilities import (
    DEFAULT_CAPABILITIES,
    get_model_capabilities,
)
from monika.infrastructure.providers.capabilities_catalog import MODEL_CAPABILITIES
from monika.infrastructure.providers.fallback_wrapper import FallbackClientWrapper
from monika.interfaces.cli.commands.parser import parse_args


def test_default_and_small_free_local_capabilities_fail_closed():
    """DEFAULT_CAPABILITIES and small/free/local entries stay bounded without false 128k/thinking promotion."""
    assert DEFAULT_CAPABILITIES.context_window == 32768
    assert DEFAULT_CAPABILITIES.max_output_tokens == 4096
    assert DEFAULT_CAPABILITIES.supports_native_thinking is False
    assert DEFAULT_CAPABILITIES.supports_tool_calling == DEFAULT_CAPABILITIES.supports_tool_choice
    assert DEFAULT_CAPABILITIES.supports_structured_outputs == DEFAULT_CAPABILITIES.supports_structured_output

    bounded_models = [
        "ollama:qwen3:8b",
        "ollama:qwen3:14b",
        "ollama:qwen2.5:7b",
        "ollama:llama3.1:8b",
        "ollama:mistral:7b",
        "openrouter/free",
        "free",
        "z-ai/glm-5.2:free",
        "meta-llama/north-mini-code:free",
        "cohere/laguna-xs-2.1:free",
        "groq:groq-compound-mini",
        "openrouter/some-brand-new-model:free",
        "qwen3:7b",
    ]
    for model in bounded_models:
        caps = get_model_capabilities(model)
        assert caps.context_window <= 32768, f"{model} exceeded conservative 32k context window: {caps.context_window}"
        assert caps.supports_native_thinking is False, f"{model} should not default to supports_native_thinking=True"
        assert caps.supports_caching is False, f"{model} should not assume prompt caching"

    assert MODEL_CAPABILITIES["openrouter/free"].max_output_tokens == 4096
    assert resolve_prompt_capacity_tier("ollama:qwen3:8b", provider_name="ollama") == PromptCapacityTier.COMPACT
    assert resolve_prompt_capacity_tier("openrouter/free", provider_name="openrouter") == PromptCapacityTier.COMPACT


@pytest.mark.asyncio
async def test_fallback_wrapper_does_not_inject_thinking_budget_for_unknown_or_free_models():
    """Unknown models hitting DEFAULT_CAPABILITIES and :free models must never receive native thinking_budget."""

    class _DummyFactory:
        _settings = None

        def _resolve_provider(self, model_spec: str, **kwargs):
            return model_spec.split(":", 1)[0] if ":" in model_spec else "ollama"

        def _resolve_thinking_level(self, *args, **kwargs):
            return "medium"

    class _DummyClient:
        model_name = "custom-unknown-local-8b"
        provider_name = "ollama"
        max_tokens = 4096
        thinking_budget = 4096

        async def generate_with_tools(self, **kwargs):
            return kwargs

    wrapper = FallbackClientWrapper(
        factory=_DummyFactory(),
        primary="ollama:custom-unknown-local-8b",
        fallbacks=[],
        role_config={},
        task_role="chat_interactive_balanced",
    )
    _, safe_kwargs = await wrapper._prepare_slot_call(
        client=_DummyClient(),
        method=lambda **k: k,
        method_name="generate_with_tools",
        model="custom-unknown-local-8b",
        provider="ollama",
        canonical_slot_role="chat_interactive_balanced",
        is_none_thinking=False,
        args=(),
        kwargs={"max_tokens": 4096},
    )
    assert safe_kwargs.get("thinking_budget", 0) == 0

    _, free_kwargs = await wrapper._prepare_slot_call(
        client=_DummyClient(),
        method=lambda **k: k,
        method_name="generate_with_tools",
        model="z-ai/glm-5.2:free",
        provider="openrouter",
        canonical_slot_role="stage2_per_asset_primary",
        is_none_thinking=False,
        args=(),
        kwargs={"thinking_budget": 4096, "max_tokens": 4096},
    )
    assert free_kwargs.get("thinking_budget", 0) == 0

    class _NoBudgetClient(_DummyClient):
        thinking_budget = 0

    _, stripped_kwargs = await wrapper._prepare_slot_call(
        client=_NoBudgetClient(),
        method=lambda **k: k,
        method_name="generate_with_tools",
        model="custom-unknown-local-8b",
        provider="ollama",
        canonical_slot_role="chat_interactive_balanced",
        is_none_thinking=False,
        args=(),
        kwargs={"thinking_budget": 4096, "max_tokens": 4096},
    )
    assert "thinking_budget" not in stripped_kwargs


def test_compact_block4_scaffolding_and_stage2_zero_arithmetic_bracket_adoption():
    """COMPACT models receive Block 4 checklist + JSON exemplar while Stage 2 system prompt remains invariant."""
    compiled = compile_four_block_prompt(
        task_role="coding_implement",
        domain_profile="coding",
        task_prompt="Fix off-by-one bug in parser.",
        model_name="ollama:qwen3:8b",
        provider_name="ollama",
    )
    assert compiled.capacity_tier == PromptCapacityTier.COMPACT
    assert "=== COMPACT EXECUTION SCAFFOLD" in compiled.block4_scaffold
    assert "Exemplar JSON arguments (apply_file_patch):" in compiled.block4_scaffold

    sys_eu, usr_eu = build_stage2_agentic_prompt(
        symbol="EURUSD",
        cot_code="099741",
        model_name="ollama:qwen3:8b",
        provider_name="ollama",
        task_role="stage2_per_asset_primary",
    )
    sys_au, usr_au = build_stage2_agentic_prompt(
        symbol="XAUUSD",
        cot_code="088691",
        model_name="ollama:qwen3:8b",
        provider_name="ollama",
        task_role="stage2_per_asset_primary",
    )
    assert sys_eu == sys_au
    assert "ZERO-ARITHMETIC" in usr_eu.upper()
    assert "LONG_OPTION_A" in usr_eu
    assert "SHORT_OPTION_B" in usr_eu
    assert "adopted_bracket" in sys_eu
    assert "=== COMPACT EXECUTION SCAFFOLD" in usr_eu

    sys_s1, usr_s1 = build_stage1_agentic_prompt(
        model_name="openrouter/free",
        provider_name="openrouter",
        task_role="stage1_fundamental",
    )
    assert "submit_fundamental_brief" in usr_s1
    assert "=== COMPACT EXECUTION SCAFFOLD" in usr_s1
    assert sys_s1


def test_diagnostic_error_feedback_enriches_turn_failure_diagnostics():
    """build_diagnostic_error_feedback provides exact field constraints and valid JSON exemplar."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string", "minLength": 3},
            "decision": {"type": "string", "enum": ["buy", "sell", "wait", "avoid"]},
            "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "stop_loss": {"type": "number", "minimum": 0.01},
        },
        "required": ["symbol", "decision", "confidence", "stop_loss"],
    }
    feedback = build_diagnostic_error_feedback(
        tool_name="submit_asset_analysis",
        tool_args={"symbol": "EURUSD", "decision": "hold", "confidence": 1.8},
        error_msg="'hold' is not one of ['buy', 'sell', 'wait', 'avoid']",
        schema=schema,
    )
    assert set(feedback["failed_fields"]) == {"decision", "confidence", "stop_loss"}
    assert feedback["invalid_values"]["decision"] == "hold"
    assert feedback["invalid_values"]["confidence"] == 1.8
    assert feedback["minimal_valid_example"]["symbol"] == "EURUSD"
    assert feedback["minimal_valid_example"]["decision"] == "buy"
    assert "submit_asset_analysis" in feedback["hint"]

    diag = TurnFailureDiagnosticBuilder.from_schema_validation_error(
        turn_number=2,
        tool_name="submit_asset_analysis",
        tool_input={"symbol": "EURUSD", "decision": "hold", "confidence": 1.8},
        error_msg="Invalid enum and range",
        schema=schema,
    )
    assert "Minimal valid payload shape:" in diag.actionable_remediation
    parsed_snippet = diag.actionable_remediation.split("Minimal valid payload shape: ", 1)[1]
    assert json.loads(parsed_snippet)["decision"] == "buy"


def test_small_free_local_benchmark_tier_and_offline_eval_suite():
    """small_free_local tier works in registry, settings.example.yaml, CLI parser, and OfflineEvalRunner."""
    models = get_tier_models("small_free_local")
    assert models == DEFAULT_TIER_MODELS["small_free_local"]
    assert "ollama:qwen3:8b" in models
    assert "openrouter/free" in models

    cfg = yaml.safe_load(Path("config/settings.example.yaml").read_text(encoding="utf-8"))
    cfg_models = get_tier_models("small_free_local", settings=cfg)
    assert "ollama:qwen3:8b" in cfg_models

    parsed = parse_args(["benchmark", "run", "--tier", "small_free_local", "--use-fixtures"])
    assert parsed.tier == "small_free_local"

    runner = OfflineEvalRunner()
    suite = runner.evaluate_small_model_amplification_suite()
    assert suite["all_passed"] is True
    assert suite["passed_count"] == suite["total_models"]


def test_empty_model_tier_and_debate_prefix_cache_preservation():
    """Unspecified empty model/provider clients stay STANDARD and canonical debate anchors stay byte-identical."""
    from types import SimpleNamespace
    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
    from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

    assert resolve_prompt_capacity_tier("", "") == PromptCapacityTier.STANDARD
    assert resolve_prompt_capacity_tier("custom-unknown-local-8b", "") == PromptCapacityTier.COMPACT

    canonical_sys = CacheBreakpointManager.get_canonical_debate_system_prompt()
    capable_client = SimpleNamespace(model="claude-sonnet-4-6", provider="anthropic")
    judge_sys = PromptCompiler.compile_role_system_prompt(
        canonical_sys,
        task_role="debate_judge",
        client=capable_client,
        domain_profile="trading",
        force_anchor_for_capable=True,
        fallback_padded_prompt=canonical_sys,
    )
    assert judge_sys == canonical_sys
