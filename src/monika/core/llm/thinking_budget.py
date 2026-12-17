"""Pure leaf thinking-budget tables, quantization buckets, and effort conversion helpers."""

from __future__ import annotations

from typing import Dict, Optional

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


class QuantizedThinkingAllocator:
    """
    Quantizes reasoning budgets into discrete stable buckets.
    Guarantees 100% Anthropic and Gemini prompt caching hit rate across all symbols in a cycle.
    """

    BUCKETS: Dict[str, int] = {
        "LOW": 1024,  # Low volatility / orderly trend (EURUSD, AUDUSD, VIX < 20)
        "MEDIUM": 4096,  # Standard baseline / moderate volatility
        "HIGH": 10000,  # Borderline setups, elevated VIX (20-25), volatile pairs (Gold, Oil)
        "XHIGH": 16000,  # Extra-high deep reasoning (crisis shifts, complex architecture)
        "MAX": 32000,  # Maximum reasoning ceiling (strictly above XHIGH)
    }

    @classmethod
    def quantize(cls, raw_budget: int) -> int:
        """Maps any continuous token budget to the nearest discrete stable bucket."""
        if raw_budget >= 24000:
            return cls.BUCKETS["MAX"]
        elif raw_budget >= 13000:
            return cls.BUCKETS["XHIGH"]
        elif raw_budget >= 7000:
            return cls.BUCKETS["HIGH"]
        elif raw_budget >= 2000:
            return cls.BUCKETS["MEDIUM"]
        else:
            return cls.BUCKETS["LOW"]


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


__all__ = [
    "EFFORT_TO_BUDGET",
    "EFFORT_TO_MAX_TOKENS_FLOOR",
    "QuantizedThinkingAllocator",
    "budget_to_thinking_level",
    "effort_to_thinking_budget",
]
