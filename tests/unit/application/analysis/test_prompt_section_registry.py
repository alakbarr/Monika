# ==============================================================================
# File: tests/unit/application/analysis/test_prompt_section_registry.py
# ==============================================================================

import pytest

from monika.application.analysis.prompt.prompt_section_registry import (
    DynamicContextOrder,
    PromptSectionOrder,
    PromptSectionRegistry,
)


def test_static_prompt_ordering_deterministic():
    registry = PromptSectionRegistry()

    # Register in reverse order
    registry.register_static_section("outputs", PromptSectionOrder.STRUCTURED_OUTPUTS, lambda: "SECTION_OUTPUTS")
    registry.register_static_section("harness", PromptSectionOrder.HARNESS_IDENTITY, lambda: "SECTION_HARNESS")
    registry.register_static_section("persona", PromptSectionOrder.CORE_PERSONA, lambda: "SECTION_PERSONA")
    registry.register_static_section("fortress", PromptSectionOrder.MECHANICAL_FORTRESS, lambda: "SECTION_FORTRESS")

    assembled = registry.assemble_static_prompt()
    lines = assembled.split("\n\n")

    assert lines == [
        "SECTION_HARNESS",
        "SECTION_PERSONA",
        "SECTION_FORTRESS",
        "SECTION_OUTPUTS",
    ]


def test_dynamic_context_delta_emission():
    registry = PromptSectionRegistry()

    state = {"cwd": "D:/monika", "goal": "Analyze EURUSD"}

    registry.register_dynamic_context("cwd", DynamicContextOrder.WORKING_DIRECTORY, lambda: f"CWD: {state['cwd']}")
    registry.register_dynamic_context("goal", DynamicContextOrder.ACTIVE_GOAL, lambda: f"GOAL: {state['goal']}")

    # First emission: should emit content + hash
    delta_1, hash_1 = registry.assemble_dynamic_context_delta(last_emitted_hash=None)
    assert delta_1 is not None
    assert "CWD: D:/monika" in delta_1
    assert "GOAL: Analyze EURUSD" in delta_1
    assert len(hash_1) == 64

    # Second emission with same state: should return None (no delta)
    delta_2, hash_2 = registry.assemble_dynamic_context_delta(last_emitted_hash=hash_1)
    assert delta_2 is None
    assert hash_2 == hash_1

    # Mutate state: should emit new delta
    state["goal"] = "Execute EURUSD buy limit"
    delta_3, hash_3 = registry.assemble_dynamic_context_delta(last_emitted_hash=hash_1)
    assert delta_3 is not None
    assert "GOAL: Execute EURUSD buy limit" in delta_3
    assert hash_3 != hash_1
