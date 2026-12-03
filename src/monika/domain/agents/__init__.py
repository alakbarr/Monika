# ==============================================================================
# File: domain/agents/__init__.py
# ==============================================================================

"""Pure domain rules for Monika hierarchical multi-agent coordination."""

from monika.domain.agents.hierarchy import (
    AGENT_GROUPS,
    CHAT_TIER_ROLES,
    ENGINEERING_HARNESS_ROLES,
    FAST_REFLEX_ROLES,
    LEAD_AGENT_ROLES,
    MONIKA_AGENT_ID,
    ORCHESTRATION_GROUP_ID,
    SYSTEM_UTILITY_ROLES,
    AgentGroupSpec,
    FastReflexChatBlockedError,
    HierarchyViolationError,
    get_group_for_role,
    get_group_spec,
    is_fast_reflex_role,
    is_valid_agent_id,
    list_agent_groups,
    validate_room_chat,
)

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
    "validate_room_chat",
]
