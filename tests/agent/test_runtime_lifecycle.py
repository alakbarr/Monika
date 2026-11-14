# ==============================================================================
# File: tests/agent/test_phase_and_runtime.py
# ==============================================================================

import socket
import pytest
from monika.application.agent.socket_lifecycle_guard import (
    retire_socket_ownership_safe,
    clear_socket_graveyard,
    drain_transports_after_abandonment,
)
from monika.application.agent.turn_phase_machine import (
    TurnPhaseMachine,
    TurnState,
    TurnVerdict,
    TurnPhase,
    IterationBudget,
)
from monika.core.config.role_profiles import get_role_capability_profile
from monika.infrastructure.llm.adaptive_thinking import (
    clamp_thinking_budget_to_answer_room,
    resolve_turn_thinking_budget,
)
from monika.infrastructure.providers.capabilities import (
    clamp_reasoning_effort,
    get_model_capabilities,
    resolve_effective_max_tokens,
)
from monika.application.agent.three_part_context_compressor import ThreePartContextCompressor


def test_socket_lifecycle_guard():
    # Create real socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ret = retire_socket_ownership_safe(s)
    assert ret is True

    # Test none socket
    assert retire_socket_ownership_safe(None) is False

    # Test graveyard cleanup
    cleaned = clear_socket_graveyard()
    assert cleaned >= 1


def test_iteration_budget():
    b = IterationBudget(max_iterations=5)
    assert b.can_proceed() is True
    assert b.consume() == 1
    assert b.consume() == 2

    # Refund
    b.refund(1)
    assert b.current_iteration == 1

    # Derive child budget
    child = b.derive_child(2)
    assert child.max_iterations == 2
    assert child.can_proceed() is True


def test_turn_phase_machine():
    phases_visited = []

    def prepare_h(state):
        phases_visited.append(TurnPhase.PREPARE)
        return TurnVerdict.FALLTHROUGH

    def assemble_h(state):
        phases_visited.append(TurnPhase.ASSEMBLE)
        return TurnVerdict.FALLTHROUGH

    def preflight_h(state):
        phases_visited.append(TurnPhase.PREFLIGHT)
        return TurnVerdict.FALLTHROUGH

    def api_call_h(state):
        phases_visited.append(TurnPhase.API_CALL)
        state.extracted_text = "Analysis complete."
        return TurnVerdict.FALLTHROUGH

    def normalize_h(state):
        phases_visited.append(TurnPhase.NORMALIZE)
        return TurnVerdict.FALLTHROUGH

    def finalize_h(state):
        phases_visited.append(TurnPhase.FINALIZE)
        return TurnVerdict.FALLTHROUGH

    machine = TurnPhaseMachine(
        budget=IterationBudget(max_iterations=3),
        prepare_handler=prepare_h,
        assemble_handler=assemble_h,
        preflight_handler=preflight_h,
        api_call_handler=api_call_h,
        normalize_handler=normalize_h,
        finalize_handler=finalize_h,
    )

    state = TurnState(turn_id="t1", session_id="s1", user_prompt="Analyze EURUSD")
    res = machine.run_turn(state)

    assert res.has_final_response is True
    assert TurnPhase.PREPARE in phases_visited
    assert TurnPhase.API_CALL in phases_visited
    assert TurnPhase.FINALIZE in phases_visited


def test_canonical_adaptive_thinking_and_sanitizer():
    profile = get_role_capability_profile("macro_judge")
    assert profile.allow_broker_write is False
    assert profile.default_thinking_budget == 2048
    assert get_role_capability_profile("stage1_fundamental").default_thinking_budget >= 4096

    budget = resolve_turn_thinking_budget(turn=2, called_tools={"get_macro_rates", "get_vix"}, domain_profile="trading")
    assert budget >= 1024
    clamped = clamp_thinking_budget_to_answer_room(budget=8000, max_tokens=4096, min_answer_tokens=2048)
    assert clamped == 2048

    caps = get_model_capabilities("claude-opus-5.5")
    assert caps.supports_structured_output is True
    assert clamp_reasoning_effort("o3-mini", "high") == "high"
    assert clamp_reasoning_effort("o1-mini", "high") == "medium"
    eff_max = resolve_effective_max_tokens(
        "gemini-2.5-flash",
        thinking_budget=4096,
        min_answer_headroom=2048,
    )
    assert eff_max >= 6144


def test_three_part_context_compressor():
    compressor = ThreePartContextCompressor(
        protect_first_n=1,
        protect_last_n=2,
        max_tool_output_chars=50,
        compression_threshold_tokens=20,
    )

    messages = [
        {"role": "system", "content": "Identity prompt"},  # Head
        {"role": "user", "content": "Old user prompt 1"},  # Middle
        {
            "role": "tool",
            "content": "A" * 200,  # Long tool output to be pruned
        },
        {"role": "assistant", "content": "Old response"},  # Middle
        {"role": "user", "content": "Recent prompt"},  # Tail
        {"role": "assistant", "content": "Recent reply"},  # Tail
    ]

    pruned, saved = compressor.prune_tool_results_determinist(messages)
    assert saved > 50
    assert "[... Deterministically pruned" in pruned[2]["content"]

    def mock_summarizer(text):
        return "Compacted history summary."

    compacted = compressor.compact(messages, summarizer_fn=mock_summarizer, force=True)
    assert len(compacted) < len(messages)
    assert compacted[0]["role"] == "system"  # Head preserved
    assert compacted[-1]["content"] == "Recent reply"  # Tail preserved
