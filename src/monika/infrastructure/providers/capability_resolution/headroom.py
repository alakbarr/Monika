# ==============================================================================
# File: infrastructure/providers/capability_resolution/headroom.py
# ==============================================================================

"""Thinking budget resolution, token headroom cascades, and role parameter validation."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional

from monika.infrastructure.providers.capability_resolution.lookup import get_model_capabilities

# Single Source of Truth mapping qualitative effort/thinking levels to token budgets.
EFFORT_TO_BUDGET: dict[str, int] = {
    "none": 0,
    "off": 0,
    "minimal": 1024,
    "low": 2048,
    "medium": 4096,
    "high": 8192,
    "xhigh": 16384,
    "extended": 16384,
    "max": 32768,
}

# Total output-token floor when callers invoke provider reasoning helpers without max_tokens.
EFFORT_TO_MAX_TOKENS_FLOOR: dict[str, int] = dict(EFFORT_TO_BUDGET)

_MAX_TOKENS_HEADROOM_RESOLVED: ContextVar[bool] = ContextVar("monika_max_tokens_headroom_resolved", default=False)


def is_max_tokens_headroom_resolved() -> bool:
    """Return True when an outer call frame has already resolved thinking headroom on max_tokens."""
    return bool(_MAX_TOKENS_HEADROOM_RESOLVED.get())


@contextmanager
def headroom_already_resolved(enabled: bool = True) -> Iterator[None]:
    """Scoped ContextVar guard preventing double/triple thinking headroom addition across call layers."""
    token = _MAX_TOKENS_HEADROOM_RESOLVED.set(bool(enabled))
    try:
        yield
    finally:
        _MAX_TOKENS_HEADROOM_RESOLVED.reset(token)


def effort_to_thinking_budget(
    thinking_level: Optional[str],
    *,
    quantized: bool = False,
    default: int = 0,
) -> int:
    """Resolve a qualitative thinking level to a token budget using the canonical SSoT table."""
    lvl = thinking_level.strip().lower() if isinstance(thinking_level, str) else "none"
    if lvl in ("none", "off", ""):
        return 0
    raw = EFFORT_TO_BUDGET.get(lvl, default)
    if not quantized or raw <= 0:
        return raw
    from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

    return QuantizedThinkingAllocator.quantize(raw)


def budget_to_thinking_level(budget: Optional[int | float]) -> str:
    """Map a numeric thinking token budget back to a qualitative effort level."""
    if not isinstance(budget, (int, float)) or isinstance(budget, bool) or budget <= 0:
        return "none"
    val = int(budget)
    if val <= 1024:
        return "minimal"
    if val <= 2048:
        return "low"
    if val <= 6999:
        return "medium"
    if val <= 12999:
        return "high"
    if val <= 23999:
        return "xhigh"
    return "max"


@dataclass(frozen=True)
class EffectiveRoleParams:
    """Resolved base/effective max_tokens and quantized thinking configuration for a role slot."""

    raw_max_tokens: int
    effective_max_tokens: int
    thinking_level: str
    thinking_budget: int
    canonical_role: str


def resolve_effective_max_tokens(
    model_name: Optional[str],
    provider_name: Optional[str] = None,
    requested_max_tokens: Optional[int] = None,
    thinking_budget: Optional[int] = None,
    thinking_level: Optional[str] = None,
    settings: Optional[dict] = None,
    min_answer_headroom: int = 4096,
    max_tokens_includes_thinking: bool = False,
) -> int:
    """
    Multi-Tier Max Output Tokens Resolution Cascade:
    1. Explicit settings override (llm.models.<model>.max_tokens or llm.providers.<prov>.max_tokens).
    2. Provider strict hardware/API ceilings (Groq, DeepSeek Direct).
    3. ModelCapabilities table lookup with prefix/suffix normalization.
    4. Thinking-aware auto-expansion: if thinking is active, ensures
       effective_max_tokens >= thinking_budget + min_answer_headroom (capped at model ceiling).
    5. Respect caller requested_max_tokens when larger, clamped to hard ceiling.
    6. Safe lower bound default.
    """
    from monika.core.config.antigravity_spec import base_provider_name

    clean_model = str(model_name).strip().lower() if isinstance(model_name, str) else ""
    clean_prov = base_provider_name(provider_name) if isinstance(provider_name, str) else ""

    settings_max_tokens: Optional[int] = None
    if isinstance(settings, dict):
        llm_cfg = settings.get("llm", {})
        if isinstance(llm_cfg, dict):
            models_cfg = llm_cfg.get("models", {})
            if isinstance(models_cfg, dict) and clean_model in models_cfg:
                m_entry = models_cfg[clean_model]
                if isinstance(m_entry, dict) and "max_tokens" in m_entry:
                    settings_max_tokens = int(m_entry["max_tokens"])
            if settings_max_tokens is None:
                provs_cfg = llm_cfg.get("providers", {})
                if isinstance(provs_cfg, dict) and clean_prov in provs_cfg:
                    p_entry = provs_cfg[clean_prov]
                    if isinstance(p_entry, dict) and "max_tokens" in p_entry:
                        settings_max_tokens = int(p_entry["max_tokens"])

    caps = get_model_capabilities(clean_model)
    model_ceiling = caps.max_output_tokens if caps and caps.max_output_tokens else 8192

    if "groq" in clean_prov or "groq" in clean_model:
        if "oss" in clean_model:
            model_ceiling = min(model_ceiling, 65536)
        elif "qwen" in clean_model or "70b" in clean_model:
            model_ceiling = min(model_ceiling, 32768)
        else:
            model_ceiling = min(model_ceiling, 8192)
    elif clean_prov == "deepseek" and "openrouter" not in clean_prov:
        model_ceiling = min(model_ceiling, 8192)
    elif ("openrouter" in clean_prov or "openrouter" in clean_model) and "deepseek" in clean_model:
        model_ceiling = max(model_ceiling, 32768)
    elif "claude-3-7" in clean_model or "claude-3.7" in clean_model:
        model_ceiling = max(model_ceiling, 64000)
    elif any(k in clean_model for k in ("gemini-2.0", "gemini-2.5", "gemini-3")):
        model_ceiling = max(model_ceiling, 65536)
    elif any(k in clean_model for k in ("o1", "o3")):
        model_ceiling = max(model_ceiling, 65536)

    if isinstance(thinking_level, str):
        lvl = thinking_level.strip().lower()
    else:
        lvl = "none"
    resolved_budget = (
        int(thinking_budget)
        if isinstance(thinking_budget, (int, float)) and not isinstance(thinking_budget, bool) and thinking_budget > 0
        else EFFORT_TO_BUDGET.get(lvl, 0)
    )

    eff_requested = (
        requested_max_tokens
        if (
            isinstance(requested_max_tokens, (int, float))
            and not isinstance(requested_max_tokens, bool)
            and requested_max_tokens > 0
        )
        else settings_max_tokens
    )

    if (
        max_tokens_includes_thinking
        and isinstance(eff_requested, (int, float))
        and not isinstance(eff_requested, bool)
        and eff_requested > 0
    ):
        if resolved_budget > 0:
            min_viable = min(resolved_budget + 1024, model_ceiling)
            effective = max(int(eff_requested), min_viable)
            return min(effective, model_ceiling)
        return min(int(eff_requested), model_ceiling)

    if resolved_budget > 0:
        needed = resolved_budget + min_answer_headroom
        if isinstance(eff_requested, (int, float)) and not isinstance(eff_requested, bool) and eff_requested > 0:
            needed = max(needed, int(eff_requested) + resolved_budget)
        elif model_ceiling >= 32768:
            needed = max(needed, resolved_budget + 16384)
        effective = min(needed, model_ceiling)
        effective = max(effective, min(min_answer_headroom, model_ceiling))
    else:
        if isinstance(eff_requested, (int, float)) and not isinstance(eff_requested, bool) and eff_requested > 0:
            effective = min(int(eff_requested), model_ceiling)
        else:
            effective = min(8192, model_ceiling)

    return effective


def resolve_effective_role_params(
    *,
    task_role: Optional[str],
    model_name: str,
    provider_name: str,
    role_config: Dict[str, Any],
    thinking_level: Optional[str],
    settings: Optional[dict] = None,
    min_answer_tokens: int = 1024,
) -> EffectiveRoleParams:
    """Resolve canonical role thinking level, quantized budget, and single-pass effective max_tokens."""
    from monika.core.config.role_profiles import resolve_canonical_task_role
    from monika.infrastructure.llm.adaptive_thinking import (
        PerSymbolAdaptiveThinkingAllocator,
        QuantizedThinkingAllocator,
        clamp_thinking_budget_to_answer_room,
    )

    canonical_role = resolve_canonical_task_role(task_role or "", warn=False)
    raw_val = role_config.get("max_tokens", 8192)
    raw_max_tokens = (
        int(raw_val)
        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) and int(raw_val) > 0
        else 8192
    )

    is_zero_role = canonical_role.lower() in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES
    explicit_zero = role_config.get("thinking_budget") == 0
    is_disabled = is_zero_role or explicit_zero or str(thinking_level or "none").strip().lower() in ("none", "off", "")

    if is_disabled:
        eff_max = resolve_effective_max_tokens(
            model_name=model_name,
            provider_name=provider_name,
            requested_max_tokens=raw_max_tokens,
            thinking_budget=0,
            thinking_level="none",
            settings=settings,
        )
        return EffectiveRoleParams(
            raw_max_tokens=raw_max_tokens,
            effective_max_tokens=eff_max,
            thinking_level="none",
            thinking_budget=0,
            canonical_role=canonical_role,
        )

    eff_level = str(thinking_level or "medium").strip().lower()
    base_b = effort_to_thinking_budget(eff_level, quantized=True, default=4096)
    adaptive_budget = PerSymbolAdaptiveThinkingAllocator.get_thinking_budget_for_task(
        canonical_role, base_budget=base_b
    )
    if adaptive_budget <= 0:
        eff_max = resolve_effective_max_tokens(
            model_name=model_name,
            provider_name=provider_name,
            requested_max_tokens=raw_max_tokens,
            thinking_budget=0,
            thinking_level="none",
            settings=settings,
        )
        return EffectiveRoleParams(
            raw_max_tokens=raw_max_tokens,
            effective_max_tokens=eff_max,
            thinking_level="none",
            thinking_budget=0,
            canonical_role=canonical_role,
        )

    eff_max = resolve_effective_max_tokens(
        model_name=model_name,
        provider_name=provider_name,
        requested_max_tokens=raw_max_tokens,
        thinking_budget=adaptive_budget,
        thinking_level=eff_level,
        settings=settings,
    )
    clamped_budget = adaptive_budget
    if isinstance(eff_max, int) and eff_max > min_answer_tokens:
        clamped_budget = clamp_thinking_budget_to_answer_room(
            adaptive_budget, max_tokens=eff_max, min_answer_tokens=min_answer_tokens
        )
    quantized_budget = QuantizedThinkingAllocator.quantize(clamped_budget) if clamped_budget > 0 else 0
    return EffectiveRoleParams(
        raw_max_tokens=raw_max_tokens,
        effective_max_tokens=eff_max,
        thinking_level=eff_level if quantized_budget > 0 else "none",
        thinking_budget=quantized_budget,
        canonical_role=canonical_role,
    )


def validate_role_token_headroom(
    settings: Optional[Dict[str, Any]],
    default_min_output_reserve: int = 1024,
) -> Dict[str, Any]:
    """Validate task_roles token budgets against thinking_budget + min_output_reserve invariant."""
    level_budgets = EFFORT_TO_BUDGET
    coding_or_analysis_hints = (
        "coding",
        "code_",
        "plan_",
        "research",
        "cua_",
        "stage",
        "specialist",
        "judge",
        "adjudicat",
    )
    errors: List[str] = []
    conflicts: List[Dict[str, Any]] = []

    llm_cfg = settings.get("llm", {}) if isinstance(settings, dict) else {}
    task_roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg, dict) else {}
    if not isinstance(task_roles, dict):
        return {"ok": True, "errors": [], "conflicts": []}

    for role_name, role_cfg in task_roles.items():
        if not isinstance(role_cfg, dict):
            continue
        max_tok = role_cfg.get("max_tokens")
        if max_tok is not None and (not isinstance(max_tok, int) or isinstance(max_tok, bool) or max_tok <= 0):
            errors.append(f"task_roles.{role_name}.max_tokens must be a positive int, got {max_tok!r}")
            continue

        min_reserve = (
            max(2048, default_min_output_reserve)
            if any(h in str(role_name).lower() for h in coding_or_analysis_hints)
            else default_min_output_reserve
        )
        raw_tb = role_cfg.get("thinking_budget")
        raw_thinking = role_cfg.get("thinking")
        pairs: List[tuple[str, str]] = []
        if isinstance(raw_thinking, str):
            pairs.append(("default", raw_thinking))
        elif isinstance(raw_thinking, dict):
            for prov_key, lvl_val in raw_thinking.items():
                if isinstance(lvl_val, str):
                    pairs.append((str(prov_key), lvl_val))

        if max_tok is not None:
            for slot_key, lvl_str in pairs:
                budget = (
                    raw_tb
                    if isinstance(raw_tb, int) and not isinstance(raw_tb, bool) and raw_tb > 0
                    else level_budgets.get(lvl_str.strip().lower(), 0)
                )
                if budget > 0 and max_tok < budget + min_reserve:
                    conflicts.append(
                        {
                            "role": role_name,
                            "slot": slot_key,
                            "max_tokens": max_tok,
                            "thinking": lvl_str,
                            "thinking_budget": budget,
                            "required_min_max_tokens": budget + min_reserve,
                            "min_output_reserve": min_reserve,
                        }
                    )

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "conflicts": conflicts,
    }


__all__ = [
    "EFFORT_TO_BUDGET",
    "EFFORT_TO_MAX_TOKENS_FLOOR",
    "EffectiveRoleParams",
    "budget_to_thinking_level",
    "effort_to_thinking_budget",
    "headroom_already_resolved",
    "is_max_tokens_headroom_resolved",
    "resolve_effective_max_tokens",
    "resolve_effective_role_params",
    "validate_role_token_headroom",
]
