"""Unit and contract tests for Phase 2: cacheable interactive prompt, self-awareness hub, and skills hygiene."""

from __future__ import annotations

from pathlib import Path

from monika.application.agent.chat._interactive_prompt_blocks import (
    MONIKA_SELF_HELP_GUIDANCE,
    build_concise_runtime_snapshot,
    build_interactive_chat_role_directive,
    is_interactive_chat_role,
)
from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
from monika.application.skills.skill_manager import PROTECTED_SKILLS


def test_interactive_prompt_blocks_and_concise_runtime_snapshot() -> None:
    """Covers interactive role detection, static directive (standard + caveman), and concise runtime snapshot."""
    assert is_interactive_chat_role("chat_telegram") is True
    assert is_interactive_chat_role("chat_interactive_reasoning") is True
    assert is_interactive_chat_role("stage_2_per_asset") is False
    assert is_interactive_chat_role(None) is False

    base = build_interactive_chat_role_directive(
        platform_info={"os_name": "Windows", "shell_name": "powershell"},
        caveman_mode=False,
    )
    assert "monika-platform-guide" in base
    assert "get_market_quote" in base
    assert "CAVEMAN MODE" not in base

    caveman = build_interactive_chat_role_directive(
        platform_info={"os_name": "Windows", "shell_name": "powershell"},
        caveman_mode=True,
    )
    assert "CAVEMAN MODE" in caveman

    snap_plain = build_concise_runtime_snapshot(paper_enabled=True, open_live_count=1, open_paper_count=2)
    assert "Mode: PAPER" in snap_plain
    assert "Open Live: 1, Open Paper: 2" in snap_plain
    assert "<user_memory_notes>" not in snap_plain

    snap_notes = build_concise_runtime_snapshot(
        paper_enabled=False,
        risk_status="ACTIVE",
        user_memory_notes=["[CHAT_MEMORY_USER] pref: avoid EURUSD Asia"],
    )
    assert "Mode: LIVE" in snap_notes
    assert "Risk: ACTIVE" in snap_notes
    assert "<user_memory_notes>" in snap_notes
    assert "(MANDATORY)" not in snap_notes


def test_compile_four_block_prompt_separates_interactive_chat_from_stage2_self_check() -> None:
    """Interactive chat roles get MONIKA_SELF_HELP_GUIDANCE and interactive grounding check, never Stage-2 confluence_score."""
    compiled = compile_four_block_prompt(
        task_role="chat_telegram",
        domain_profile="trading",
        task_prompt="bagaimana dengan xauusd?",
        settings={},
        model_name="gemini-3.5-flash-lite",
        provider_name="gemini",
        include_skills_index=True,
    )
    assert "monika-platform-guide" in compiled.system_prompt
    assert "INTERACTIVE QUALITY & GROUNDING CHECK" in compiled.self_check_suffix
    assert "confluence_score" not in compiled.self_check_suffix

    # COMPACT tier interactive chat gets interactive checklist, never submit_asset_analysis
    compiled_compact = compile_four_block_prompt(
        task_role="chat_telegram",
        domain_profile="trading",
        task_prompt="bagaimana dengan xauusd?",
        settings={},
        model_name="qwen2.5:7b",
        provider_name="ollama",
        include_skills_index=True,
    )
    assert "COMPACT INTERACTIVE CHECKLIST" in compiled_compact.block4_scaffold
    assert "submit_asset_analysis" not in compiled_compact.block4_scaffold


def test_monika_platform_guide_hub_skill_and_skills_hygiene() -> None:
    """Self-awareness hub skill is protected, clean, and trading skills contain zero hardcoded XAUUSD 2645/2650 templates."""
    hub_path = Path("skills/general/monika-platform-guide/SKILL.md")
    assert hub_path.exists()
    hub_text = hub_path.read_text(encoding="utf-8")
    assert "monika_platform_guide" in PROTECTED_SKILLS
    assert "PRD.md" in hub_text
    assert "search_tools" in hub_text
    assert "3.0%" not in hub_text
    assert "6.0%" not in hub_text

    persona = Path("skills/trading/telegram-persona/SKILL.md").read_text(encoding="utf-8")
    tutor = Path("skills/trading/trading-tutor/SKILL.md").read_text(encoding="utf-8")
    risk_skill = Path("skills/trading/risk-management-principles/SKILL.md").read_text(encoding="utf-8")
    idr_skill = Path("skills/trading/emerging-markets-idr/SKILL.md").read_text(encoding="utf-8")
    quant_skill = Path("skills/trading/quant-research-workflow/SKILL.md").read_text(encoding="utf-8")

    assert "2645.20" not in persona
    assert "2668.00" not in persona
    assert "2650.00" not in tutor
    assert "1.08500" not in risk_skill
    assert "get_treasury_yields()" in idr_skill
    assert "run_backtest(" not in quant_skill
    assert MONIKA_SELF_HELP_GUIDANCE
