# ==============================================================================
# File: infrastructure/database/_cost_tracker_buckets.py
# ==============================================================================

"""Isolated 3-bucket cost classification, SQL filters, and limit resolution for CostTracker."""

from __future__ import annotations

from typing import Any, Literal

AUTONOMOUS_SUBSYSTEMS: frozenset[str] = frozenset(
    {
        "autonomous_orchestrator",
        "self_healing",
        "proactive_orchestration",
        "executive_feedback",
    }
)


def get_general_budget_roles() -> tuple[str, ...]:
    """Derive non-trading ('general' budget) task roles dynamically from ROLE_CAPABILITY_PROFILES + legacy aliases."""
    from monika.core.config.role_profiles import LEGACY_ROLE_ALIASES, ROLE_CAPABILITY_PROFILES

    general_domains = {"coding", "cua", "research", "chat"}
    canonical_general = {
        role_name
        for role_name, profile in ROLE_CAPABILITY_PROFILES.items()
        if profile.domain_profile in general_domains
    }
    alias_general = {alias for alias, target in LEGACY_ROLE_ALIASES.items() if target in canonical_general}
    return tuple(sorted(canonical_general | alias_general | {"general", "chat"}))


def resolve_bucket_for_usage(
    task_role: str | None = None,
    subsystem: str | None = None,
) -> Literal["trading", "general", "autonomous"]:
    """Partition every LLM call deterministically into exactly one of 3 cost buckets."""
    sub_clean = (subsystem or "").strip().lower()
    if sub_clean in AUTONOMOUS_SUBSYSTEMS:
        return "autonomous"

    general_roles = get_general_budget_roles()
    role_clean = (task_role or "").strip().lower()
    from monika.core.config.role_profiles import resolve_canonical_task_role

    canonical = resolve_canonical_task_role(role_clean or "default", warn=False)
    if canonical in general_roles or role_clean in general_roles or sub_clean in general_roles:
        return "general"
    return "trading"


def build_bucket_sql_filter(token_usage_cls: Any, bucket: str) -> Any:
    """Return disjoint SQLAlchemy filter expression for 'trading', 'general', or 'autonomous'."""
    general_roles = get_general_budget_roles()
    auto_list = tuple(sorted(AUTONOMOUS_SUBSYSTEMS))
    is_auto = token_usage_cls.subsystem.isnot(None) & token_usage_cls.subsystem.in_(auto_list)
    not_auto = token_usage_cls.subsystem.is_(None) | ~token_usage_cls.subsystem.in_(auto_list)
    if bucket == "autonomous":
        return is_auto
    if bucket == "general":
        is_gen = token_usage_cls.task_role.in_(general_roles) | token_usage_cls.subsystem.in_(general_roles)
        return is_gen & not_auto
    if bucket == "trading":
        not_gen = (token_usage_cls.task_role.is_(None) | ~token_usage_cls.task_role.in_(general_roles)) & (
            token_usage_cls.subsystem.is_(None) | ~token_usage_cls.subsystem.in_(general_roles)
        )
        return not_auto & not_gen
    return None


def resolve_bucket_limits(cost_cfg: dict[str, Any], bucket: str) -> tuple[bool, float, float, float]:
    """Resolve (enforce, daily, weekly, monthly) respecting master switch and unlimited autonomous defaults."""
    from monika.core.config.settings import (
        DEFAULT_DAILY_BUDGET_USD,
        DEFAULT_MONTHLY_BUDGET_USD,
        DEFAULT_WEEKLY_BUDGET_USD,
    )

    master_enforce = bool(cost_cfg.get("enforce", True))
    raw_bucket = cost_cfg.get(bucket)
    bucket_cfg: dict[str, Any] = raw_bucket if isinstance(raw_bucket, dict) else {}

    if not master_enforce:
        enforce = False
    elif bucket == "autonomous":
        enforce = bool(bucket_cfg.get("enforce", False))
    else:
        enforce = bool(bucket_cfg.get("enforce", True))

    def _pick(key: str, default_val: float) -> float:
        if key in bucket_cfg and bucket_cfg[key] is not None:
            return float(bucket_cfg[key])
        if bucket == "autonomous":
            return 0.0
        if bucket == "trading" and key in cost_cfg and cost_cfg[key] is not None:
            return float(cost_cfg[key])
        if bucket == "general":
            return {"daily_budget_usd": 10.0, "weekly_budget_usd": 50.0, "monthly_budget_usd": 150.0}.get(
                key, default_val
            )
        return default_val

    return (
        enforce,
        _pick("daily_budget_usd", DEFAULT_DAILY_BUDGET_USD),
        _pick("weekly_budget_usd", DEFAULT_WEEKLY_BUDGET_USD),
        _pick("monthly_budget_usd", DEFAULT_MONTHLY_BUDGET_USD),
    )


__all__ = [
    "AUTONOMOUS_SUBSYSTEMS",
    "build_bucket_sql_filter",
    "get_general_budget_roles",
    "resolve_bucket_for_usage",
    "resolve_bucket_limits",
]
