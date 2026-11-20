# ==============================================================================
# Package: tests.architecture
# File: test_tool_registry_parity.py
# ==============================================================================

"""
Tool Registry Parity & Parallel Safety Invariant Tests.
Verifies that 100% of tools registered in UnifiedToolRegistry conform to:
1. Explicit non-None ToolCapability typing.
2. Strict parallel safety (only READ or PURE_COMPUTE may have parallel_safe=True).
3. Zero dangerous dev/OS mutation tools in the default trading baseline.
4. Valid callable or resolvable handlers for all entries.
"""

from __future__ import annotations

import pytest

from monika.application.analysis.tools.unified_registry import (
    ToolCapability,
    unified_tool_registry,
)
from monika.application.agent.chat_tool_router import ChatToolRouter


def test_tool_registry_all_entries_have_explicit_capability() -> None:
    """Invariant: Every registered tool must possess an explicit non-None ToolCapability."""
    unified_tool_registry._ensure_builtins_loaded()
    entries = unified_tool_registry._tools
    assert len(entries) > 0, "UnifiedToolRegistry must have registered tools"

    missing_caps: list[str] = []
    for name, entry in entries.items():
        if entry.capability is None or not isinstance(entry.capability, ToolCapability):
            missing_caps.append(name)

    assert not missing_caps, f"Tools registered without explicit ToolCapability: {missing_caps}"


def test_tool_registry_parallel_safe_invariant() -> None:
    """Invariant: Only READ or PURE_COMPUTE tools may declare parallel_safe=True."""
    unified_tool_registry._ensure_builtins_loaded()
    entries = unified_tool_registry._tools
    violating_tools: list[tuple[str, str, bool]] = []

    for name, entry in entries.items():
        if entry.parallel_safe:
            if entry.capability not in (ToolCapability.READ, ToolCapability.PURE_COMPUTE):
                violating_tools.append((name, str(entry.capability), entry.parallel_safe))

    assert not violating_tools, (
        f"Mutating or external net tools declared parallel_safe=True (forbidden): {violating_tools}"
    )


def test_tool_registry_dangerous_tools_not_in_trading_baseline() -> None:
    """Invariant: Default trading domain baseline must never contain dangerous developer/OS tools."""
    trading_baseline = set(ChatToolRouter.DOMAIN_BASELINES.get("trading", ()))
    dangerous_dev = set(ChatToolRouter.DANGEROUS_DEV_TOOLS)
    leakage = trading_baseline.intersection(dangerous_dev)
    assert not leakage, f"Dangerous OS/dev tools leaked into default trading baseline: {leakage}"


def test_tool_registry_handler_callable_or_resolvable() -> None:
    """Invariant: Every registered tool must have a valid handler callable or path."""
    unified_tool_registry._ensure_builtins_loaded()
    entries = unified_tool_registry._tools
    unresolvable: list[str] = []

    for name, entry in entries.items():
        if not callable(entry.handler):
            unresolvable.append(name)

    assert not unresolvable, f"Registered tools with invalid/non-callable handlers: {unresolvable}"
