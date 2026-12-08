# ==============================================================================
# Package: monika.infrastructure.providers.capability_resolution
# ==============================================================================

"""Modular capability lookup, context limits, and thinking headroom resolution."""

from monika.infrastructure.providers.capability_resolution.context_limits import (
    clamp_reasoning_effort,
    map_effort_for_model,
    resolve_effective_context_window,
    resolve_stale_timeout_floor,
)
from monika.infrastructure.providers.capability_resolution.headroom import (
    EFFORT_TO_BUDGET,
    EFFORT_TO_MAX_TOKENS_FLOOR,
    EffectiveRoleParams,
    budget_to_thinking_level,
    effort_to_thinking_budget,
    headroom_already_resolved,
    is_max_tokens_headroom_resolved,
    resolve_effective_max_tokens,
    resolve_effective_role_params,
    validate_role_token_headroom,
)
from monika.infrastructure.providers.capability_resolution.lookup import (
    DECISION_MODEL_OPENROUTER_ALIASES,
    DEFAULT_CAPABILITIES,
    OPENROUTER_NATIVE_DECISION_MODELS,
    ModelCapabilities,
    get_capabilities,
    get_model_capabilities,
    is_openrouter_native_decision_model,
    normalize_decision_model_alias,
)

__all__ = [
    "DECISION_MODEL_OPENROUTER_ALIASES",
    "DEFAULT_CAPABILITIES",
    "EFFORT_TO_BUDGET",
    "EFFORT_TO_MAX_TOKENS_FLOOR",
    "OPENROUTER_NATIVE_DECISION_MODELS",
    "EffectiveRoleParams",
    "ModelCapabilities",
    "budget_to_thinking_level",
    "clamp_reasoning_effort",
    "effort_to_thinking_budget",
    "get_capabilities",
    "get_model_capabilities",
    "headroom_already_resolved",
    "is_max_tokens_headroom_resolved",
    "is_openrouter_native_decision_model",
    "map_effort_for_model",
    "normalize_decision_model_alias",
    "resolve_effective_context_window",
    "resolve_effective_max_tokens",
    "resolve_effective_role_params",
    "resolve_stale_timeout_floor",
    "validate_role_token_headroom",
]
