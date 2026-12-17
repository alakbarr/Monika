"""
Token Budgeter — Institutional Token Quota and Adaptive Degradation Manager.

Allocates and tracks token consumption across core trading agent subsystems:
- Stage 1 (Macro): 20%
- Stage 2 (Technical/SMC): 45%
- Debate (Dialectic Committee): 15%
- Schedulers & Guardians: 10%
- Emergency Reserve: 10%

Provides real-time quota checks and dynamic degradation tier routing:
- 'normal'     (< 70% quota used): Full thinking, standard context window
- 'compressed' (70% - 90% used): Telegraphic directive, trajectory compaction
- 'degraded'   (>= 90% used): Fast/cheaper tier fallback, skip non-essential runs
"""

import logging
import threading
from datetime import datetime, timezone, UTC
from typing import Any, Dict, Optional

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.TokenBudgeter")

SUBSYSTEM_SHARES = {
    "stage1": 0.20,
    "stage2": 0.45,
    "debate": 0.15,
    "schedulers": 0.10,
    "reserve": 0.10,
}

DEFAULT_DAILY_BUDGET = 2_000_000  # Default 2M tokens/day


class TokenBudgetManager(metaclass=ContainerSingletonMeta):
    """Thread-safe token budget orchestrator with subsystem partitioning and degradation gates."""

    _singleton_key = "singleton:token_budgeter"
    _lock = threading.Lock()

    def __init__(self, settings: dict | None = None):
        self.settings = settings or {}
        llm_cfg = self.settings.get("llm", {})
        self.daily_budget = int(llm_cfg.get("daily_token_budget", DEFAULT_DAILY_BUDGET))
        self._current_day = datetime.now(UTC).date()
        self._mu = threading.Lock()

        # Usage counters
        self._usage_by_subsystem: dict[str, dict[str, int]] = {
            sub: {"prompt": 0, "completion": 0, "cached": 0, "total": 0} for sub in SUBSYSTEM_SHARES
        }
        self._usage_by_model: dict[str, int] = {}
        self._total_spent = 0
        self._free_tokens_spent = 0
        self._warned_buckets: dict[str, int] = {}

    @classmethod
    def get_instance(cls, settings: dict | None = None) -> TokenBudgetManager:
        inst = resolve_container_singleton(
            "singleton:token_budgeter",
            lambda: cls(settings),
            lock=cls._lock,
        )
        if settings:
            with cls._lock:
                inst.settings = settings
                llm_cfg = settings.get("llm", {})
                if "daily_token_budget" in llm_cfg:
                    inst.daily_budget = int(llm_cfg["daily_token_budget"])
        return inst

    @classmethod
    def reset(cls) -> None:
        """Reset the singleton instance for hermetic test isolation."""
        clear_container_singleton("singleton:token_budgeter", lock=cls._lock)

    def _maybe_reset_daily(self) -> None:
        today = datetime.now(UTC).date()
        if today > self._current_day:
            logger.info(f"[TokenBudgeter] New UTC day ({today}). Resetting daily token counters.")
            self._current_day = today
            self._usage_by_subsystem = {
                sub: {"prompt": 0, "completion": 0, "cached": 0, "total": 0} for sub in SUBSYSTEM_SHARES
            }
            self._usage_by_model.clear()
            self._total_spent = 0
            self._free_tokens_spent = 0
            self._warned_buckets.clear()

    def _normalize_subsystem(self, subsystem: str) -> str:
        s = (subsystem or "").lower().strip()
        if "stage1" in s or "fundamental" in s or "macro" in s:
            return "stage1"
        if "stage2" in s or "technical" in s or "asset" in s:
            return "stage2"
        if "debate" in s or "judge" in s or "bull" in s or "bear" in s:
            return "debate"
        if "sched" in s or "guardian" in s or "watcher" in s or "trigger" in s:
            return "schedulers"
        if "reserve" in s:
            return "reserve"
        return "general"

    def get_quota(self, subsystem: str) -> int:
        """Returns the daily token quota for the given subsystem."""
        norm = self._normalize_subsystem(subsystem)
        share = SUBSYSTEM_SHARES.get(norm, 0.20 if norm == "general" else 0.10)
        return int(self.daily_budget * share)

    def record_usage(
        self,
        subsystem: str,
        prompt_tokens: int,
        completion_tokens: int,
        model: str = "",
        cached_tokens: int = 0,
        *,
        is_paid: bool = True,
    ) -> None:
        """Records token spend for a given subsystem and model (paid usage debits degradation budget)."""
        with self._mu:
            self._maybe_reset_daily()
            norm = self._normalize_subsystem(subsystem)
            total = prompt_tokens + completion_tokens

            try:
                from monika.core.telemetry.metrics_exporter import metrics

                metrics.inc_counter(
                    "llm_tokens_consumed_total",
                    float(total),
                    labels={"subsystem": norm, "model": model or "unknown"},
                )
            except Exception as exc:
                logger.debug("Token budget telemetry metric update skipped: %s", exc)

            if not is_paid:
                self._free_tokens_spent += total
                return

            sub_dict = self._usage_by_subsystem.setdefault(
                norm, {"prompt": 0, "completion": 0, "cached": 0, "total": 0}
            )
            sub_dict["prompt"] += prompt_tokens
            sub_dict["completion"] += completion_tokens
            sub_dict["cached"] += cached_tokens
            sub_dict["total"] += total

            self._total_spent += total

            if model:
                self._usage_by_model[model] = self._usage_by_model.get(model, 0) + total

            quota = self.get_quota(norm)
            pct = (sub_dict["total"] / max(1, quota)) * 100.0
            if pct >= 90.0:
                bucket = 90 if pct < 100.0 else 100 + int((pct - 100.0) // 25.0) * 25
                if bucket > self._warned_buckets.get(norm, 0):
                    self._warned_buckets[norm] = bucket
                    logger.warning(
                        f"[TokenBudgeter] Subsystem '{norm}' consumed {sub_dict['total']}/{quota} tokens ({pct:.1f}% of quota). DEGRADED state."
                    )

            # When a trading subsystem exceeds its quota, debit only the incremental excess against reserve
            if norm not in ("reserve", "general") and sub_dict["total"] > quota:
                excess = min(total, sub_dict["total"] - quota)
                if excess > 0:
                    reserve_dict = self._usage_by_subsystem.setdefault(
                        "reserve", {"prompt": 0, "completion": 0, "cached": 0, "total": 0}
                    )
                    reserve_dict["total"] += excess

    def can_spend(self, subsystem: str, estimated_tokens: int = 1000) -> bool:
        """Determines if the subsystem has enough quota remaining to perform the call."""
        with self._mu:
            self._maybe_reset_daily()
            norm = self._normalize_subsystem(subsystem)
            quota = self.get_quota(norm)
            spent = self._usage_by_subsystem.get(norm, {}).get("total", 0)

            # Can spend if within subsystem quota
            if spent + estimated_tokens <= quota:
                return True

            if norm in ("reserve", "general"):
                return False

            # Only check newly needed reserve headroom beyond any overflow already debited
            new_reserve_needed = (spent + estimated_tokens) - max(spent, quota)
            reserve_spent = self._usage_by_subsystem.get("reserve", {}).get("total", 0)
            reserve_quota = self.get_quota("reserve")
            return reserve_spent + new_reserve_needed <= reserve_quota

    def get_degradation_tier(self, subsystem: str) -> str:
        """
        Returns dynamic operational tier:
        - 'normal': Usage < 70% of quota
        - 'compressed': 70% <= Usage < 90% of quota
        - 'degraded': Usage >= 90% of quota
        """
        with self._mu:
            self._maybe_reset_daily()
            norm = self._normalize_subsystem(subsystem)
            quota = self.get_quota(norm)
            spent = self._usage_by_subsystem.get(norm, {}).get("total", 0)

            ratio = spent / max(1, quota)
            if ratio < 0.70:
                return "normal"
            elif ratio < 0.90:
                return "compressed"
            return "degraded"

    def get_budget_summary(self) -> dict[str, Any]:
        """Provides a detailed JSON-serializable budget report."""
        with self._mu:
            self._maybe_reset_daily()
            subsystem_status = {}
            for sub in (*SUBSYSTEM_SHARES.keys(), "general"):
                quota = self.get_quota(sub)
                usage = self._usage_by_subsystem.get(sub, {"total": 0, "prompt": 0, "completion": 0, "cached": 0})
                subsystem_status[sub] = {
                    "quota": quota,
                    "spent": usage["total"],
                    "prompt": usage["prompt"],
                    "completion": usage["completion"],
                    "cached": usage["cached"],
                    "pct_used": round((usage["total"] / max(1, quota)) * 100.0, 1),
                    "tier": "normal"
                    if usage["total"] < 0.7 * quota
                    else ("compressed" if usage["total"] < 0.9 * quota else "degraded"),
                }

            return {
                "date": self._current_day.isoformat(),
                "daily_budget": self.daily_budget,
                "total_spent": self._total_spent,
                "free_tokens_spent": self._free_tokens_spent,
                "total_pct_used": round((self._total_spent / max(1, self.daily_budget)) * 100.0, 1),
                "subsystems": subsystem_status,
                "models": dict(self._usage_by_model),
            }


def get_token_budgeter(settings: dict | None = None) -> TokenBudgetManager:
    """Convenience accessor for the singleton TokenBudgetManager."""
    return TokenBudgetManager.get_instance(settings)
