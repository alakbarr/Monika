# ==============================================================================
# File: domain/ports/model_discovery_port.py
# ==============================================================================

"""
Canonical Domain Port: Live Model & Provider Discovery Port.

Defines pure frozen discovery DTOs and `ModelDiscoveryPort` protocol so Application
services and schedulers can run live multi-protocol catalog probes and smoke tests
without importing `aiohttp`, `subprocess`, or provider SDK drivers directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping, Optional, Protocol, runtime_checkable

DiscoveryStatus = Literal["ok", "offline", "error", "skipped"]


@dataclass(frozen=True)
class DiscoveredModelRecord:
    """Immutable snapshot of a single model discovered from an upstream API or harness."""

    id: str
    provider: str
    wire_model: str
    display_name: Optional[str] = None
    context_window: int = 32768
    max_output_tokens: int = 4096
    supports_tool_calling: bool = True
    supports_structured_output: bool = True
    supports_json_mode: bool = True
    supports_streaming: bool = True
    supports_vision: bool = False
    supports_audio: bool = False
    supports_caching: bool = False
    supports_reasoning: bool = False
    reasoning_style: str = "none"
    supported_efforts: tuple[str, ...] = ()
    default_effort: str = "none"
    reasoning_field: str = ""
    wire_dialect: Optional[str] = None
    is_free: bool = False
    free_tier_eligible: bool = False
    billing_mode: str = "per_token"
    input_per_1m: float = 0.0
    output_per_1m: float = 0.0
    cached_read_per_1m: float = 0.0
    zdr: bool = False
    deprecated: bool = False
    source_kind: str = "http_probe"


@dataclass(frozen=True)
class ProviderDiscoveryResult:
    """Outcome of probing a single provider/router/harness endpoint."""

    provider_id: str
    status: DiscoveryStatus = "ok"
    models: tuple[DiscoveredModelRecord, ...] = ()
    fetched_at: str = ""
    error: Optional[str] = None
    sources_used: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelProbeResult:
    """Outcome of a minimal single-model live connectivity & readiness smoke test."""

    ok: bool
    provider_id: str
    model_id: str
    wire_model: str
    latency_ms: float = 0.0
    status_code: Optional[int] = None
    error: Optional[str] = None
    source: str = "smoke_probe"


@runtime_checkable
class ModelDiscoveryPort(Protocol):
    """Canonical domain port for live multi-protocol model discovery and smoke probing."""

    async def discover_provider(
        self,
        provider_id: str,
        *,
        allow_local: Optional[bool] = None,
        include_cli: bool = True,
        timeout: float = 15.0,
    ) -> ProviderDiscoveryResult:
        """Discover models available on `provider_id` without mutating active catalog state."""
        ...

    async def discover_all(
        self,
        *,
        provider_ids: Optional[tuple[str, ...]] = None,
        include_cli: bool = True,
        timeout: float = 15.0,
    ) -> Mapping[str, ProviderDiscoveryResult]:
        """Discover models across all configured (or specified) enabled providers."""
        ...

    async def probe_model(
        self,
        model_id: str,
        *,
        provider_id: Optional[str] = None,
        timeout: float = 15.0,
    ) -> ModelProbeResult:
        """Execute a minimal non-trading smoke test verifying model route connectivity."""
        ...


__all__ = [
    "DiscoveredModelRecord",
    "DiscoveryStatus",
    "ModelDiscoveryPort",
    "ModelProbeResult",
    "ProviderDiscoveryResult",
]
