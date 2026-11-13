"""
Role Capability Profiles covering all 62 Monika task roles across 6 domain profiles:
`trading`, `coding`, `research`, `cua`, `chat`, `subagent`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

from monika.core.config.profile_applicator import ALL_TASK_ROLES


@dataclass(frozen=True, slots=True)
class RoleCapabilityProfile:
    """Immutable capability, budget, and safety policy for a task role."""

    role_name: str
    domain_profile: str  # 'trading' | 'coding' | 'research' | 'cua' | 'chat' | 'subagent'
    allowed_tool_categories: Tuple[str, ...]
    allow_broker_write: bool = False
    allow_filesystem_write: bool = False
    allow_cua: bool = False
    default_thinking_budget: int = 1024
    max_turns: int = 15
    max_turn_cost_usd: float = 0.35


_ZERO_THINKING_SET = frozenset(
    {
        "news_classification",
        "news_classification_escalation",
        "news_classification_verifier",
        "news_digest",
        "news_digest_macro_overview",
        "news_digest_verifier",
        "fundamental_verifier",
        "stage1_shadow_check",
        "stage2_prescreen",
        "jev_news_realtime",
        "jev_trigger_validator",
        "jev_position_guard",
        "jev_telegram_intent",
        "jev_exit_prescreen",
        "jev_confluence_gate",
        "jev_session_timing_gate",
        "jev_debate_evaluator",
        "pattern_context_verifier",
        "summarizer",
        "context_compaction",
        "voice_transcription",
    }
)

_EXECUTION_ROLES = frozenset(
    {
        "stage2_per_asset_primary",
        "stage2_per_asset_secondary",
        "stage2_adjudicator",
        "portfolio_manager_per_trade",
        "risk_gate",
    }
)

_CODING_ROLES = frozenset(
    {
        "coding_agent",
        "code_reviewer",
        "repo_researcher",
        "plan_architect",
    }
)

_CUA_ROLES = frozenset(
    {
        "cua_desktop_operator",
    }
)

_RESEARCH_ROLES = frozenset(
    {
        "deep_research",
        "deep_research_synthesizer",
        "strategy_discovery",
        "report_synthesizer",
        "macro_chronicle_curator",
    }
)

_CHAT_ROLES = frozenset(
    {
        "chat_telegram",
        "chat_telegram_medium",
        "chat_telegram_complex",
        "chat_interactive_fast",
        "chat_interactive_balanced",
        "chat_interactive_reasoning",
        "chat_interactive_pro",
        "voice_transcription",
    }
)

_SUBAGENT_ROLES = frozenset(
    {
        "specialist_technical",
        "specialist_sentiment",
        "specialist_macro",
        "debate_bear",
        "debate_bull",
        "debate_judge",
        "risk_gate_conservative",
        "risk_gate_aggressive",
        "risk_gate_neutral",
        "adversarial_check",
        "summarizer",
        "context_compaction",
    }
)


def _build_profile(role_name: str) -> RoleCapabilityProfile:
    if role_name in _CODING_ROLES:
        can_write = role_name in ("coding_agent", "plan_architect")
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="coding",
            allowed_tool_categories=("CORE", "CODING", "SHELL", "FILESYSTEM", "GIT", "SEARCH"),
            allow_broker_write=False,
            allow_filesystem_write=can_write,
            allow_cua=False,
            default_thinking_budget=10000 if role_name in ("coding_agent", "plan_architect") else 4096,
            max_turns=30 if role_name == "coding_agent" else 15,
            max_turn_cost_usd=3.50,
        )

    if role_name in _CUA_ROLES:
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="cua",
            allowed_tool_categories=("CORE", "CUA", "BROWSER", "FILESYSTEM"),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_cua=True,
            default_thinking_budget=4096,
            max_turns=25,
            max_turn_cost_usd=2.50,
        )

    if role_name in _RESEARCH_ROLES:
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="research",
            allowed_tool_categories=("CORE", "WEB", "MACRO", "SENTIMENT", "MEMORY"),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_cua=False,
            default_thinking_budget=10000 if "deep_research" in role_name else 4096,
            max_turns=20,
            max_turn_cost_usd=2.00,
        )

    if role_name in _CHAT_ROLES:
        budget = (
            0
            if role_name in _ZERO_THINKING_SET
            else (4096 if ("complex" in role_name or "reasoning" in role_name or "pro" in role_name) else 1024)
        )
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="chat",
            allowed_tool_categories=("CORE", "MACRO", "TECHNICAL", "POSITION", "WEB"),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_cua=False,
            default_thinking_budget=budget,
            max_turns=12,
            max_turn_cost_usd=1.00,
        )

    if role_name in _SUBAGENT_ROLES:
        budget = 0 if role_name in _ZERO_THINKING_SET else 4096
        return RoleCapabilityProfile(
            role_name=role_name,
            domain_profile="subagent",
            allowed_tool_categories=("CORE", "MACRO", "TECHNICAL", "SENTIMENT", "POSITION"),
            allow_broker_write=False,
            allow_filesystem_write=False,
            allow_cua=False,
            default_thinking_budget=budget,
            max_turns=10,
            max_turn_cost_usd=0.50,
        )

    # Default: trading domain role
    budget = 0 if role_name in _ZERO_THINKING_SET else 4096
    return RoleCapabilityProfile(
        role_name=role_name,
        domain_profile="trading",
        allowed_tool_categories=("CORE", "MACRO", "TECHNICAL", "SENTIMENT", "EXECUTION", "POSITION"),
        allow_broker_write=(role_name in _EXECUTION_ROLES),
        allow_filesystem_write=False,
        allow_cua=False,
        default_thinking_budget=budget,
        max_turns=15,
        max_turn_cost_usd=0.35,
    )


ROLE_CAPABILITY_PROFILES: Dict[str, RoleCapabilityProfile] = {role: _build_profile(role) for role in ALL_TASK_ROLES}


def get_role_capability_profile(role_name: str) -> RoleCapabilityProfile:
    """Resolve the immutable capability profile for `role_name`, falling back to fail-closed read-only trading."""
    key = (role_name or "").strip()
    if key in ROLE_CAPABILITY_PROFILES:
        return ROLE_CAPABILITY_PROFILES[key]
    return RoleCapabilityProfile(
        role_name=key or "unknown",
        domain_profile="trading",
        allowed_tool_categories=("CORE",),
        allow_broker_write=False,
        allow_filesystem_write=False,
        allow_cua=False,
        default_thinking_budget=1024,
        max_turns=10,
        max_turn_cost_usd=0.35,
    )


def validate_all_62_role_profiles() -> Dict[str, RoleCapabilityProfile]:
    """Verify all 62 canonical task roles have an explicit RoleCapabilityProfile."""
    missing = [r for r in ALL_TASK_ROLES if r not in ROLE_CAPABILITY_PROFILES]
    if missing:
        raise ValueError(f"Missing RoleCapabilityProfile definitions for roles: {missing}")
    return dict(ROLE_CAPABILITY_PROFILES)
