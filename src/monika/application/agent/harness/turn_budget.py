# ==============================================================================
# Package: monika.application.agent.harness
# File: turn_budget.py
# ==============================================================================

"""
Turn Budget Enforcer & Wall-Clock Budget Wrap-Up Controller.
Provides:
- WallClockBudgetManager: Monolithic and per-turn elapsed time monitoring with 80% wrap-up signals.
- TurnBudgetEnforcer: Hard financial ($ USD) ceilings, wall-clock time bounds, and concurrency caps.
- TurnPreflightGate: Context floor verification and token pressure guards.
"""

from __future__ import annotations

from decimal import Decimal
import logging
import time
from typing import Any, Dict, Optional, Tuple

from monika.core.analytics.pricing import cost_usd

logger = logging.getLogger("TradingAgent.Agent.Harness.TurnBudget")

DEFAULT_TURN_TIMEOUT_SECONDS: float = 360.0
DEFAULT_MAX_STEPS_PER_TURN: int = 20
DEFAULT_MAX_TURN_COST_USD: Optional[float] = 1.50
DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS: Optional[float] = 360.0
DEFAULT_MAX_PARALLEL_TOOL_CALLS: int = 8

_DOMAIN_BUDGET_FALLBACKS: Dict[str, tuple[Optional[float], Optional[float]]] = {
    "trading": (1.50, 180.0),
    "coding": (3.50, 600.0),
    "research": (2.00, 300.0),
    "cua": (2.00, 300.0),
    "chat": (1.00, 120.0),
    "general": (0.75, 180.0),
    "subagent": (1.00, 180.0),
}


def calculate_turn_cost_usd(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
) -> float:
    """Calculate estimated turn cost in USD via the canonical pricing engine."""
    return cost_usd(
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
    )


