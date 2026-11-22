# ==============================================================================
# File: domain/ports/sandbox_storage_port.py
# ==============================================================================

"""
Canonical Domain Port #7: Sandbox, Artifact Storage, Audit Ledger & Neural ML Port.

Defines strictly typed domain protocols and immutable DTOs for container sandboxes,
redacted artifact spill storage, trade workspace journaling, hash-chained audit
ledgers, and neural time-series forecasting sidecars.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.ports.sandbox_port import ContainerSandboxPort


@dataclass(frozen=True)
class SpillArtifactRecord:
    """Immutable pointer to an artifact persisted in the spill store."""

    artifact_id: str
    path: str
    preview: str
    byte_size: int


@dataclass(frozen=True)
class JournalWriteResult:
    """Typed outcome of writing a trade journal entry to the operator workspace."""

    succeeded: bool
    markdown_path: Optional[str] = None
    spreadsheet_path: Optional[str] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class AuditChainIntegrity:
    """Typed verification result for the cryptographic audit ledger chain."""

    valid: bool
    detail: str
    entry_count: int = 0


@dataclass(frozen=True)
class NeuralForecastSummary:
    """Typed forecast output from the neural time-series forecasting engine."""

    available: bool
    symbol: str
    timeframe: str
    point_forecast: tuple[float, ...] = ()
    quantiles: dict[str, tuple[float, ...]] = field(default_factory=dict)
    error: Optional[str] = None


@runtime_checkable
class SandboxAndStoragePort(Protocol):
    """Canonical typed gateway for sandboxes, spill storage, trade journaling, audit chain, and ML sidecars."""

    def create_container_sandbox(
        self,
        *,
        image: Optional[str] = None,
        workspace_root: Optional[Path] = None,
    ) -> ContainerSandboxPort:
        """Instantiate a hardened container sandbox adhering to ContainerSandboxPort."""
        ...

    def save_spill_text(
        self,
        session_id: str,
        tool_name: str,
        content: str,
    ) -> SpillArtifactRecord:
        """Persist redacted tool output text and return an immutable SpillArtifactRecord."""
        ...

    def load_spill_text(self, artifact_id_or_path: str) -> Optional[str]:
        """Read previously spilled artifact text by ID or path."""
        ...

    def cleanup_expired_spills(self, *, max_age_seconds: int = 86400) -> int:
        """Prune expired spill artifacts and return removed count."""
        ...

    def record_trade_journal(
        self,
        trade_data: Mapping[str, object],
        *,
        settings: Optional[Mapping[str, object]] = None,
    ) -> JournalWriteResult:
        """Write a trade summary to the configured workspace journal files."""
        ...

    async def append_audit_record(
        self,
        action: str,
        payload: Mapping[str, object],
    ) -> str:
        """Append a tamper-evident record to the cryptographic audit ledger and return its hash."""
        ...

    def verify_audit_chain(self) -> AuditChainIntegrity:
        """Verify cryptographic hash-chain integrity of the audit ledger."""
        ...

    def is_neural_forecast_sidecar_healthy(self, *, timeout_seconds: float = 1.0) -> bool:
        """Check whether the neural forecasting sidecar process is reachable."""
        ...

    async def compute_neural_forecast(
        self,
        symbol: str,
        timeframe: str,
        values: Sequence[float],
        *,
        horizon: int = 12,
    ) -> NeuralForecastSummary:
        """Compute statistical/neural quantile forecast for `values`."""
        ...


__all__ = [
    "AuditChainIntegrity",
    "JournalWriteResult",
    "NeuralForecastSummary",
    "SandboxAndStoragePort",
    "SpillArtifactRecord",
]
