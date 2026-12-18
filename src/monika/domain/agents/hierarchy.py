# ==============================================================================
# File: domain/agents/hierarchy.py
# ==============================================================================

"""
Canonical Hierarchical Multi-Agent Topology & Communication Invariants.

Enforces strict organizational boundaries:
- Orchestration Room: User <-> Monika <-> 8 Lead Agents ONLY (subagents excluded).
- 8 Domain Group Rooms (7 Trading/Research + 1 Engineering & Ops): Each Lead coordinates ONLY with its own subagents.
- Monika NEVER addresses a subagent directly (must route via Lead).
- Lead A NEVER addresses a subagent belonging to Group B.
- 5 Fast-Reflex (`decision_*`) roles appear in their group with inline model
  configuration, but free-form interactive chat to them is blocked (HTTP 400).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from monika.core.config.profile_applicator import ALL_TASK_ROLES
from monika.core.config.role_profiles import resolve_canonical_task_role

MONIKA_AGENT_ID = "monika"
ORCHESTRATION_GROUP_ID = "orchestration"

FAST_REFLEX_ROLES: frozenset[str] = frozenset(
    {
        "decision_news_realtime",
        "decision_trigger_validator",
        "decision_position_guard",
        "decision_chat_intent",
        "decision_exit_prescreen",
    }
)

CHAT_TIER_ROLES: tuple[str, ...] = (
    "chat_fast",
    "chat_medium",
    "chat_deep",
    "decision_chat_intent",
)

ENGINEERING_HARNESS_ROLES: tuple[str, ...] = (
    "coding_agent",
    "plan_architect",
    "code_reviewer",
    "repo_researcher",
    "cua_desktop_operator",
)

SYSTEM_UTILITY_ROLES: tuple[str, ...] = (
    "context_compaction",
    "voice_transcription",
)


class HierarchyViolationError(ValueError):
    """Raised when a cross-group or chain-of-command boundary is violated."""


class FastReflexChatBlockedError(ValueError):
    """Raised when free-form chat targets a sub-100ms FAST-REFLEX classifier role."""


@dataclass(frozen=True)
class AgentGroupSpec:
    """Immutable specification of an agent room in the Monika hierarchy."""

    group_id: str
    label: str
    description: str
    lead_role: str
    subagent_roles: tuple[str, ...]
    is_orchestration: bool = False

    @property
    def members(self) -> tuple[str, ...]:
        return (self.lead_role, *self.subagent_roles)


LEAD_AGENT_ROLES: tuple[str, ...] = (
    "stage1_fundamental",
    "stage2_per_asset_primary",
    "debate_judge",
    "portfolio_synthesis",
    "strategy_discovery",
    "news_digest",
    "deep_research_synthesizer",
    "plan_architect",
)

AGENT_GROUPS: tuple[AgentGroupSpec, ...] = (
    AgentGroupSpec(
        group_id=ORCHESTRATION_GROUP_ID,
        label="Orchestration",
        description=f"Command room chaired by Monika with the {len(LEAD_AGENT_ROLES)} Lead Agents only (subagents excluded).",
        lead_role=MONIKA_AGENT_ID,
        subagent_roles=LEAD_AGENT_ROLES,
        is_orchestration=True,
    ),
    AgentGroupSpec(
        group_id="macro",
        label="Macro Agent",
        description="Macroeconomic regime, central bank policy, COT positioning, and chronicle curation.",
        lead_role="stage1_fundamental",
        subagent_roles=(
            "stage1_escalation",
            "stage1_delta_revision",
            "stage1_shadow_check",
            "fundamental_verifier",
            "cot_precompute",
            "macro_chronicle_curator",
        ),
    ),
    AgentGroupSpec(
        group_id="asset_analyst",
        label="Asset Analyst Agent",
        description="Per-asset fundamental/technical/sentiment synthesis, prescreening, and adjudication.",
        lead_role="stage2_per_asset_primary",
        subagent_roles=(
            "specialist_macro",
            "specialist_sentiment",
            "specialist_technical",
            "stage2_per_asset_secondary",
            "stage2_session_trigger",
            "stage2_prescreen",
            "pattern_context_verifier",
            "adjudication_verifier",
            "decision_trigger_validator",
        ),
    ),
    AgentGroupSpec(
        group_id="judge",
        label="Judge Agent",
        description="Bull/Bear adversarial debate adjudication for trade opportunity approval.",
        lead_role="debate_judge",
        subagent_roles=(
            "debate_bull",
            "debate_bear",
            "adversarial_check",
        ),
    ),
    AgentGroupSpec(
        group_id="portfolio_manager",
        label="Portfolio Manager Agent",
        description="Portfolio correlation synthesis, post-trade reflection, and position guard/exit reflex.",
        lead_role="portfolio_synthesis",
        subagent_roles=(
            "trade_reflection",
            "decision_position_guard",
            "decision_exit_prescreen",
        ),
    ),
    AgentGroupSpec(
        group_id="strategy_discovery",
        label="Strategy Discovery Agent",
        description="Autonomous alpha hypothesis generation and quantitative strategy synthesis.",
        lead_role="strategy_discovery",
        subagent_roles=(),
    ),
    AgentGroupSpec(
        group_id="news",
        label="News Agent",
        description="Real-time RSS/breaking news classification, escalation, verification, and digests.",
        lead_role="news_digest",
        subagent_roles=(
            "news_classification",
            "news_classification_escalation",
            "news_classification_verifier",
            "news_digest_verifier",
            "news_digest_macro_overview",
            "decision_news_realtime",
        ),
    ),
    AgentGroupSpec(
        group_id="research",
        label="Research & Reporting Agent",
        description="Deep multi-source market research and executive institutional report synthesis.",
        lead_role="deep_research_synthesizer",
        subagent_roles=(
            "deep_research",
            "report_synthesizer",
        ),
    ),
    AgentGroupSpec(
        group_id="engineering_ops",
        label="Engineering & Ops Agent",
        description="Autonomous codebase planning, implementation, review, repository research, and desktop ops.",
        lead_role="plan_architect",
        subagent_roles=(
            "coding_agent",
            "code_reviewer",
            "repo_researcher",
            "cua_desktop_operator",
        ),
    ),
)

_GROUPS_BY_ID: dict[str, AgentGroupSpec] = {g.group_id: g for g in AGENT_GROUPS}
_ROLE_TO_GROUP: dict[str, str] = {}
for _grp in AGENT_GROUPS:
    if _grp.is_orchestration:
        continue
    _ROLE_TO_GROUP[_grp.lead_role] = _grp.group_id
    for _sub in _grp.subagent_roles:
        _ROLE_TO_GROUP[_sub] = _grp.group_id

_CANONICAL_ROLE_SET: frozenset[str] = frozenset(ALL_TASK_ROLES)


def list_agent_groups() -> tuple[AgentGroupSpec, ...]:
    """Return all 9 canonical rooms (Orchestration + 8 Domain Groups)."""
    return AGENT_GROUPS


def get_group_spec(group_id: str) -> Optional[AgentGroupSpec]:
    """Look up a canonical room spec by group_id."""
    return _GROUPS_BY_ID.get((group_id or "").strip().lower())


def get_group_for_role(role: str) -> Optional[str]:
    """Return the domain group_id that owns a canonical role (None for chat/harness/utilities)."""
    clean = (role or "").strip().lower()
    if clean == MONIKA_AGENT_ID:
        return ORCHESTRATION_GROUP_ID
    canon = resolve_canonical_task_role(clean, warn=False)
    return _ROLE_TO_GROUP.get(canon)


def is_fast_reflex_role(role: str) -> bool:
    """Return True if role is one of the 5 sub-100ms FAST-REFLEX classifier roles."""
    canon = resolve_canonical_task_role((role or "").strip().lower(), warn=False)
    return canon in FAST_REFLEX_ROLES


def is_valid_agent_id(agent_id: str) -> bool:
    """Return True if agent_id is 'monika' or a canonical task role (or known alias)."""
    clean = (agent_id or "").strip().lower()
    if not clean:
        return False
    if clean == MONIKA_AGENT_ID:
        return True
    canon = resolve_canonical_task_role(clean, warn=False)
    return canon in _CANONICAL_ROLE_SET


def normalize_agent_id(agent_id: str) -> Optional[str]:
    """Normalize an agent identifier to 'monika' or its canonical task role; None if unknown."""
    clean = (agent_id or "").strip().lower()
    if not clean:
        return None
    if clean == MONIKA_AGENT_ID:
        return MONIKA_AGENT_ID
    canon = resolve_canonical_task_role(clean, warn=False)
    return canon if canon in _CANONICAL_ROLE_SET else None


def validate_room_chat(
    *,
    group_id: str,
    sender_role: str,
    target_role: Optional[str] = None,
) -> tuple[AgentGroupSpec, str, str]:
    """
    Validate strict hierarchical routing for a room message.

    Returns `(group_spec, normalized_sender, normalized_target)`.
    Raises:
        KeyError: if group_id does not exist.
        FastReflexChatBlockedError: if target_role is a FAST-REFLEX classifier.
        HierarchyViolationError: if sender/target violates room or chain-of-command rules.
    """
    spec = get_group_spec(group_id)
    if spec is None:
        raise KeyError(f"Unknown agent group: {group_id!r}")

    raw_sender = (sender_role or "user").strip().lower()
    if raw_sender in ("user", MONIKA_AGENT_ID):
        norm_sender = raw_sender
    else:
        norm_sender = resolve_canonical_task_role(raw_sender, warn=False)

    if target_role is None or not target_role.strip():
        norm_target = spec.lead_role
    else:
        raw_target = target_role.strip().lower()
        norm_target = (
            MONIKA_AGENT_ID if raw_target == MONIKA_AGENT_ID else resolve_canonical_task_role(raw_target, warn=False)
        )

    if norm_target in FAST_REFLEX_ROLES:
        raise FastReflexChatBlockedError(
            f"Role '{norm_target}' is a sub-100ms FAST-REFLEX classifier and does not accept free-form chat."
        )

    if spec.is_orchestration:
        allowed_members = frozenset(spec.members)
        if norm_sender != "user" and norm_sender not in allowed_members:
            raise HierarchyViolationError(
                f"Sender '{norm_sender}' is not permitted in '{ORCHESTRATION_GROUP_ID}' "
                f"(Monika + {len(LEAD_AGENT_ROLES)} Leads only)."
            )
        if norm_target not in allowed_members:
            raise HierarchyViolationError(
                f"Target '{norm_target}' is not in '{ORCHESTRATION_GROUP_ID}'. "
                "Subagents cannot be addressed in Orchestration; coordinate via their Lead Agent."
            )
        return spec, norm_sender, norm_target

    group_members = frozenset(spec.members)
    if norm_target not in group_members:
        raise HierarchyViolationError(
            f"Target '{norm_target}' does not belong to group '{spec.group_id}'. Cross-group messaging is forbidden."
        )

    if norm_sender == MONIKA_AGENT_ID and norm_target != spec.lead_role:
        raise HierarchyViolationError(
            f"Monika cannot speak directly to subagent '{norm_target}'. Delegate through group lead '{spec.lead_role}'."
        )

    if norm_sender not in ("user", MONIKA_AGENT_ID) and norm_sender not in group_members:
        raise HierarchyViolationError(
            f"Agent '{norm_sender}' belongs to another group and cannot communicate inside '{spec.group_id}'."
        )

    return spec, norm_sender, norm_target


__all__ = [
    "AGENT_GROUPS",
    "AgentGroupSpec",
    "CHAT_TIER_ROLES",
    "ENGINEERING_HARNESS_ROLES",
    "FAST_REFLEX_ROLES",
    "FastReflexChatBlockedError",
    "HierarchyViolationError",
    "LEAD_AGENT_ROLES",
    "MONIKA_AGENT_ID",
    "ORCHESTRATION_GROUP_ID",
    "SYSTEM_UTILITY_ROLES",
    "get_group_for_role",
    "get_group_spec",
    "is_fast_reflex_role",
    "is_valid_agent_id",
    "list_agent_groups",
    "normalize_agent_id",
    "validate_room_chat",
]
