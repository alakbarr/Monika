"""Phase 3 tests: semantic P0-P3 compaction, role scaffolds, OpenCode/OpenAI/OpenRouter hardening, and COMPACT verification guard."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat.tiers import ExecutionTiersMixin
from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
from monika.application.agent.turn_phase_machine import TurnState
from monika.application.analysis.prompt.prompt_compiler import (
    PromptSSoTParameters,
    _build_compact_execution_scaffold,
)
from monika.infrastructure.llm.prompt_tiers import (
    PromptCapacityTier,
    _ROLE_DOMAIN_PRIORITY_TOOLS,
    compile_system_prompt_for_capacity,
    filter_tool_schemas_for_capacity,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.openai_provider import OpenAIProvider
from monika.infrastructure.providers.opencode_provider import OpenCodeProvider
from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider


def test_semantic_p0_p3_compaction_avoids_mid_header_chopping() -> None:
    """P0/P1 blocks stay intact on section boundaries while P3 verbose filler is dropped under COMPACT."""
    verbose_examples = "\n".join(
        f"Example iteration {i}: historical sample chatter padding that should be dropped." for i in range(180)
    )
    prompt = (
        "=== ROLE DIRECTIVE ===\n"
        "You are Monika Precision Systems Engineer.\n\n"
        "=== NEGATIVE CONSTRAINTS ===\n"
        "- Never invent file paths or unverified numeric outputs.\n\n"
        "=== VERIFICATION RULES ===\n"
        "- Always cite observed tool evidence before claiming completion.\n\n"
        "=== HISTORICAL EXAMPLES ===\n"
        f"{verbose_examples}\n\n"
        "=== OUTPUT CONTRACT ===\n"
        'Return strict JSON with keys {"status", "evidence", "next_step"}.'
    )
    compacted = compile_system_prompt_for_capacity(
        prompt,
        model_name="qwen/qwen3-8b:free",
        provider_name="openrouter",
        tier=PromptCapacityTier.COMPACT,
    )
    assert len(compacted) <= 10000
    assert "=== ROLE DIRECTIVE ===" in compacted
    assert "=== NEGATIVE CONSTRAINTS ===" in compacted
    assert "=== VERIFICATION RULES ===" in compacted
    assert "=== OUTPUT CONTRACT ===" in compacted
    assert '{"status", "evidence", "next_step"}' in compacted
    assert "Example iteration 120:" not in compacted


def test_general_chat_subagent_priority_tools_exclude_trading_pollution() -> None:
    """General/chat/subagent COMPACT tool filtering must prioritize domain tools, not trading fallback."""
    assert {"general", "chat", "subagent"}.issubset(set(_ROLE_DOMAIN_PRIORITY_TOOLS.keys()))

    tools = [
        {"name": "submit_asset_analysis", "description": "trading"},
        {"name": "calculate_position_size", "description": "trading"},
        {"name": "get_order_blocks", "description": "trading"},
        {"name": "get_smc_zones", "description": "trading"},
        {"name": "get_cot_report", "description": "trading"},
        {"name": "get_dxy", "description": "trading"},
        {"name": "get_fedwatch_probabilities", "description": "trading"},
        {"name": "get_timesfm_forecast", "description": "trading"},
        {"name": "web_search", "description": "search"},
        {"name": "read_url", "description": "url"},
        {"name": "read_file", "description": "file"},
        {"name": "search_tools", "description": "meta"},
        {"name": "load_tool_category", "description": "meta"},
        {"name": "describe_tool", "description": "meta"},
        {"name": "present_deliverables", "description": "deliverables"},
        {"name": "apply_file_patch", "description": "coding"},
    ]

    selected_general = filter_tool_schemas_for_capacity(
        tools,
        model_name="qwen2.5:7b",
        provider_name="ollama",
        domain_profile="general",
    )
    gen_names = {t["name"] for t in selected_general}
    assert len(selected_general) == 8
    assert {"web_search", "read_url", "read_file", "search_tools", "present_deliverables"}.issubset(gen_names)
    assert "submit_asset_analysis" not in gen_names

    selected_subagent = filter_tool_schemas_for_capacity(
        tools,
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
        domain_profile="subagent",
    )
    sub_names = {t["name"] for t in selected_subagent}
    assert len(selected_subagent) == 8
    assert {"read_file", "apply_file_patch", "web_search", "present_deliverables"}.issubset(sub_names)
    assert "submit_asset_analysis" not in sub_names


def test_compact_execution_scaffold_branches_per_role() -> None:
    """_build_compact_execution_scaffold emits role-appropriate instructions instead of always Stage 1/2."""
    params = PromptSSoTParameters()
    debate = _build_compact_execution_scaffold("trading", task_role="debate_bull", params=params)
    verifier = _build_compact_execution_scaffold("trading", task_role="adjudication_verifier", params=params)
    reflect = _build_compact_execution_scaffold("trading", task_role="post_trade_reflection", params=params)
    general = _build_compact_execution_scaffold("general", task_role="chat_telegram", params=params)
    stage2 = _build_compact_execution_scaffold("trading", task_role="stage2_per_asset", params=params)

    assert "strongest_counter_thesis" in debate and "submit_asset_analysis" not in debate
    assert "evidence_trace" in verifier and "Fail-Closed Audit" in verifier and "submit_asset_analysis" not in verifier
    assert "root_cause" in reflect and "submit_asset_analysis" not in reflect
    assert "search_tools" in general and "submit_asset_analysis" not in general
    assert "submit_asset_analysis" in stage2 and "LONG_OPTION_A" in stage2


@pytest.mark.asyncio
async def test_opencode_tuple_system_prompt_and_structured_repair() -> None:
    """OpenCode never JSON-dumps (static, dynamic) tuples and repairs invalid structured JSON once."""
    assert OpenCodeProvider._format_system_prompt_text(("STATIC RULE", "DYNAMIC VOLATILE")) == (
        "STATIC RULE\n\nDYNAMIC VOLATILE"
    )
    anth_blocks = OpenCodeProvider._format_anthropic_system_payload(("STATIC RULE", "DYNAMIC VOLATILE"))
    assert isinstance(anth_blocks, list) and len(anth_blocks) == 2
    assert anth_blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in anth_blocks[1]

    prov = OpenCodeProvider(model="opencode-go/deepseek-v3.2", api_key="test-key")
    captured_calls: list[dict] = []

    async def _fake_raw(**kwargs):
        captured_calls.append(kwargs)
        if len(captured_calls) == 1:
            return MockResponse(content=[MockBlock("text", text="NOT VALID JSON AT ALL")])
        return MockResponse(content=[MockBlock("text", text='{"verdict": "PASS", "score": 9}')])

    setattr(prov, "_generate_raw", AsyncMock(side_effect=_fake_raw))
    parsed, _ = await prov._generate_structured(
        system_prompt=("CORE IDENTITY", "VOLATILE CONTEXT"),
        user_message="Evaluate trade",
        json_schema={
            "type": "object",
            "properties": {"verdict": {"type": "string"}, "score": {"type": "integer"}},
            "required": ["verdict", "score"],
        },
        schema_name="eval_out",
    )
    assert parsed == {"verdict": "PASS", "score": 9}
    assert len(captured_calls) == 2
    assert captured_calls[0]["response_format"]["json_schema"]["strict"] is True
    assert captured_calls[0]["response_format"]["json_schema"]["schema"]["additionalProperties"] is False

    # 400 rejection of response_format falls back cleanly to prompt-only JSON
    fb_calls: list[dict] = []

    async def _fake_raw_400(**kwargs):
        fb_calls.append(kwargs)
        if kwargs.get("response_format") is not None:
            raise APIStatusError(status=400, message="response_format unsupported", url="https://example.test")
        return MockResponse(content=[MockBlock("text", text='{"verdict": "PASS", "score": 8}')])

    setattr(prov, "_generate_raw", AsyncMock(side_effect=_fake_raw_400))
    parsed_fb, _ = await prov._generate_structured(
        system_prompt=("CORE IDENTITY", "VOLATILE CONTEXT"),
        user_message="Evaluate trade",
        json_schema={
            "type": "object",
            "properties": {"verdict": {"type": "string"}, "score": {"type": "integer"}},
            "required": ["verdict", "score"],
        },
    )
    assert parsed_fb == {"verdict": "PASS", "score": 8}
    assert '["CORE IDENTITY"' not in str(fb_calls[1]["system_prompt"])


@pytest.mark.asyncio
async def test_openai_capability_strictness_and_one_shot_repair() -> None:
    """OpenAIProvider uses capability strictness (never forcing strict=True blindly) and 1-shot repair."""
    prov = OpenAIProvider(model="gpt-6-luna", api_key="sk-test", settings={})
    calls: list[dict] = []

    async def _fake_create(kwargs):
        calls.append(dict(kwargs))
        msg = SimpleNamespace(
            content='{"decision": "BUY"}' if len(calls) == 1 else '{"decision": "BUY", "confidence": 0.85}',
            reasoning_content=None,
        )
        return SimpleNamespace(
            model="gpt-6-luna",
            choices=[SimpleNamespace(message=msg, finish_reason="stop")],
            usage=None,
        )

    setattr(prov, "_create_chat_completion", AsyncMock(side_effect=_fake_create))
    out = await prov.generate_content(
        system_prompt="Return JSON.",
        user_message="Analyze.",
        response_schema={
            "type": "object",
            "properties": {"decision": {"type": "string"}, "confidence": {"type": "number"}},
            "required": ["decision", "confidence"],
        },
    )
    assert out is not None
    assert json.loads(out) == {"decision": "BUY", "confidence": 0.85}
    assert len(calls) == 2
    assert calls[0]["response_format"]["json_schema"]["strict"] is True
    assert "response_format" not in calls[1]


def test_openrouter_free_skips_paid_provider_order_and_floor_bloat() -> None:
    """`:free` OpenRouter models skip paid vendor lock-in and skip floor bloat when not native-thinking or opted out."""
    free_non_thinking = OpenRouterProvider(
        model="meta-llama/llama-3.3-70b-instruct:free",
        api_key="sk-or-test",
        thinking_level="high",
    )
    kw: dict = {"max_tokens": 1024}
    free_non_thinking._apply_reasoning_params(kw)
    prov_cfg = kw["extra_body"]["provider"]
    assert "order" not in prov_cfg
    assert kw["max_tokens"] == 1024

    free_opt_out = OpenRouterProvider(
        model="deepseek/deepseek-r1:free",
        api_key="sk-or-test",
        thinking_level="high",
        settings={"llm": {"providers": {"openrouter": {"enforce_thinking_floor": False}}}},
    )
    kw_r1: dict = {"max_tokens": 1024}
    free_opt_out._apply_reasoning_params(kw_r1)
    assert "order" not in kw_r1["extra_body"]["provider"]
    assert kw_r1["max_tokens"] == 1024

    opt_out_paid = OpenRouterProvider(
        model="deepseek/deepseek-chat",
        api_key="sk-or-test",
        settings={"llm": {"providers": {"openrouter": {"sticky_routing": False}}}},
    )
    kw_opt_out: dict = {}
    opt_out_paid._apply_provider_routing(kw_opt_out)
    assert "order" not in kw_opt_out["extra_body"]["provider"]


def test_chat_tiers_does_not_pre_truncate_before_capacity_filter() -> None:
    """Fallback tools past index 16 must still be eligible for COMPACT priority selection."""
    filler = [{"name": f"zzz_low_prio_{i}", "description": "filler"} for i in range(18)]
    late_high_prio = {"name": "read_file", "description": "Read local file"}
    mixin = ExecutionTiersMixin()
    client = SimpleNamespace(model_name="qwen2.5-coder:7b", provider_name="ollama")

    selected = mixin._select_tools_for_turn(
        "Read file",
        domain_profile="coding",
        fallback_tools=filler + [late_high_prio],
        client=client,
    )
    assert len(selected) == 8
    assert "read_file" in {t["name"] for t in selected}


def test_compact_self_verification_guard_catches_unexecuted_test_claims() -> None:
    """COMPACT models claiming test passes without running verification commands get nudged once."""
    harness = SimpleNamespace(
        llm_client=SimpleNamespace(model="qwen2.5-coder:7b", provider="ollama"),
        settings={},
        domain_profile="coding",
        verification_ledger=VerificationEvidenceLedger(),
        physical_deliverable_gate=SimpleNamespace(
            audit_claimed_completion=lambda *a, **kw: SimpleNamespace(is_valid=True, message="")
        ),
        _active_tools_ref=[{"name": "terminal"}],
        _follow_up_queue=None,
        todo_state=None,
        get_mandatory_tool_for_stage=lambda _s: None,
    )
    turn_state = TurnState(turn_id="t1", session_id="s1", user_prompt="Fix the bug and run pytest")

    verdict = TurnStopAuditor.audit_completion(
        harness=harness,
        current_messages=[{"role": "user", "content": "Fix the bug and run pytest"}],
        final_text="Updated src/monika/app.py; pytest passed for test_app.py with exit code 0.",
        stage_name="coding_agent",
        stage_symbol=None,
        turns=1,
        effective_max_turns=6,
        called_tools={"apply_file_patch"},
        unpersisted_validation_failures=set(),
        turn_state=turn_state,
        tool_calls_made=1,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
    )
    assert verdict.can_break is False
    assert verdict.unverified_stop_gate_error is not None
    assert "COMPACT SELF-VERIFICATION GUARD" in verdict.unverified_stop_gate_error

    # Now record actual verification command execution -> allowed to complete cleanly
    harness._compact_verify_retried = False
    turn_state.stop_gate_context.verification_commands_run.append("terminal")
    verdict_ok = TurnStopAuditor.audit_completion(
        harness=harness,
        current_messages=[{"role": "user", "content": "Fix the bug and run pytest"}],
        final_text="Updated src/monika/app.py; pytest tests/test_app.py passed with exit code 0.",
        stage_name="coding_agent",
        stage_symbol=None,
        turns=2,
        effective_max_turns=6,
        called_tools={"apply_file_patch", "terminal"},
        unpersisted_validation_failures=set(),
        turn_state=turn_state,
        tool_calls_made=2,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
    )
    assert verdict_ok.can_break is True
