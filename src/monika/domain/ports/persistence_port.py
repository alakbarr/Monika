# ==============================================================================
# File: domain/ports/persistence_port.py
# ==============================================================================

"""
Canonical Domain Port #1: Persistence & Unit-of-Work Gateway Port.

Defines pure abstract interfaces for transactional database access, repositories,
event stores, cost tracking, session WAL management, and SQLite maintenance without
exposing SQLAlchemy, ORM models, or driver specifics to the domain/application layers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from monika.domain.ports.unit_of_work import UnitOfWorkPort


@runtime_checkable
class SqliteMaintenancePort(Protocol):
    """Port for SQLite WAL maintenance operations (e.g. PRAGMA shrink_memory)."""

    async def shrink_memory(self, db_path: Optional[Path] = None) -> bool:
        """Run PRAGMA shrink_memory asynchronously off the event loop."""
        ...


@runtime_checkable
class PersistencePort(Protocol):
    """Canonical persistence gateway coordinating UnitOfWork, repositories, and DB services."""

    def unit_of_work(self, session: Any = None, *, read_only: bool = False) -> UnitOfWorkPort:
        """Create a transactional UnitOfWork bound to an optional existing session."""
        ...

    def session_scope(self, *, read_only: bool = False) -> Any:
        """Return an async context manager yielding a persistence session."""
        ...

    def write_session_scope(self) -> Any:
        """Return an async context manager yielding a write-locked persistence session."""
        ...

    async def init_db(self) -> None:
        """Initialize persistence schema / connection pools."""
        ...

    async def close_db(self) -> None:
        """Gracefully close persistence connection pools."""
        ...

    async def safe_commit(self, session: Any, **kwargs: Any) -> Any:
        """Commit a session with retry/deadlock protection."""
        ...

    async def check_connectivity(self) -> bool:
        """Probe active database connectivity (returns True if healthy)."""
        ...

    def get_database_url(self) -> str:
        """Return sanitized/active database URL scheme."""
        ...

    def get_event_store(self) -> Any:
        """Return canonical TradingEventStore class/instance."""
        ...

    def get_cost_tracker(self) -> Any:
        """Return canonical CostTracker class/instance."""
        ...

    def get_session_db(self, *args: Any, **kwargs: Any) -> Any:
        """Return canonical SQLite WAL session store."""
        ...

    def get_repair_ledger(self, *args: Any, **kwargs: Any) -> Any:
        """Return canonical tool/session repair ledger."""
        ...

    def get_webhook_nonce_store(self, *args: Any, **kwargs: Any) -> Any:
        """Return canonical webhook replay nonce store."""
        ...

    def get_backup_service(self) -> Any:
        """Return database backup utility module/facade."""
        ...

    def get_cleanup_service(self) -> Any:
        """Return database retention/cleanup utility module/facade."""
        ...

    def get_fts5_helper(self) -> Any:
        """Return CJK/FTS5 search normalization helper module/facade."""
        ...

    def get_telemetry_sinks(self) -> Any:
        """Return batched database telemetry sink utilities."""
        ...

    def get_repository(self, name: str, session: Any = None, **kwargs: Any) -> Any:
        """Resolve a named repository adapter bound to `session`."""
        ...

    async def shrink_sqlite_memory(self, db_path: Optional[Path] = None) -> bool:
        """Invoke PRAGMA shrink_memory via off-loop SQLite WAL maintenance adapter."""
        ...


_UOW_FACTORY: Optional[Callable[..., UnitOfWorkPort]] = None
_PERSISTENCE_PORT: Optional[PersistencePort] = None


def register_unit_of_work_factory(factory: Callable[..., UnitOfWorkPort]) -> None:
    """Register the concrete UnitOfWork factory from the composition root."""
    global _UOW_FACTORY
    _UOW_FACTORY = factory


def get_unit_of_work(session: Any = None, *, read_only: bool = False) -> UnitOfWorkPort:
    """Instantiate a UnitOfWorkPort from the registered composition root factory."""
    if _UOW_FACTORY is not None:
        return _UOW_FACTORY(session=session, read_only=read_only)
    if _PERSISTENCE_PORT is not None:
        return _PERSISTENCE_PORT.unit_of_work(session=session, read_only=read_only)
    raise RuntimeError("UnitOfWork factory is not registered in domain.ports.persistence_port")


def register_persistence_port(port: PersistencePort) -> None:
    """Register the canonical PersistencePort implementation from bootstrap."""
    global _PERSISTENCE_PORT
    _PERSISTENCE_PORT = port


def get_persistence_port() -> PersistencePort:
    """Return the registered canonical PersistencePort (fail-closed if unregistered)."""
    if _PERSISTENCE_PORT is None:
        raise RuntimeError("PersistencePort is not registered in domain.ports.persistence_port")
    return _PERSISTENCE_PORT


__all__ = [
    "SqliteMaintenancePort",
    "PersistencePort",
    "register_unit_of_work_factory",
    "get_unit_of_work",
    "register_persistence_port",
    "get_persistence_port",
]
