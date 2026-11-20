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

logger = logging.getLogger("TradingAgent.Agent.Harness.TurnBudget")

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
