"""
Package: monika.core.primitives
File: compaction.py
Description: Architectural Protocol & Registry for Progressive Memory Compaction (Pillar 5).
Clean Architecture compliant: Core definitions with zero outer layer dependencies.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Protocol, runtime_checkable

logger = logging.getLogger("TradingAgent.Compaction")

_GENERAL_DOMAIN_ALIASES = frozenset(
    {
        "coding",
        "coding_dev",
        "code",
        "developer",
        "devops",
        "research",
        "research_web",
        "cua",
        "os_cua",
        "chat",
        "general",
        "general_coding_research",
    }
)


def infer_compression_profile(messages: Optional[List[Dict[str, object]]] = None) -> str:
    """Infer whether message history belongs to 'trading' or 'general_coding_research'."""
    if not messages:
        return "trading"
    coding_score = 0
    trading_score = 0
    coding_tools = (
        "read_file",
        "write_file",
        "patch",
        "terminal",
        "execute_code",
        "search_files",
        "web_search",
        "web_fetch",
        "search_academic",
        "plan_mode",
        "manage_todo",
    )
    trading_tools = (
        "get_price",
        "get_smc",
        "submit_asset",
        "calculate_position",
        "get_cot",
        "get_dxy",
        "propose_action",
    )
    for msg in messages:
        raw_tcs = msg.get("tool_calls") or []
        tcs = raw_tcs if isinstance(raw_tcs, list) else []
        for tc in tcs:
            fn = tc.get("function", {}) if isinstance(tc, dict) else getattr(tc, "function", None)
            fn_name = str(fn.get("name", "") if isinstance(fn, dict) else getattr(fn, "name", "")).lower()
            if any(k in fn_name for k in coding_tools):
                coding_score += 2
            elif any(k in fn_name for k in trading_tools):
                trading_score += 2
        content = msg.get("content", "")
        text = str(content) if isinstance(content, (str, list)) else ""
        if re.search(r"\b(pytest|ruff|pyright|traceback|AssertionError|arXiv:|doi:)\b", text, re.IGNORECASE):
            coding_score += 2
        if re.search(r"https?://", text, re.IGNORECASE):
            coding_score += 1
        if re.search(r"\b(ATR_14|RSI_14|DXY|Stop Loss|Take Profit|RiskGate|ChoCH|BOS)\b", text):
            trading_score += 2
    return "general_coding_research" if coding_score > trading_score else "trading"


def normalize_compression_profile(
    domain_profile: Optional[str] = None,
    messages: Optional[List[Dict[str, object]]] = None,
) -> str:
    """Normalize runtime domain_profile onto canonical 'trading' or 'general_coding_research'."""
    raw = (domain_profile or "").strip().lower()
    if not raw or raw == "trading":
        return "trading"
    if raw in _GENERAL_DOMAIN_ALIASES:
        return "general_coding_research"
    if raw in {"auto", "subagent"}:
        return infer_compression_profile(messages)
    return "trading"


@runtime_checkable
class CompactionTarget(Protocol):
    """
    Protocol for components that participate in memory compaction.
    Tiers:
    - Tier 1: Soft prune (LRU expiration, ephemeral cache flush, zero IO).
    - Tier 2: Medium prune (Identity map expunge, generational GC collect 1).
    - Tier 3: Aggressive prune (WAL checkpoint, connection pool recycle, GC collect 2).
    """

    def compact(self, tier: int) -> int:
        """Execute compaction for the given tier. Returns count of freed entries/objects."""
        ...


class CompactionRegistry:
    """Central registry of compaction targets."""

    def __init__(self) -> None:
        self._targets: List[CompactionTarget] = []

    def register(self, target: CompactionTarget) -> None:
        """Register a compaction target."""
        if target not in self._targets:
            self._targets.append(target)

    def unregister(self, target: CompactionTarget) -> None:
        """Unregister a compaction target."""
        if target in self._targets:
            self._targets.remove(target)

    def compact_all(self, tier: int = 1) -> int:
        """Trigger compaction across all registered targets for specified tier."""
        total_freed = 0
        for target in list(self._targets):
            try:
                freed = target.compact(tier)
                if isinstance(freed, int):
                    total_freed += freed
            except Exception as e:
                logger.debug(f"[CompactionRegistry] Target error in tier {tier}: {e}")
        return total_freed


_GLOBAL_COMPACTION_REGISTRY: CompactionRegistry | None = None


def get_compaction_registry() -> CompactionRegistry:
    """Singleton getter for CompactionRegistry."""
    global _GLOBAL_COMPACTION_REGISTRY
    if _GLOBAL_COMPACTION_REGISTRY is None:
        _GLOBAL_COMPACTION_REGISTRY = CompactionRegistry()
    return _GLOBAL_COMPACTION_REGISTRY
