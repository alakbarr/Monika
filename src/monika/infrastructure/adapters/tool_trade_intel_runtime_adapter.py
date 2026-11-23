# ==============================================================================
# File: infrastructure/adapters/tool_trade_intel_runtime_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for ToolTradeIntelRuntimePort (PR R3.4 Slice C)."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from monika.domain.ports.tool_trade_intel_runtime_port import ToolTradeIntelRuntimePort
from monika.infrastructure.brokers.mt5 import client as mt5_client_mod


class InfrastructureToolTradeIntelRuntimeAdapter(ToolTradeIntelRuntimePort):
    """Infrastructure adapter resolving broker clients via dynamic module lookup."""

    def get_broker_client(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[object]:
        if settings is None:
            return mt5_client_mod.get_mt5_client()
        cfg: dict[str, Any] = settings if isinstance(settings, dict) else dict(settings)
        return mt5_client_mod.get_mt5_client(cfg)


__all__ = ["InfrastructureToolTradeIntelRuntimeAdapter"]
