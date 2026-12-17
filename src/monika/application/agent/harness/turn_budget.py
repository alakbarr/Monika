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
from typing import Any, Callable, Dict, Optional, Tuple

from monika.core.analytics.pricing import cost_usd
from monika.core.config.role_wall_clock import (
    DOMAIN_BUDGET_FALLBACKS,
    resolve_role_wall_clock_budget,
)

_DOMAIN_BUDGET_FALLBACKS = DOMAIN_BUDGET_FALLBACKS

logger = logging.getLogger("TradingAgent.Agent.Harness.TurnBudget")

DEFAULT_TURN_TIMEOUT_SECONDS: float = 360.0
DEFAULT_MAX_STEPS_PER_TURN: int = 20
DEFAULT_MAX_TURN_COST_USD: Optional[float] = 1.50
DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS: Optional[float] = 360.0
DEFAULT_MAX_PARALLEL_TOOL_CALLS: int = 8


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
    return resolve_role_wall_clock_budget(settings, domain_profile=domain_profile, task_role=task_role)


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
        clock: Optional[Callable[[], float]] = None,
    ):
        self.budget_seconds = budget_seconds
        self.wrapup_ratio = wrapup_ratio
        self._clock = clock
        self.start_time: float = self._now()
        self._wrapup_injected: bool = False

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.time()

    def reset(self, budget_seconds: Optional[float] = None) -> None:
        """Reset timer for a new turn."""
        if budget_seconds:
            self.budget_seconds = budget_seconds
        self.start_time = self._now()
        self._wrapup_injected = False

    @property
    def elapsed_seconds(self) -> float:
        return self._now() - self.start_time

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

    def get_wrapup_notice(self, mandatory_tool: Optional[str] = None) -> str:
        if mandatory_tool:
            return (
                "[SYSTEM NOTICE - WALL-CLOCK BUDGET WRAP-UP]: You have consumed 80% of your allotted "
                "execution time budget. Stop ALL further read/exploratory tools immediately and call "
                f"`{mandatory_tool}` right now with your verified findings."
            )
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


_SANDBOX_TOOL_BLOCK_MARKER = "unexpected tool invocation blocked in stateless trading sandbox"
_SANDBOX_TOOL_BLOCK_GUIDANCE = (
    "[SYSTEM RECOVERY NOTICE]: Your previous reply attempted a native IDE/CLI tool call that is "
    "strictly blocked in this stateless trading sandbox. Do NOT call any native file, shell, or "
    "browser tools. Respond using ONLY plain text or fenced ```tool_call blocks for the declared "
    "trading functions."
)
_EXTREME_THINKING_LEVELS = frozenset({"xhigh", "high", "max", "extended"})


def apply_sandbox_tool_block_retry_guidance(
    msgs_for_step: list[dict[str, Any]],
    exc: BaseException,
    in_step_retries: int,
) -> Optional[bool]:
    """Handle stateless ACP native tool-call 502 blocks with a single corrective retry.

    Returns ``None`` if ``exc`` is unrelated, ``True`` to permit 1 guided retry, or ``False`` to stop retrying.
    """
    if _SANDBOX_TOOL_BLOCK_MARKER not in str(exc).lower():
        return None
    if in_step_retries >= 1:
        return False
    if not any(m.get("content") == _SANDBOX_TOOL_BLOCK_GUIDANCE for m in msgs_for_step):
        msgs_for_step.append({"role": "user", "content": _SANDBOX_TOOL_BLOCK_GUIDANCE})
    return True


def resolve_wrapup_turn_overrides(
    harness: Any,
    ctx: Any,
    wall_clock_mgr: Optional[WallClockBudgetManager],
    stage_name: str,
    step_timeout: float,
    touched_snapshots: dict[int, tuple[Any, dict[str, Any]]],
) -> tuple[Optional[list[dict[str, Any]]], float]:
    """Tighten tools, step timeout, and extreme thinking effort on wrap-up or final mandatory turn."""
    if stage_name in ("offline", "test"):
        return None, step_timeout
    wall_clock_wrapup = bool(wall_clock_mgr is not None and wall_clock_mgr._wrapup_injected)
    eff_max = getattr(ctx, "effective_max_turns", 0)
    cur_turns = getattr(ctx, "turns", 0)
    final_turn_wrapup = bool(
        isinstance(eff_max, int) and eff_max >= 2 and isinstance(cur_turns, int) and cur_turns >= eff_max
    )
    if not wall_clock_wrapup and not final_turn_wrapup:
        return None, step_timeout

    mandatory_tool = harness.get_mandatory_tool_for_stage(stage_name)
    is_unpersisted = bool(
        mandatory_tool
        and mandatory_tool in ctx.active_tool_name_set
        and (mandatory_tool not in ctx.called_tools or mandatory_tool in ctx.unpersisted_validation_failures)
    )
    if not is_unpersisted:
        return None, step_timeout

    wrapup_tools = [t for t in ctx.active_tools if harness._schema_tool_name(t) == mandatory_tool]
    if wall_clock_wrapup and wall_clock_mgr is not None:
        remaining = max(0.0, wall_clock_mgr.remaining_seconds)
        capped_timeout = min(step_timeout, min(180.0, max(60.0, remaining + 30.0)))
    else:
        capped_timeout = step_timeout
    if final_turn_wrapup and wrapup_tools and getattr(harness, "_next_turn_tool_choice", None) is None:
        harness._next_turn_tool_choice = {"type": "function", "function": {"name": str(mandatory_tool)}}

    client = harness.llm_client
    current_lvl = getattr(client, "thinking_level", None) if client is not None else None
    if client is not None and isinstance(current_lvl, str) and current_lvl.strip().lower() in _EXTREME_THINKING_LEVELS:
        if id(client) not in touched_snapshots:
            touched_snapshots[id(client)] = (
                client,
                {
                    "has_budget": hasattr(client, "thinking_budget"),
                    "thinking_budget": getattr(client, "thinking_budget", None),
                    "has_level": hasattr(client, "thinking_level"),
                    "thinking_level": getattr(client, "thinking_level", None),
                    "has_resolved": hasattr(client, "resolved_thinking_level"),
                    "resolved_thinking_level": getattr(client, "resolved_thinking_level", None),
                },
            )
        client.thinking_level = "medium"
        if hasattr(client, "resolved_thinking_level"):
            client.resolved_thinking_level = "medium"

    return (wrapup_tools or None), capped_timeout


