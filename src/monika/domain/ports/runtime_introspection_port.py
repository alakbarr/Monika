# ==============================================================================
# File: domain/ports/runtime_introspection_port.py
# ==============================================================================

"""Pure Domain Port for live runtime introspection (cooldowns, quotas, and MCP state)."""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, runtime_checkable


@runtime_checkable
class RuntimeIntrospectionPort(Protocol):
    """Read-only domain boundary exposing provider cooldowns, rate limits, and MCP state."""

    def get_provider_cooldowns_and_quotas(
        self,
        *,
        settings: Optional[Mapping[str, object]] = None,
    ) -> dict[str, object]:
        """Return structured provider circuit-breaker states and rate-limiter quota usage."""
        ...


__all__ = ["RuntimeIntrospectionPort"]
