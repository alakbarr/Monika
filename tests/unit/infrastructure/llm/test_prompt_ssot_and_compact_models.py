"""Wave 3 tests: 4-block PromptCompiler SSoT enforcement & COMPACT/:free/local model empowerment."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat.prompt_builder import _CompiledPromptPair
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_compiler import (
    PromptCompiler,
    compile_four_block_prompt,
)
from monika.application.analysis.validators.adjudication_verifier import ADJUDICATION_VERIFY_SCHEMA
from monika.application.analysis.validators.fundamental_verifier import VERIFIER_SCHEMA
from monika.core.primitives.decision_primitives import Choice, Noul, decision_questions_to_schema
from monika.infrastructure.llm.adaptive_thinking import resolve_turn_thinking_budget
from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.infrastructure.llm.prompt_tiers import (
    PromptCapacityTier,
    compile_system_prompt_for_capacity,
    filter_tool_schemas_for_capacity,
    resolve_prompt_capacity_tier,
)
from monika.infrastructure.providers.fallback_wrapper import FallbackClientWrapper


def test_resolve_turn_thinking_budget_low_and_minimal_respected() -> None:
    """base_thinking='low'/'minimal' or complexity_ceiling='low' must map to <=1024, never 4096."""
    assert (
        resolve_turn_thinking_budget(
            turn=3,
            called_tools={"get_price_data", "get_candles", "calculate_position_size"},
            base_thinking="low",
            complexity_ceiling="low",
            is_agentic=True,
            task_role="default",
        )
        == 1024
    )

    assert (
        resolve_turn_thinking_budget(
            turn=3,
            called_tools={"get_price_data", "get_candles", "calculate_position_size"},
            base_thinking="minimal",
            is_agentic=True,
            task_role="default",
        )
        == 1024
    )

    assert (
        resolve_turn_thinking_budget(
            turn=3,
            called_tools={"read_file", "grep_search"},
            base_thinking="high",
            complexity_ceiling="low",
            is_agentic=True,
            task_role="coding_agent",
            domain_profile="coding",
        )
        == 1024
    )


def test_four_block_apply_to_messages_injects_block3_and_self_check_once() -> None:
    """Block 3 volatile overlay & Block 4 self-check tail must attach cleanly and idempotently."""
    compiled = compile_four_block_prompt(
        task_role="coding_agent",
        domain_profile="coding",
        role_directive="Fix edge case cleanly.",
        task_prompt="Patch parser.py for empty payloads",
        extra_volatile=["Workspace CWD: D:/tmp/repo"],
        model_name="openrouter/qwen/qwen3-32b:free",
        provider_name="openrouter",
        include_skills_index=False,
        include_workspace_instructions=False,
    )
    assert compiled.capacity_tier == PromptCapacityTier.COMPACT
    assert compiled.self_check_suffix

    # String user message path
    msgs = [{"role": "user", "content": "Patch parser.py for empty payloads"}]
    patched = compiled.apply_to_messages(msgs, task_text="Patch parser.py for empty payloads")
    assert len(patched) == 1
    assert "Workspace CWD: D:/tmp/repo" in patched[0]["content"]
    assert compiled.self_check_suffix in patched[0]["content"]

    # Idempotent re-application does not duplicate Block 3 or self_check_suffix
    patched_twice = compiled.apply_to_messages(patched, task_text="Patch parser.py for empty payloads")
    assert patched_twice[0]["content"].count(compiled.self_check_suffix) == 1

    # Multimodal content list path
    mm_msgs: List[Dict[str, Any]] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Inspect this chart"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
            ],
        }
    ]
    mm_patched = compiled.apply_to_messages(mm_msgs, task_text="Inspect this chart")
    text_block = mm_patched[0]["content"][0]["text"]
    assert "Workspace CWD: D:/tmp/repo" in text_block
    assert compiled.self_check_suffix in text_block

    # Empty message list seeds fresh user turn
    empty_seeded = compiled.apply_to_messages([], task_text="Run check")
    assert len(empty_seeded) == 1
    assert "Run check" in empty_seeded[0]["content"]
    assert compiled.self_check_suffix in empty_seeded[0]["content"]


def test_unified_agent_loop_seeding_propagates_compiled_self_check_and_pair() -> None:
    """UnifiedAgentLoop._seed_surface_initial_events preserves self_check_suffix for both bundle types."""
    loop = UnifiedAgentLoop(
        llm_client=MagicMock(),
        tool_executor=MagicMock(),
        domain_profile="coding",
        task_role="coding_agent",
    )

    compiled = compile_four_block_prompt(
        task_role="coding_agent",
        domain_profile="coding",
        task_prompt="Run verification",
        extra_volatile=["VOLATILE_STATE=ok"],
        include_skills_index=False,
        include_workspace_instructions=False,
    )
    surface = SessionSurface(session_id="wave3-compiled")
    loop._seed_surface_initial_events(
        surface,
        compiled,
        [{"role": "user", "content": "Run verification"}],
    )
    derived = surface.derive_messages(include_system=True)
    user_contents = [m["content"] for m in derived if m.get("role") == "user"]
    assert len(user_contents) == 1
    assert "VOLATILE_STATE=ok" in user_contents[0]
    assert compiled.self_check_suffix in user_contents[0]

    pair = _CompiledPromptPair("SYS", "VOLATILE", self_check_suffix="[SELF-CHECK]\n1. Verify facts.")
    static_val, volatile_val = pair
    assert (static_val, volatile_val) == ("SYS", "VOLATILE")

    loop2 = UnifiedAgentLoop(
        llm_client=MagicMock(),
        tool_executor=MagicMock(),
        domain_profile="trading",
        task_role="chat_telegram",
    )
    surface2 = SessionSurface(session_id="wave3-pair")
    loop2._seed_surface_initial_events(
        surface2,
        pair,
        [{"role": "user", "content": "Analyze EURUSD"}],
    )
    derived2 = surface2.derive_messages(include_system=True)
    user2 = [m["content"] for m in derived2 if m.get("role") == "user"][0]
    assert "VOLATILE" in user2
    assert "[SELF-CHECK]" in user2


def test_compact_tier_preserves_must_keep_invariants_and_domain_tools() -> None:
    """COMPACT compression must preserve [MUST_KEEP] blocks & prioritize coding/research/cua tools."""
    long_filler = "\n".join(
        f"Verbose historical example line {i}: ignore repeated noise text here." for i in range(250)
    )
    prompt = (
        "You are Monika Coding Engineer.\n\n"
        f"{CacheBreakpointManager.CANONICAL_TIER0_ANCHOR}\n\n"
        "### NEGATIVE CONSTRAINTS\n"
        "- Never invent file paths.\n\n"
        "[MUST_KEEP]\n"
        "- HARD_INVARIANT: Always run tests before reporting success.\n"
        "[/MUST_KEEP]\n\n"
        f"{long_filler}\n\n"
        "Return strict structured response."
    )
    compacted = compile_system_prompt_for_capacity(
        prompt,
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
    )
    assert "CANONICAL SYSTEM GOVERNANCE: UNIFIED TIER-0 SYSTEM ANCHOR" not in compacted
    assert "HARD_INVARIANT: Always run tests before reporting success." in compacted
    assert "Never invent file paths." in compacted
    assert "Verbose historical example line 120:" not in compacted
    assert len(compacted) <= 10000

    # Domain-aware tool selection under max_compact_tools=14
    tool_names = [f"unrelated_extra_{i}" for i in range(15)] + [
        "run_terminal_command",
        "read_file",
        "apply_file_patch",
        "web_search",
        "computer_use",
    ]
    tool_defs = [{"type": "function", "function": {"name": n, "description": n}} for n in tool_names]

    coding_selected = filter_tool_schemas_for_capacity(
        tool_defs,
        model_name="qwen/qwen3-8b:free",
        provider_name="openrouter",
        task_role="coding_agent",
        max_compact_tools=14,
    )
    coding_names = [t["function"]["name"] for t in coding_selected]
    assert len(coding_names) == 14
    assert {"apply_file_patch", "read_file", "run_terminal_command"}.issubset(set(coding_names))

    research_selected = filter_tool_schemas_for_capacity(
        tool_defs,
        model_name="qwen/qwen3-8b:free",
        provider_name="openrouter",
        domain_profile="research",
        max_compact_tools=14,
    )
    assert "web_search" in {t["function"]["name"] for t in research_selected}

    cua_selected = filter_tool_schemas_for_capacity(
        tool_defs,
        model_name="qwen/qwen3-8b:free",
        provider_name="openrouter",
        domain_profile="cua",
        max_compact_tools=14,
    )
    assert "computer_use" in {t["function"]["name"] for t in cua_selected}


def test_decision_and_verifier_schemas_order_evidence_trace_first() -> None:
    """All reasoning-trace schemas must declare evidence_trace BEFORE boolean/verdict decision fields."""
    assert list(VERIFIER_SCHEMA["properties"].keys())[0] == "evidence_trace"
    assert list(ADJUDICATION_VERIFY_SCHEMA["properties"].keys())[0] == "evidence_trace"

    q = {
        "is_valid": Noul(instructions="Check numeric consistency"),
        "verdict": Choice(instructions="Pick verdict", criteria={"PASS": "ok", "FAIL": "bad"}),
    }
    schema = decision_questions_to_schema(q, include_reasoning_trace=True)
    assert list(schema["properties"].keys())[0] == "evidence_trace"
    assert schema["required"] == ["is_valid", "verdict"]


@pytest.mark.asyncio
async def test_fallback_wrapper_slot_cache_prompt_stripping_thinking_clamp_and_decision_rubric(
    monkeypatch: Any,
) -> None:
    """FallbackClientWrapper caches slot clients, strips anchors & caps tools on COMPACT/:free, and clamps Haiku thinking."""
    created_calls: List[str] = []
    observed_kwargs: List[Dict[str, Any]] = []

    class FakeInner:
        def __init__(self, prov: str, mod: str) -> None:
            self.provider_name = prov
            self.model = mod
            self.model_name = mod
            self.max_tokens = 4096
            self.thinking_budget = 8192
            self.temperature = 0.0

        async def classify_json(self, prompt: str = "", **kwargs: Any) -> Dict[str, Any]:
            observed_kwargs.append({"prompt": prompt, **kwargs})
            return {"evidence_trace": ["checked"], "is_valid": True}

    factory = MagicMock()
    factory._settings = {}

    def fake_create_v1(spec: Any, role_cfg: Any = None, **_kw: Any) -> FakeInner:
        created_calls.append(str(spec))
        if "haiku" in str(spec).lower():
            return FakeInner("anthropic", "claude-haiku-4.5")
        return FakeInner("openrouter", "qwen/qwen3-8b:free")

    monkeypatch.setattr(factory, "_create_client_instance", fake_create_v1)

    FallbackClientWrapper._shared_role_slot_cooldowns.pop("adjudication_verifier", None)
    FallbackClientWrapper._shared_role_backoff.pop("adjudication_verifier", None)
    wrapper_free = FallbackClientWrapper(
        factory,
        primary="openrouter/qwen/qwen3-8b:free",
        fallbacks=[],
        role_config={"task_role": "adjudication_verifier"},
        task_role="adjudication_verifier",
    )

    decision_q = {"is_valid": Noul(instructions="Verify signal aligns with macro regime")}
    huge_tools = [{"type": "function", "function": {"name": f"t_{i}"}} for i in range(20)]

    await wrapper_free.classify_json(
        prompt="",
        state={"symbol": "EURUSD", "macro": "BULLISH"},
        system_prompt=f"{CacheBreakpointManager.CANONICAL_TIER0_ANCHOR}\n\nVerify brief cleanly.",
        decision_questions=decision_q,
        tools=huge_tools,
    )
    await wrapper_free.classify_json(
        prompt="Second turn",
        system_prompt="Verify brief cleanly.",
        decision_questions=decision_q,
    )

    # Slot client instantiated once and reused across calls
    assert len(created_calls) == 1
    first_call = observed_kwargs[0]
    assert "evaluate the following state context" in first_call["prompt"].lower()
    assert list(first_call["schema"]["properties"].keys())[0] == "evidence_trace"
    assert "evidence_trace" in first_call["system_prompt"]
    assert "CANONICAL SYSTEM GOVERNANCE: UNIFIED TIER-0 SYSTEM ANCHOR" not in first_call["system_prompt"]
    assert len(first_call["tools"]) <= 14

    # Monkeypatching factory._create_client_instance must invalidate cache cleanly
    def fake_create_v2(spec: Any, role_cfg: Any = None, **_kw: Any) -> FakeInner:
        created_calls.append(f"v2:{spec}")
        return FakeInner("anthropic", "claude-haiku-4.5")

    monkeypatch.setattr(factory, "_create_client_instance", fake_create_v2)
    observed_kwargs.clear()
    FallbackClientWrapper._shared_role_slot_cooldowns.pop("coding_agent", None)
    FallbackClientWrapper._shared_role_backoff.pop("coding_agent", None)
    wrapper_haiku = FallbackClientWrapper(
        factory,
        primary="claude-haiku-4.5",
        fallbacks=[],
        role_config={"task_role": "coding_agent"},
        task_role="coding_agent",
    )
    await wrapper_haiku.classify_json(prompt="Check code")
    assert created_calls[-1].startswith("v2:")
    # claude-haiku-4.5 has supports_native_thinking=False -> thinking_budget must clamp to 0
    assert observed_kwargs[0].get("thinking_budget", 0) == 0


def test_prompt_compiler_compile_role_system_prompt_adapts_by_tier() -> None:
    """compile_role_system_prompt strips bloat for :free/ollama and anchors capable Anthropic/Gemini slots."""
    free_client = SimpleNamespace(model="qwen/qwen3-14b:free", provider_name="openrouter")
    padded_input = f"{CacheBreakpointManager.CANONICAL_TIER0_ANCHOR}\n\nAnalyze liquidity sweeps concisely."
    free_out = PromptCompiler.compile_role_system_prompt(
        padded_input,
        task_role="stage2_prescreen",
        client=free_client,
        force_anchor_for_capable=True,
    )
    assert "CANONICAL SYSTEM GOVERNANCE: UNIFIED TIER-0 SYSTEM ANCHOR" not in free_out
    assert "Analyze liquidity sweeps concisely." in free_out
    assert resolve_prompt_capacity_tier("qwen/qwen3-14b:free", "openrouter") == PromptCapacityTier.COMPACT

    anthropic_client = SimpleNamespace(model="claude-sonnet-4-6", provider_name="anthropic")
    capable_out = PromptCompiler.compile_role_system_prompt(
        "Analyze liquidity sweeps concisely.",
        task_role="stage2_prescreen",
        client=anthropic_client,
        force_anchor_for_capable=True,
    )
    assert "CANONICAL SYSTEM GOVERNANCE: UNIFIED TIER-0 SYSTEM ANCHOR" in capable_out

    # Non-dict settings (e.g., MagicMock attr) must never crash compilation
    mock_client = MagicMock()
    mock_out = PromptCompiler.compile_role_system_prompt(
        "Evaluate risk.",
        task_role="risk_gate",
        client=mock_client,
        settings=mock_client.settings,
    )
    assert "Evaluate risk." in mock_out
