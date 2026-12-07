# ==============================================================================
# Package: monika.core.config
# File: role_wall_clock.py
# ==============================================================================

"""Single source of truth for domain and task-role wall-clock / cost budgets."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from monika.core.config.role_profiles import resolve_canonical_task_role

DOMAIN_BUDGET_FALLBACKS: dict[str, tuple[Optional[float], Optional[float]]] = {
    "trading": (1.50, 180.0),
    "coding": (3.50, 600.0),
    "research": (2.00, 300.0),
    "cua": (2.00, 300.0),
    "chat": (1.00, 120.0),
    "general": (0.75, 180.0),
    "subagent": (1.00, 180.0),
}

_CHAT_THINKING_FLOORS: dict[str, float] = {
    "xhigh": 600.0,
    "max": 600.0,
    "extended": 600.0,
    "high": 360.0,
    "medium": 240.0,
}

_DEFAULT_THINKING_FLOORS: dict[str, float] = {
    "xhigh": 720.0,
    "max": 720.0,
    "extended": 720.0,
    "high": 480.0,
    "medium": 300.0,
}


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if value:
        return dict(value)
    return {}


def resolve_role_thinking_level(role_cfg: Mapping[str, Any] | None) -> str:
    """Deterministically extract a lowercase thinking effort level from a task role config."""
    raw = (role_cfg or {}).get("thinking")
    if isinstance(raw, str):
        return raw.strip().lower() or "none"
    if isinstance(raw, Mapping):
        for key in ("primary", "antigravity", "gemini"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip().lower()
        for val in raw.values():
            if isinstance(val, str) and val.strip():
                return val.strip().lower()
    return "none"


def resolve_thinking_wall_clock_floor(thinking_level: str, domain_profile: str = "trading") -> float:
    """Return the minimum wall-clock seconds warranted by a role's thinking effort level."""
    table = _CHAT_THINKING_FLOORS if domain_profile == "chat" else _DEFAULT_THINKING_FLOORS
    return table.get(thinking_level.strip().lower(), 0.0)


def resolve_role_wall_clock_budget(
    settings: Any,
    domain_profile: str = "trading",
    task_role: Optional[str] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Resolve (max_turn_cost_usd, max_wall_clock_seconds) across domain_budgets and TaskRoleConfig."""
    cfg = settings or {}
    harness_raw = cfg.get("harness", {}) if isinstance(cfg, dict) else getattr(cfg, "harness", {}) or {}
    harness_cfg = _as_dict(harness_raw)
    domain_budgets = harness_cfg.get("domain_budgets", {}) or {}
    prof_raw = domain_budgets.get(domain_profile, {}) if isinstance(domain_budgets, dict) else {}
    prof_cfg = _as_dict(prof_raw)

    fb_cost, fb_wall = DOMAIN_BUDGET_FALLBACKS.get(domain_profile, (0.35, 45.0))
    cost_cap = prof_cfg.get("max_turn_cost_usd", fb_cost)
    wall_cap = prof_cfg.get("max_wall_clock_seconds", fb_wall)

    explicit_wall_override = False
    thinking_level = "none"
    if task_role:
        llm_raw = cfg.get("llm", {}) if isinstance(cfg, dict) else getattr(cfg, "llm", {}) or {}
        llm_cfg = _as_dict(llm_raw)
        roles = llm_cfg.get("task_roles")
        if isinstance(roles, dict):
            raw_role_cfg = roles.get(task_role)
            if raw_role_cfg is None:
                canonical = resolve_canonical_task_role(task_role, warn=False)
                raw_role_cfg = roles.get(canonical)
            role_cfg = _as_dict(raw_role_cfg)
            if role_cfg:
                if role_cfg.get("max_turn_cost_usd") is not None:
                    cost_cap = role_cfg["max_turn_cost_usd"]
                if role_cfg.get("max_wall_clock_seconds") is not None:
                    wall_cap = role_cfg["max_wall_clock_seconds"]
                    explicit_wall_override = True
                thinking_level = resolve_role_thinking_level(role_cfg)
                if (
                    thinking_level == "none"
                    and isinstance(role_cfg.get("primary"), str)
                    and role_cfg["primary"].strip()
                ):
                    from monika.core.models.resolver import resolve_reasoning_config

                    r_spec = resolve_reasoning_config(role_cfg["primary"])
                    if r_spec.supported and r_spec.default_effort:
                        thinking_level = r_spec.default_effort.strip().lower()

    resolved_cost = None if cost_cap is None or float(cost_cap) <= 0 else float(cost_cap)
    resolved_wall = None if wall_cap is None or float(wall_cap) <= 0 else float(wall_cap)
    if resolved_wall is not None and not explicit_wall_override:
        resolved_wall = max(resolved_wall, resolve_thinking_wall_clock_floor(thinking_level, domain_profile))
    return resolved_cost, resolved_wall


__all__ = [
    "DOMAIN_BUDGET_FALLBACKS",
    "resolve_role_thinking_level",
    "resolve_role_wall_clock_budget",
    "resolve_thinking_wall_clock_floor",
]