def is_transient_llm_error(exc: Optional[Exception]) -> bool:
    """Determine if an LLM or network error is transient and eligible for in-step retry."""
    if exc is None:
        return False
    if getattr(exc, "all_keys_exhausted", False):
        return False
    status_code = getattr(exc, "status_code", None)
    if status_code in (400, 401, 402, 403, 404, 422):
        return False
    msg = str(exc).lower()
    permanent_signals = (
        "unknown model",
        "model not found",
        "model_not_found",
        "invalid model",
        "unsupported model",
        "does not exist",
        "not entitled",
        "permission denied",
        "validation_required",
        "verification required",
        "account verification",
        "auth_halted",
        "401 unauthorized",
        "403 unauthorized",
    )
    if any(sig in msg for sig in permanent_signals):
        return False
    if status_code in (429, 500, 502, 503, 504, 529):
        return True
    transient_signals = (
        "rate limit",
        "429",
        "too many requests",
        "overloaded",
        "500",
        "502",
        "503",
        "504",
        "529",
        "bad gateway",
        "gateway timeout",
        "service unavailable",
        "connection reset",
        "connection error",
        "timeout",
        "timed out",
        "temporary failure",
    )
    return any(sig in msg for sig in transient_signals)


def is_billing_llm_error(exc: Optional[Exception]) -> bool:
    """Determine if an error is a non-retryable billing/quota failure."""
    if exc is None:
        return False
    if getattr(exc, "all_keys_exhausted", False) or getattr(exc, "status_code", None) == 429:
        return False
    if getattr(exc, "status_code", None) == 402:
        return True
    msg = str(exc).lower()
    return any(
        k in msg
        for k in (
            "402",
            "billing",
            "insufficient credits",
            "credit balance",
            "insufficient_quota",
            "quota exceeded",
        )
    )


_SLOW_TTFT_PROVIDERS: frozenset[str] = frozenset({"antigravity", "agy", "codex", "claude_agent", "ollama"})


def resolve_turn_stall_timeout(
    settings: Optional[dict[str, Any]],
    *,
    base_thinking_level: str,
    is_free_tier: bool,
    provider_name: str = "",
    effective_timeout: Optional[float] = None,
) -> float:
    """Compute liveness stall timeout factoring in extreme thinking, free-tier, and provider TTFT."""
    configured_stall = float((settings or {}).get("turn_stall_timeout_seconds", 60.0))
    stall = configured_stall
    tl = (base_thinking_level or "none").strip().lower()
    if tl in ("high", "xhigh", "max", "extended"):
        stall = max(stall, 300.0)
    elif tl == "medium":
        stall = max(stall, 150.0)
    if is_free_tier:
        stall = max(stall, 120.0)

    clean_prov = provider_name.strip().lower().split("@", 1)[0] if provider_name else ""
    if clean_prov == "agy":
        clean_prov = "antigravity"
    if clean_prov and (tl in ("high", "xhigh", "max", "extended") or clean_prov in _SLOW_TTFT_PROVIDERS):
        explicit_first: Optional[float] = None
        if isinstance(settings, dict):
            raw_p = (settings.get("llm", {}).get("providers", {}) or {}).get(clean_prov)
            if isinstance(raw_p, dict) and isinstance(raw_p.get("streaming"), dict):
                raw_val = raw_p["streaming"].get("first_chunk_timeout_seconds")
                if isinstance(raw_val, (int, float)) and raw_val > 0:
                    explicit_first = float(raw_val)
        if explicit_first is None:
            try:
                from monika.core.models.store import ModelCatalogStore

                pspec = ModelCatalogStore.get_instance().get_snapshot().provider_index.get(clean_prov)
                if pspec is not None and pspec.streaming.first_chunk_timeout_seconds:
                    explicit_first = float(pspec.streaming.first_chunk_timeout_seconds)
            except Exception:
                logger.debug("Catalog streaming config lookup skipped during stall timeout resolution")
        if explicit_first is not None and explicit_first > stall:
            stall = explicit_first

    if effective_timeout is not None and effective_timeout > 0:
        stall = min(stall, float(effective_timeout))
    return stall


def apply_mandatory_grace_turn(
    harness: Any,
    ctx: Any,
    stage_name: str,
    deadline: float,
    grace_submission_used: bool,
    prepare_fn: Callable[..., Any],
) -> bool:
    """Grant one final wrap-up turn when a run hits turn budget after prior tool calls."""
    if (
        grace_submission_used
        or stage_name in ("offline", "test")
        or ctx.effective_max_turns < 2
        or ctx.tool_calls_made <= 0
        or ctx.turns < ctx.effective_max_turns
        or ctx.total_steps >= ctx.max_total_steps
    ):
        return False
    plan = prepare_fn(harness, ctx, stage_name, deadline, time.monotonic(), reason="turn_budget")
    if plan is None:
        return False
    ctx.effective_max_turns += 1
    return True
