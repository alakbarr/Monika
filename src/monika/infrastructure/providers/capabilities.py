# ==============================================================================
# File: infrastructure/providers/capabilities.py
# ==============================================================================

"""
Declarative Model Capabilities Resolver facade.
Delegates lookup, context limit cascades, and headroom math to
`monika.infrastructure.providers.capability_resolution`.
"""

from monika.infrastructure.providers.capabilities_catalog import (
    DEFAULT_CAPABILITIES,
    MODEL_CAPABILITIES,
    ModelCapabilities,
)
from monika.infrastructure.providers.capability_resolution import (
    DECISION_MODEL_OPENROUTER_ALIASES,
    EFFORT_TO_BUDGET,
    EFFORT_TO_MAX_TOKENS_FLOOR,
    EffectiveRoleParams,
    budget_to_thinking_level,
    clamp_reasoning_effort,
    effort_to_thinking_budget,
    get_capabilities,
    get_model_capabilities,
    headroom_already_resolved,
    is_max_tokens_headroom_resolved,
    map_effort_for_model,
    normalize_decision_model_alias,
    resolve_effective_context_window,
    resolve_effective_max_tokens,
    resolve_effective_role_params,
    resolve_stale_timeout_floor,
    validate_role_token_headroom,
)

__all__ = [
    "DECISION_MODEL_OPENROUTER_ALIASES",
    "DEFAULT_CAPABILITIES",
    "EFFORT_TO_BUDGET",
    "EFFORT_TO_MAX_TOKENS_FLOOR",
    "MODEL_CAPABILITIES",
    "EffectiveRoleParams",
    "ModelCapabilities",
    "budget_to_thinking_level",
    "clamp_reasoning_effort",
    "effort_to_thinking_budget",
    "get_capabilities",
    "get_model_capabilities",
    "headroom_already_resolved",
    "is_max_tokens_headroom_resolved",
    "map_effort_for_model",
    "normalize_decision_model_alias",
    "resolve_effective_context_window",
    "resolve_effective_max_tokens",
    "resolve_effective_role_params",
    "resolve_stale_timeout_floor",
    "validate_role_token_headroom",
]