def resolve_domain_turn_budgets(
    settings: Optional[Dict[str, Any]],
    domain_profile: str = "trading",
    task_role: Optional[str] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Resolve (max_turn_cost_usd, max_wall_clock_seconds) from harness.domain_budgets and TaskRoleConfig."""
    cfg = settings or {}
    harness_cfg = cfg.get("harness", {}) if isinstance(cfg, dict) else getattr(cfg, "harness", {}) or {}
    if not isinstance(harness_cfg, dict):
        harness_cfg = dict(harness_cfg)
    domain_budgets = harness_cfg.get("domain_budgets", {}) or {}
    prof_cfg = domain_budgets.get(domain_profile, {}) if isinstance(domain_budgets, dict) else {}
    if prof_cfg and not isinstance(prof_cfg, dict):
        prof_cfg = dict(prof_cfg)

    fb_cost, fb_wall = _DOMAIN_BUDGET_FALLBACKS.get(domain_profile, (0.35, 45.0))
    cost_cap = prof_cfg.get("max_turn_cost_usd", fb_cost) if isinstance(prof_cfg, dict) else fb_cost
    wall_cap = prof_cfg.get("max_wall_clock_seconds", fb_wall) if isinstance(prof_cfg, dict) else fb_wall

    if task_role:
        llm_cfg = cfg.get("llm", {}) if isinstance(cfg, dict) else getattr(cfg, "llm", {}) or {}
        if not isinstance(llm_cfg, dict):
            llm_cfg = dict(llm_cfg)
        roles = llm_cfg.get("task_roles", {}) or {}
        role_cfg = roles.get(task_role, {}) if isinstance(roles, dict) else {}
        if role_cfg and not isinstance(role_cfg, dict):
            role_cfg = dict(role_cfg)
        if isinstance(role_cfg, dict):
            if role_cfg.get("max_turn_cost_usd") is not None:
                cost_cap = role_cfg["max_turn_cost_usd"]
            if role_cfg.get("max_wall_clock_seconds") is not None:
                wall_cap = role_cfg["max_wall_clock_seconds"]

    resolved_cost = None if cost_cap is None or float(cost_cap) <= 0 else float(cost_cap)
    resolved_wall = None if wall_cap is None or float(wall_cap) <= 0 else float(wall_cap)
    return resolved_cost, resolved_wall


def resolve_domain_quality_policy(
    settings: Optional[Dict[str, Any]],
    domain_profile: str = "trading",
) -> Dict[str, Any]:
    """Resolve grounding, deliverable, and data-age policies from `harness.domain_budgets`."""
    cfg = settings or {}
    harness_cfg = cfg.get("harness", {}) if isinstance(cfg, dict) else {}
    domain_budgets = harness_cfg.get("domain_budgets", {}) if isinstance(harness_cfg, dict) else {}
    prof_cfg = domain_budgets.get(domain_profile, {}) if isinstance(domain_budgets, dict) else {}
    if not isinstance(prof_cfg, dict):
        prof_cfg = {}
    return {
        "max_data_age_seconds": prof_cfg.get("max_data_age_seconds", 15.0 if domain_profile == "trading" else None),
        "require_quantitative_grounding": bool(
            prof_cfg.get("require_quantitative_grounding", domain_profile == "trading")
        ),
        "require_deliverable_files": bool(prof_cfg.get("require_deliverable_files", domain_profile == "coding")),
    }


RUN_BUDGET_WRAPUP_NOTICE = (
    "[SYSTEM NOTICE - WALL-CLOCK BUDGET WRAP-UP]: You have consumed 80% of your allotted "
    "execution time budget. Do NOT initiate any new tool calls, web searches, or exploratory steps. "
    "Immediately synthesize and produce your final comprehensive response now."
)

DEFAULT_TURN_BUDGET_SECONDS = 120.0
DEFAULT_WRAPUP_RATIO = 0.80
MIN_LOCAL_CONTEXT_FLOOR_TOKENS = 4096


class WallClockBudgetManager:
    """Tracks turn elapsed time and generates wrap-up notices to ensure timely response."""

    def __init__(
        self,
        budget_seconds: float = DEFAULT_TURN_BUDGET_SECONDS,
        wrapup_ratio: float = DEFAULT_WRAPUP_RATIO,
    ):
        self.budget_seconds = budget_seconds
        self.wrapup_ratio = wrapup_ratio
        self.start_time: float = time.time()
        self._wrapup_injected: bool = False

    def reset(self, budget_seconds: Optional[float] = None) -> None:
        """Reset timer for a new turn."""
        if budget_seconds:
            self.budget_seconds = budget_seconds
        self.start_time = time.time()
        self._wrapup_injected = False

    @property
    def elapsed_seconds(self) -> float:
        return time.time() - self.start_time

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.budget_seconds - self.elapsed_seconds)

    @property
    def is_expired(self) -> bool:
        return self.elapsed_seconds >= self.budget_seconds

    def should_inject_wrapup(self) -> bool:
        """True if budget >= wrapup_ratio (80%) and wrapup hasn't been injected yet."""
        if self._wrapup_injected:
            return False
        return self.elapsed_seconds >= (self.budget_seconds * self.wrapup_ratio)

    def mark_wrapup_injected(self) -> None:
        """Mark wrapup as delivered so it is not duplicated."""
        self._wrapup_injected = True
        logger.warning(
            f"[WallClockBudgetManager] Budget wrap-up triggered: {self.elapsed_seconds:.1f}s / "
            f"{self.budget_seconds:.1f}s elapsed ({self.elapsed_seconds / self.budget_seconds:.1%})."
        )

    def get_wrapup_notice(self) -> str:
        return RUN_BUDGET_WRAPUP_NOTICE


class TurnPreflightGate:
    """Validates model capabilities, token pressure, and context floors before API calls."""

    @staticmethod
    def validate_context_floor(
        context_window: int,
        estimated_required_tokens: int = MIN_LOCAL_CONTEXT_FLOOR_TOKENS,
    ) -> Tuple[bool, str]:
        """
        Validates whether the model's context window meets the minimal required floor.
        Prevents instant HTTP 400 Bad Request on small local model endpoints.
        """
        if context_window < estimated_required_tokens:
            msg = (
                f"Context floor violation: Model context window ({context_window}) is below "
                f"the minimum required threshold ({estimated_required_tokens}) for system prompts & tools."
            )
            logger.error(f"[TurnPreflightGate] {msg}")
            return False, msg
        return True, "Context floor OK"

    @staticmethod
    def calculate_token_pressure(
        estimated_prompt_tokens: int,
        context_window: int,
    ) -> float:
        """Returns token pressure ratio (0.0 - 1.0)."""
        if context_window <= 0:
            return 1.0
        return min(1.0, estimated_prompt_tokens / context_window)

    @staticmethod
    def compression_warrants_another_pass(
        tokens_before_compression: int,
        tokens_after_compression: int,
        min_reduction_ratio: float = 0.05,
    ) -> bool:
        """
        Detects insufficient compression progress to prevent infinite compression loops.
        Returns True only if compression achieved at least min_reduction_ratio (5%) reduction.
        """
        if tokens_before_compression <= 0:
            return False

        reduction = tokens_before_compression - tokens_after_compression
        ratio = reduction / tokens_before_compression

        if ratio < min_reduction_ratio:
            logger.warning(
                f"[TurnPreflightGate] Insufficient compression progress ({ratio:.1%} < {min_reduction_ratio:.1%}). "
                f"Tokens before={tokens_before_compression}, after={tokens_after_compression}. "
                f"Blocking recursive preflight compression pass."
            )
            return False

        logger.info(
            f"[TurnPreflightGate] Compression progress confirmed ({ratio:.1%} reduction, saved {reduction} tokens)."
        )
        return True


class TurnBudgetEnforcer:
    """Enforces multi-turn cost ceilings ($ USD), wall-clock ceilings, and parallel tool caps."""

    def __init__(
        self,
        max_turn_cost_usd: Optional[float | Decimal] = None,
        max_turn_wall_clock_seconds: Optional[float] = None,
        max_parallel_tool_calls: int = 8,
    ) -> None:
        self.max_turn_cost_usd = (
            Decimal(str(max_turn_cost_usd)) if max_turn_cost_usd is not None and float(max_turn_cost_usd) > 0 else None
        )
        self.max_turn_wall_clock_seconds = (
            float(max_turn_wall_clock_seconds)
            if max_turn_wall_clock_seconds is not None and max_turn_wall_clock_seconds > 0
            else None
        )
        self.max_parallel_tool_calls = max(1, int(max_parallel_tool_calls))

    def check_cost_ceiling(self, current_cost_usd: float | Decimal, is_free_tier: bool = False) -> Tuple[bool, str]:
        """Return (True, '') if under budget; (False, reason) if exceeded."""
        if is_free_tier or self.max_turn_cost_usd is None:
            return True, ""
        cur_dec = Decimal(str(current_cost_usd))
        if cur_dec >= self.max_turn_cost_usd:
            return False, f"Turn cost ${cur_dec:.4f} reached or exceeded limit ${self.max_turn_cost_usd:.4f}."
        return True, ""

    def check_time_ceiling(self, elapsed_seconds: float) -> Tuple[bool, str]:
        """Return (True, '') if under wall-clock budget; (False, reason) if exceeded."""
        if self.max_turn_wall_clock_seconds is None:
            return True, ""
        if elapsed_seconds >= self.max_turn_wall_clock_seconds:
            return (
                False,
                f"Turn duration {elapsed_seconds:.1f}s exceeded limit {self.max_turn_wall_clock_seconds:.1f}s.",
            )
        return True, ""
