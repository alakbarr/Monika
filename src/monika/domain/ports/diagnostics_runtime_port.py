# ==============================================================================
# File: domain/ports/diagnostics_runtime_port.py
# ==============================================================================

"""
Domain port for system diagnostics probes and plugin runtime infrastructure bridges.

Encapsulates broker terminal SDK probing, CLI/OAuth inspection, database health/schema
checks, delivery dead-letter counts, MCP invocation with timeout, and LLM provider
plugin registration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class TerminalSdkProbeResult:
    """Result of probing local or RPC broker terminal SDK availability."""

    native_available: bool
    rpc_bridge_available: bool
    version: str = "unknown"
    error: Optional[str] = None


@dataclass(frozen=True)
class AuthCliDiagnosticsSnapshot:
    """Aggregated local CLI and OAuth subscription credential readiness."""

    agy_binary: Optional[str] = None
    agy_bridge_healthy: bool = False
    agy_bridge_tier: Optional[str] = None
    agy_cli_authenticated: bool = False
    agy_cli_tier: Optional[str] = None
    agy_cli_message: str = ""
    opencode_oauth_configured: bool = False
    opencode_cli_binary: Optional[str] = None
    opencode_cli_version: Optional[str] = None
    opencode_cli_v2_ready: bool = False
    codex_oauth_configured: bool = False
    codex_cli_auth_exists: bool = False


@dataclass(frozen=True)
class DatabaseDiagnosticsResult:
    """Result of live database connectivity, lock, and migration revision probe."""

    connected: bool
    backend_label: str
    blocked_transactions: Optional[int] = None
    alembic_version: Optional[str] = None
    alembic_table_missing: bool = False
    error: Optional[str] = None


@dataclass(frozen=True)
class PriceIntegrityDiagnosticsResult:
    """Result of checking canonical OHLCV bar grid uniqueness and schema."""

    table_exists: bool
    canonical_column_exists: bool
    duplicate_groups: int = 0
    error: Optional[str] = None


@runtime_checkable
class DiagnosticsRuntimePort(Protocol):
    """Strictly typed runtime port for system diagnostics and plugin infrastructure hooks."""

    def probe_broker_terminal_sdk(self) -> TerminalSdkProbeResult:
        """Check whether native broker terminal SDK or RPC bridge is available."""
        ...

    def inspect_cli_auth_providers(self) -> AuthCliDiagnosticsSnapshot:
        """Inspect Antigravity CLI, OpenCode, and Codex OAuth/CLI credential availability."""
        ...

    def get_configured_broker_offset_hours(self, settings: Mapping[str, object]) -> float:
        """Return configured broker server UTC offset in hours, raising if invalid/missing."""
        ...

    async def probe_database_and_migrations(self) -> DatabaseDiagnosticsResult:
        """Probe database connectivity, blocking locks, and Alembic head revision."""
        ...

    async def check_price_ohlcv_integrity(self) -> PriceIntegrityDiagnosticsResult:
        """Verify `price_ohlcv` table presence, canonical timestamp column, and duplicate count."""
        ...

    async def count_delivery_dead_letters(self) -> int:
        """Return count of permanently failed notification delivery records."""
        ...

    async def call_mcp_tool(
        self,
        server: str,
        tool: str,
        arguments: Mapping[str, object],
        *,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Invoke an external MCP server tool with timeout boundary."""
        ...

    def register_llm_provider_plugin(self, plugin_id: str, plugin: object) -> None:
        """Register an LLM provider plugin instance in the infrastructure provider registry."""
        ...


__all__ = [
    "AuthCliDiagnosticsSnapshot",
    "DatabaseDiagnosticsResult",
    "DiagnosticsRuntimePort",
    "PriceIntegrityDiagnosticsResult",
    "TerminalSdkProbeResult",
]
