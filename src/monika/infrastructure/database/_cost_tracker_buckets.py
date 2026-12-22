# ==============================================================================
# File: infrastructure/database/_cost_tracker_buckets.py
# ==============================================================================

"""Isolated 4-bucket cost classification, SQL filters, and limit resolution for CostTracker."""

from __future__ import annotations

from typing import Any, Literal

COST_BUCKETS: tuple[Literal["trading", "quant_audit", "general", "autonomous"], ...] = (
    "trading",
    "quant_audit",
    "general",
    "autonomous",
)
DEFAULT_QUANT_AUDIT_DAILY_BUDGET_USD: float = 0.60

AUTONOMOUS_SUBSYSTEMS: frozenset[str] = frozenset(
    {
        "autonomous_orchestrator",
        "self_healing",
        "proactive_orchestration",
        "executive_feedback",
    }
)

QUANT_AUDIT_SUBSYSTEMS: frozenset[str] = frozenset(
    {
        "quant_audit",
        "quant_cognitive_audit",
        "cognitive_strategy_audit",
        "track1_quant_audit",
        "track2_zoma_visual",
    }
)

QUANT_AUDIT_ROLES: frozenset[str] = frozenset(
    {
        "track1_quant_audit",
        "track2_zoma_visual",
        "quant_audit",
        "quant_cognitive_audit",
        "cognitive_strategy_audit",
        "pattern_context_verifier",
    }
)


def get_quant_audit_budget_roles() -> tuple[str, ...]:
    """Return canonical task roles assigned to the isolated 'quant_audit' cost bucket."""
    return tuple(sorted(QUANT_AUDIT_ROLES))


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
    return tuple(sorted((canonical_general | alias_general | {"general", "chat"}) - QUANT_AUDIT_ROLES))


def resolve_bucket_for_usage(
    task_role: str | None = None,
    subsystem: str | None = None,
) -> Literal["trading", "quant_audit", "general", "autonomous"]:
    """Partition every LLM call deterministically into exactly one of 4 disjoint cost buckets."""
    sub_clean = (subsystem or "").strip().lower()
    if sub_clean in AUTONOMOUS_SUBSYSTEMS:
        return "autonomous"

    quant_roles = QUANT_AUDIT_ROLES
    role_clean = (task_role or "").strip().lower()
    from monika.core.config.role_profiles import resolve_canonical_task_role

    canonical = resolve_canonical_task_role(role_clean or "default", warn=False)
    if sub_clean in QUANT_AUDIT_SUBSYSTEMS or role_clean in quant_roles or canonical in quant_roles:
        return "quant_audit"

    general_roles = get_general_budget_roles()
    if canonical in general_roles or role_clean in general_roles or sub_clean in general_roles:
        return "general"
    return "trading"


def build_bucket_sql_filter(token_usage_cls: Any, bucket: str) -> Any:
    """Return strictly disjoint SQLAlchemy filter for 'trading', 'quant_audit', 'general', or 'autonomous'."""
    general_roles = get_general_budget_roles()
    quant_roles = get_quant_audit_budget_roles()
    quant_subs = tuple(sorted(QUANT_AUDIT_SUBSYSTEMS))
    auto_list = tuple(sorted(AUTONOMOUS_SUBSYSTEMS))

    is_auto = token_usage_cls.subsystem.isnot(None) & token_usage_cls.subsystem.in_(auto_list)
    not_auto = token_usage_cls.subsystem.is_(None) | ~token_usage_cls.subsystem.in_(auto_list)

    is_quant = (token_usage_cls.task_role.isnot(None) & token_usage_cls.task_role.in_(quant_roles)) | (
        token_usage_cls.subsystem.isnot(None) & token_usage_cls.subsystem.in_(quant_subs)
    )
    not_quant = (token_usage_cls.task_role.is_(None) | ~token_usage_cls.task_role.in_(quant_roles)) & (
        token_usage_cls.subsystem.is_(None) | ~token_usage_cls.subsystem.in_(quant_subs)
    )

    is_gen = (token_usage_cls.task_role.isnot(None) & token_usage_cls.task_role.in_(general_roles)) | (
        token_usage_cls.subsystem.isnot(None) & token_usage_cls.subsystem.in_(general_roles)
    )
    not_gen = (token_usage_cls.task_role.is_(None) | ~token_usage_cls.task_role.in_(general_roles)) & (
        token_usage_cls.subsystem.is_(None) | ~token_usage_cls.subsystem.in_(general_roles)
    )

    if bucket == "autonomous":
        return is_auto
    if bucket == "quant_audit":
        return is_quant & not_auto
    if bucket == "general":
        return is_gen & not_auto & not_quant
    if bucket == "trading":
        return not_auto & not_quant & not_gen
    return None


def resolve_bucket_limits(cost_cfg: dict[str, Any], bucket: str) -> tuple[bool, float, float, float]:
    """Resolve (enforce, daily, weekly, monthly) honoring master switch and isolated quant_audit budget."""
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

    raw_qa_daily = cost_cfg.get("quant_audit_daily_budget_usd")
    qa_daily_default = float(raw_qa_daily) if raw_qa_daily is not None else DEFAULT_QUANT_AUDIT_DAILY_BUDGET_USD

    def _pick(key: str, default_val: float) -> float:
        if key in bucket_cfg and bucket_cfg[key] is not None:
            return float(bucket_cfg[key])
        if bucket == "autonomous":
            return 0.0
        if bucket == "quant_audit":
            if key == "daily_budget_usd":
                return qa_daily_default
            if key == "weekly_budget_usd":
                return round(qa_daily_default * 7.0, 2)
            return round(qa_daily_default * 30.0, 2)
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
    "COST_BUCKETS",
    "DEFAULT_QUANT_AUDIT_DAILY_BUDGET_USD",
    "QUANT_AUDIT_ROLES",
    "QUANT_AUDIT_SUBSYSTEMS",
    "build_bucket_sql_filter",
    "get_general_budget_roles",
    "get_quant_audit_budget_roles",
    "resolve_bucket_for_usage",
    "resolve_bucket_limits",
]
