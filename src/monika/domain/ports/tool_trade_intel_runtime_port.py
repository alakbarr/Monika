# ==============================================================================
# File: domain/ports/tool_trade_intel_runtime_port.py
# ==============================================================================

"""
Typed Domain Runtime Port for Trade Intelligence & Position Tool Handlers (PR R3.4 Slice C).

Encapsulates broker terminal client resolution outside the application tooling layer.
"""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, runtime_checkable


@runtime_checkable
class ToolTradeIntelRuntimePort(Protocol):
    """Typed runtime port providing broker client access for trade-intel tool handlers."""

    def get_broker_client(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[object]:
        """Resolve the active broker terminal client for trade intelligence and sizing tools."""
        ...


__all__ = ["ToolTradeIntelRuntimePort"]
