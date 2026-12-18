# ==============================================================================
# File: core/config/_schemas_orchestration.py
# ==============================================================================

"""Pydantic configuration schema for the Autonomous Executive Orchestrator."""

from __future__ import annotations

from pydantic import Field

from monika.core.config._schemas_trading import SubscriptableConfig


class AutonomousOrchestratorConfig(SubscriptableConfig):
    """Runtime settings governing Monika's always-on autonomous executive control plane."""

    enabled: bool = Field(
        default=True,
        description="Enable Monika's always-on autonomous executive orchestrator daemon",
    )
    tick_interval_seconds: int = Field(
        default=30,
        ge=5,
        le=600,
        description="Seconds between executive daemon lease-guarded supervision ticks",
    )
    lease_ttl_seconds: int = Field(
        default=90,
        ge=15,
        le=600,
        description="Single-leader lease TTL in seconds to prevent split-brain execution",
    )
    feedback_evaluator_enabled: bool = Field(
        default=True,
        description="Enable closed-loop evaluation and coaching feedback on agent reports and obstacles",
    )
    feedback_audit_sample_every: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Every Nth routine healthy report sampled for deeper Stage-B LLM executive audit",
    )
    max_revision_loops: int = Field(
        default=2,
        ge=0,
        le=5,
        description="Maximum automated revision cycles per directive before escalating to owner",
    )
    max_delegation_hops: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Maximum hierarchical delegation hop depth to prevent infinite loops",
    )
    self_healing_tier1_enabled: bool = Field(
        default=True,
        description="Allow bounded reversible Tier-1 non-capital self-healing actions automatically",
    )
    paper_strategy_auto_activate_enabled: bool = Field(
        default=True,
        description="Allow 6-lock certified custom strategy auto-activation exclusively in paper trading mode",
    )
    cycle_limits_enforce: bool = Field(
        default=False,
        description="Enforce optional hourly autonomous action ceilings (false = unlimited)",
    )
    max_autonomous_actions_per_hour: int = Field(
        default=0,
        ge=0,
        description="Optional hourly cap on autonomous actions when cycle_limits_enforce is true (0 = unlimited)",
    )
    digest_schedule_utc_hours: list[int] = Field(
        default_factory=lambda: [7, 19],
        description="UTC hours at which scheduled executive P2/P3 digest briefings are dispatched",
    )
    quiet_hours_utc: str = Field(
        default="22:00-06:00",
        description="UTC quiet-hours window (P1-P3 queued until digest; P0 always pierces immediately)",
    )
    role_activity_flush_seconds: int = Field(
        default=15,
        ge=5,
        le=120,
        description="Coalescing flush interval in seconds for non-error Layer-A role activity telemetry",
    )


__all__ = ["AutonomousOrchestratorConfig"]
