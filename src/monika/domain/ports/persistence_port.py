# ==============================================================================
# File: domain/ports/persistence_port.py
# ==============================================================================

"""
Canonical Domain Port #1: Persistence & Unit-of-Work Gateway Port.

Defines strictly typed domain protocols and immutable DTOs for atomic transactions,
database lifecycle/maintenance, event sourcing, LLM cost budgeting, and durable
webhook replay protection — completely encapsulating ORM and session mechanics
inside `monika.infrastructure.database`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import AsyncContextManager, Mapping, Optional, Protocol, runtime_checkable

from monika.domain.ports.unit_of_work import UnitOfWorkPort


@dataclass(frozen=True)
class DatabaseHealthStatus:
    """Typed connectivity and engine health snapshot."""

    healthy: bool
    backend: str
    detail: str = ""


@dataclass(frozen=True)
class BackupOutcome:
    """Typed outcome of an automated or manual database backup."""

    succeeded: bool
    backup_path: Optional[str] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class CleanupSummary:
    """Typed summary of database retention and maintenance cleanup."""

    succeeded: bool
    details: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PersistedEventRecord:
    """Immutable domain event record returned from the event store."""

    event_id: str
    event_type: str
    correlation_id: str
    causation_id: Optional[str]
    actor: str
    payload: dict[str, object]
    created_at: Optional[datetime] = None


@runtime_checkable
class UnitOfWorkFactoryPort(Protocol):
    """Typed factory creating transactional UnitOfWorkPort scopes."""

    def create(self, *, read_only: bool = False) -> UnitOfWorkPort:
        """Create a new UnitOfWorkPort scope."""
        ...


@runtime_checkable
class DatabaseMaintenancePort(Protocol):
    """Typed port for database lifecycle, health checks, backups, retention, and memory compaction."""

    async def initialize(self) -> None:
        """Initialize persistence schema and connection pools."""
        ...

    async def ensure_tables(self) -> None:
        """Idempotently ensure all relational metadata tables exist."""
        ...

    async def close(self) -> None:
        """Gracefully close database pools and release file handles."""
        ...

    async def check_health(self) -> DatabaseHealthStatus:
        """Probe active database connectivity and report backend type."""
        ...

    async def compact_memory(self, db_path: Optional[Path] = None) -> bool:
        """Release cached embedded-database page memory off the event loop."""
        ...

    def compact_memory_sync(self, db_path: Optional[Path] = None) -> bool:
        """Release cached embedded-database page memory synchronously for worker threads."""
        ...

    async def create_backup(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        force: bool = False,
    ) -> BackupOutcome:
        """Execute a database backup and return its typed outcome."""
        ...

    async def run_retention_cleanup(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> CleanupSummary:
        """Apply data retention policies and post-cleanup maintenance."""
        ...


@runtime_checkable
class EventStorePort(Protocol):
    """Typed append-only trading event store port."""

    async def emit_event(
        self,
        event_type: str,
        payload: Mapping[str, object],
        *,
        correlation_id: str = "system",
        causation_id: Optional[str] = None,
        actor: str = "system",
        strict: Optional[bool] = None,
    ) -> str:
        """Append an immutable event and return its generated event ID."""
        ...

    async def get_event_chain(self, correlation_id: str) -> list[PersistedEventRecord]:
        """Return chronologically ordered events sharing `correlation_id`."""
        ...


@runtime_checkable
class CostTrackingPort(Protocol):
    """Typed port for LLM budget pause state and rolling cost telemetry."""

    async def is_budget_paused(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        bucket: str = "trading",
    ) -> bool:
        """Return True if the specified LLM cost bucket is currently paused."""
        ...

    async def clear_budget_pause(self, *, bucket: Optional[str] = None) -> None:
        """Clear budget pause flags for one or all cost buckets."""
        ...

    async def get_rolling_7day_cost(self) -> dict[str, object]:
        """Return rolling 7-day LLM spend breakdown."""
        ...


@runtime_checkable
class WebhookNonceStorePort(Protocol):
    """Typed durable anti-replay nonce store port."""

    def check_and_record(self, nonce: str, now: float, cutoff: float) -> bool:
        """Return True and record `nonce` if unseen since `cutoff`; False on replay."""
        ...


@runtime_checkable
class PersistencePort(Protocol):
    """Canonical persistence gateway coordinating UnitOfWork, locks, maintenance, events, and costs."""

    def unit_of_work(self, *, read_only: bool = False) -> UnitOfWorkPort:
        """Create a transactional UnitOfWorkPort without exposing database sessions."""
        ...

    def advisory_lock(self, key: str) -> AsyncContextManager[bool]:
        """Acquire a named transactional advisory lock asynchronously."""
        ...

    @property
    def maintenance(self) -> DatabaseMaintenancePort:
        """Database lifecycle, health probe, backup, cleanup, and memory compaction port."""
        ...

    @property
    def events(self) -> EventStorePort:
        """Append-only trading event store port."""
        ...

    @property
    def costs(self) -> CostTrackingPort:
        """LLM spend and budget pause tracking port."""
        ...

    def open_webhook_nonce_store(self, db_path: Optional[Path] = None) -> WebhookNonceStorePort:
        """Open a durable webhook replay nonce store bound to canonical DB or `db_path`."""
        ...


__all__ = [
    "BackupOutcome",
    "CleanupSummary",
    "CostTrackingPort",
    "DatabaseHealthStatus",
    "DatabaseMaintenancePort",
    "EventStorePort",
    "PersistedEventRecord",
    "PersistencePort",
    "UnitOfWorkFactoryPort",
    "WebhookNonceStorePort",
]
