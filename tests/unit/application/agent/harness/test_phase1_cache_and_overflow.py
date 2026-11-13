"""Targeted unit tests for Phase 1.3: instruction_loader, Frozen Zone A, vision token accounting, and 4-stage overflow recovery."""

from __future__ import annotations

from pathlib import Path
import pytest

from monika.application.agent.harness.context_compressor import ContextCompressor
from monika.application.analysis.prompt.prompt_assembler import (
    CANONICAL_GENERAL_CONSTITUTION,
    CANONICAL_TRADING_CONSTITUTION,
    PromptAssembler,
    get_canonical_constitution,
)
from monika.application.skills.instruction_loader import (
    build_instruction_reminder,
    clear_instruction_cache,
    load_workspace_instructions,
)
from monika.infrastructure.llm.context_compaction import ContextCompactionEngine


def test_instruction_loader_hierarchical_and_cached(tmp_path: Path) -> None:
    clear_instruction_cache()
    repo_root = tmp_path / "repo"
    sub_dir = repo_root / "src" / "pkg"
    sub_dir.mkdir(parents=True)
    (repo_root / ".git").mkdir()

    (repo_root / "AGENTS.md").write_text("Root instruction", encoding="utf-8")
    monika_dir = sub_dir / ".monika"
    monika_dir.mkdir()
    (monika_dir / "instructions.md").write_text("Subdir instruction", encoding="utf-8")

    items = load_workspace_instructions(cwd=sub_dir)
    assert len(items) == 2
    assert items[0].content == "Root instruction"
    assert items[1].content == "Subdir instruction"

    reminder1, digest1 = build_instruction_reminder(cwd=sub_dir)
    assert '<system-reminder type="workspace-instructions">' in reminder1
    assert "Root instruction" in reminder1
    assert "Subdir instruction" in reminder1

    reminder2, digest2 = build_instruction_reminder(cwd=sub_dir)
    assert digest1 == digest2
    assert reminder1 == reminder2


def test_canonical_constitution_and_3zone_prompt() -> None:
    assert get_canonical_constitution("trading") == CANONICAL_TRADING_CONSTITUTION
    assert get_canonical_constitution("coding") == CANONICAL_GENERAL_CONSTITUTION

    pack = PromptAssembler.assemble_3zone_prompt(
        zone_a_anchor="Role anchor",
        zone_b_context="Repo map",
        zone_c_volatile_tail="Tick=1.0850",
        domain_profile="coding",
        workspace_reminder='<system-reminder type="workspace-instructions">Rules</system-reminder>',
    )
    assert CANONICAL_GENERAL_CONSTITUTION in pack["zone_a_anchor"]
    assert "Tick=1.0850" in pack["zone_c_volatile_tail"]
    assert "workspace-instructions" in pack["zone_c_volatile_tail"]


def test_context_compactor_accounts_for_vision_tokens() -> None:
    compactor = ContextCompactionEngine()
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Inspect chart"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + ("A" * 4096)}},
                {"type": "image", "width": 1920, "height": 1080, "source": {"type": "base64", "data": "BBB"}},
            ],
        }
    ]
    text_only_tokens = compactor.calculate_history_tokens(
        [{"role": "user", "content": [{"type": "text", "text": "Inspect chart"}]}]
    )
    total_tokens = compactor.calculate_history_tokens(messages)
    assert total_tokens > text_only_tokens + 500


@pytest.mark.asyncio
async def test_context_compressor_4stage_overflow_recovery() -> None:
    compressor = ContextCompressor()
    huge_payload = "X" * 12000
    messages = [
        {"role": "system", "content": "Immutable system anchor"},
        {"role": "user", "content": "Analyze market"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "get_price_data", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "get_price_data", "content": huge_payload},
        {"role": "assistant", "content": "Mid summary EURUSD=1.0850"},
        {"role": "user", "content": "Next turn"},
        {"role": "assistant", "content": "Another turn " + ("Y" * 4000)},
        {"role": "user", "content": "Latest question"},
    ]
    recovered, stage = await compressor.recover_from_overflow_4stage(messages, max_context_chars=3000)
    assert stage in (2, 3, 4)
    assert recovered[0]["role"] == "system"
    assert sum(len(str(m.get("content", ""))) for m in recovered) <= 4500


def test_role_capability_profiles_and_prepared_call() -> None:
    from monika.core.config.profile_applicator import ALL_TASK_ROLES
    from monika.core.config.role_profiles import (
        get_role_capability_profile,
        validate_all_62_role_profiles,
    )
    from monika.infrastructure.providers.base_provider import prepare_provider_call

    profiles = validate_all_62_role_profiles()
    assert len(profiles) == 62
    for r in ALL_TASK_ROLES:
        assert r in profiles

    coding_p = get_role_capability_profile("coding_agent")
    assert coding_p.domain_profile == "coding"
    assert coding_p.allow_filesystem_write is True
    assert coding_p.allow_broker_write is False

    cua_p = get_role_capability_profile("cua_desktop_operator")
    assert cua_p.domain_profile == "cua"
    assert cua_p.allow_cua is True

    prep = prepare_provider_call("anthropic", "claude-sonnet-4-6", task_role="coding_agent", cache_breakpoint_budget=9)
    assert prep.thinking_enabled is True
    assert prep.temperature == 1.0
    assert prep.cache_breakpoint_budget == 4
    assert prep.preserve_tool_prefix is True

    prep_zero = prepare_provider_call("openai", "gpt-4o-mini", task_role="news_classification")
    assert prep_zero.thinking_enabled is False
    assert prep_zero.thinking_budget == 0
