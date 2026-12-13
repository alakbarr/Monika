"""
Cycle Budget Guard — Menjaga dan membatasi konsumsi token LLM per siklus trading.

Fitur:
- Tracking akumulasi input_tokens, output_tokens, thinking_tokens, cached_tokens, dan cost_usd.
- Memberikan peringatan dan pencegahan (hard abort) jika konsumsi melebihi batas budget per siklus.
- Mencegah recursive thinking loop atau runaway tool loops yang membuang kuota token.
"""

import logging
import threading
from typing import Any, Dict, Optional, Tuple

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.CycleBudgetGuard")


class CycleBudgetGuard(metaclass=ContainerSingletonMeta):
    """
    Guard untuk mengawasi akumulasi penggunaan token dalam satu siklus analisis.
    """

    _singleton_key = "singleton:cycle_budget_guard"
    _instance_lock: threading.RLock = threading.RLock()

    def __init__(
        self,
        max_input_tokens: int = 1_000_000,
        max_output_tokens: int = 150_000,
        max_cost_usd: float = 5.0,
        enabled: bool = True,
        max_total_tokens: Optional[int] = None,
    ):
        self.max_input_tokens = max_input_tokens
        self.max_output_tokens = max_output_tokens
        self.max_cost_usd = max_cost_usd
        self.enabled = enabled
        self.max_total_tokens = max_total_tokens

        self._input_used = 0
        self._output_used = 0
        self._thinking_used = 0
        self._cached_used = 0
        self._cost_usd_used = 0.0
        self._lock = threading.RLock()

    @classmethod
    def from_settings(cls, settings: Optional[dict] = None) -> "CycleBudgetGuard":
        raw_llm = (settings or {}).get("llm", {})
        cfg = raw_llm.get("cycle_budget", {}) if isinstance(raw_llm, dict) else {}
        if not isinstance(cfg, dict):
            cfg = {}
        raw_enforce = cfg.get("enforce")
        enabled = bool(raw_enforce if raw_enforce is not None else cfg.get("enabled", True))
        raw_cost = cfg.get("max_cycle_cost_usd")
        if raw_cost is None:
            raw_cost = cfg.get("max_cost_usd", 5.0)
        raw_total = cfg.get("max_cycle_tokens")
        max_total = int(raw_total) if raw_total is not None else None
        return cls(
            max_input_tokens=int(cfg.get("max_input_tokens", 1_000_000)),
            max_output_tokens=int(cfg.get("max_output_tokens", 150_000)),
            max_cost_usd=float(raw_cost),
            enabled=enabled,
            max_total_tokens=max_total,
        )

    def record(
        self,
        input_tokens: int,
        output_tokens: int,
        thinking_tokens: int = 0,
        cached_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        """Mencatat token yang digunakan oleh satu panggilan LLM."""
        with self._lock:
            self._input_used += max(0, int(input_tokens or 0))
            self._output_used += max(0, int(output_tokens or 0))
            self._thinking_used += max(0, int(thinking_tokens or 0))
            self._cached_used += max(0, int(cached_tokens or 0))
            self._cost_usd_used += max(0.0, float(cost_usd or 0.0))

    def check(self) -> Tuple[bool, str]:
        """
        Memeriksa apakah budget token siklus masih aman.
        Returns:
            (is_allowed: bool, reason: str)
        """
        if not self.enabled:
            return True, "budget_guard_disabled"

        with self._lock:
            if self._input_used >= self.max_input_tokens:
                msg = f"Input token budget exceeded ({self._input_used:,}/{self.max_input_tokens:,})"
                logger.error(f"[CycleBudgetGuard] {msg}")
                return False, msg

            if self._output_used >= self.max_output_tokens:
                msg = f"Output token budget exceeded ({self._output_used:,}/{self.max_output_tokens:,})"
                logger.error(f"[CycleBudgetGuard] {msg}")
                return False, msg

            total_used = self._input_used + self._output_used
            if self.max_total_tokens is not None and self.max_total_tokens > 0 and total_used >= self.max_total_tokens:
                msg = f"Cycle token budget exceeded ({total_used:,}/{self.max_total_tokens:,})"
                logger.error(f"[CycleBudgetGuard] {msg}")
                return False, msg

            if self.max_cost_usd > 0 and self._cost_usd_used >= self.max_cost_usd:
                msg = f"Cost budget exceeded (${self._cost_usd_used:.4f}/${self.max_cost_usd:.2f})"
                logger.error(f"[CycleBudgetGuard] {msg}")
                return False, msg

        return True, "ok"

    def is_exceeded(self) -> bool:
        """Helper boolean untuk pemeriksaan cepat."""
        allowed, _ = self.check()
        return not allowed

    def get_stats(self) -> Dict[str, Any]:
        """Mengembalikan statistik konsumsi token siklus saat ini."""
        with self._lock:
            return {
                "input_used": self._input_used,
                "output_used": self._output_used,
                "thinking_used": self._thinking_used,
                "cached_used": self._cached_used,
                "total_tokens": self._input_used + self._output_used,
                "cost_usd_used": round(self._cost_usd_used, 4),
                "max_input_tokens": self.max_input_tokens,
                "max_output_tokens": self.max_output_tokens,
                "max_total_tokens": self.max_total_tokens,
                "max_cost_usd": self.max_cost_usd,
                "enabled": self.enabled,
            }

    def reset(self) -> None:
        """Reset counter di awal siklus baru."""
        with self._lock:
            self._input_used = 0
            self._output_used = 0
            self._thinking_used = 0
            self._cached_used = 0
            self._cost_usd_used = 0.0
        logger.debug("[CycleBudgetGuard] Budget counters reset for new cycle.")

    @classmethod
    def get_instance(cls, settings: Optional[dict] = None) -> "CycleBudgetGuard":
        return resolve_container_singleton(
            cls._singleton_key,
            lambda: cls.from_settings(settings),
            lock=cls._instance_lock,
        )

    @classmethod
    def reset_instance(cls) -> None:
        clear_container_singleton(cls._singleton_key, lock=cls._instance_lock)


def get_cycle_budget_guard(settings: Optional[dict] = None) -> CycleBudgetGuard:
    """Mengambil atau menginisialisasi singleton instance CycleBudgetGuard."""
    return CycleBudgetGuard.get_instance(settings)
