# ==============================================================================
# File: domain/ports/agent_runtime_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for Agent Runtime, Harness, Monitors, and Startup Checks
(PR R3.5 Slice D4).

Container key: `"agent_runtime_store"`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import AsyncContextManager, Mapping, Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class DatabaseSchemaInspectionResult:
    """Typed outcome of startup database connectivity, schema, and vector-extension verification."""

    ok: bool
    connected: bool
    db_type: str
    db_display: str
    warnings: tuple[str, ...] = ()
    missing_tables: tuple[str, ...] = ()
    missing_columns: tuple[str, ...] = ()
    has_pgvector: Optional[bool] = None
    verified_table_count: int = 0
    error: Optional[str] = None


@runtime_checkable
class SessionWalStorePort(Protocol):
    """Typed structural contract for local WAL session history stores consumed by StateRewindManager."""

    def get_connection(self) -> object:
        """Return the underlying transactional connection handle."""
        ...

    def get_messages(self, session_id: str) -> Sequence[Mapping[str, object]]:
        """Return ordered historical conversation messages for `session_id`."""
        ...

    def has_financial_side_effects(self, session_id: str, min_turn_ordinal: int) -> bool:
        """Return True if any recorded tool execution at or after `min_turn_ordinal` had financial side effects."""
        ...

    def mark_messages_carrier(self, session_id: str, min_turn_ordinal: int, carrier_marker: str) -> int:
        """Attach persistent carrier markers to messages at or after `min_turn_ordinal`."""
        ...

    def delete_messages_from_row(self, session_id: str, min_row_id: int) -> int:
        """Delete messages at or above `min_row_id` for `session_id` and return deleted count."""
        ...

    def insert_system_message(
        self,
        session_id: str,
        content: str,
        turn_ordinal: int,
        created_at: Optional[float] = None,
    ) -> int:
        """Insert a preserved synthetic system message and return its assigned row ID."""
        ...


@runtime_checkable
class AgentRuntimeStorePort(Protocol):
    """Typed persistence port for agent runtime loops, monitors, harness state, and startup checks."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        """Open a managed async transaction context."""
        ...

    def open_direct_tx(self) -> AsyncContextManager[object]:
        """Open a direct async transaction context from the configured transaction factory."""
        ...

    async def commit_tx(self, tx: object, *, label: str = "agent_runtime") -> None:
        """Commit an active transaction safely with retry/rollback handling."""
        ...

    async def ping_database(self) -> None:
        """Execute a lightweight connectivity probe, raising on database failure."""
        ...

    async def inspect_database_schema(
        self,
        *,
        critical_tables: Sequence[str],
        fallback_url: str,
        read_only: bool,
        environment: str,
        engine_override: Optional[object] = None,
    ) -> DatabaseSchemaInspectionResult:
        """Verify database connectivity, critical tables/columns, and PostgreSQL vector extension."""
        ...

    async def get_system_config_value(
        self,
        key: str,
        *,
        tx: Optional[object] = None,
    ) -> Optional[str]:
        """Fetch a single SystemConfig value by key."""
        ...

    async def get_or_init_system_config(
        self,
        *,
        key: str,
        default_value: str,
        commit_label: str = "system_config_init",
    ) -> str:
        """Return existing SystemConfig value or atomically persist and return `default_value`."""
        ...

    async def upsert_system_config(
        self,
        *,
        key: str,
        value: str,
        commit_label: str = "system_config_upsert",
    ) -> None:
        """Atomically upsert a SystemConfig key/value pair and commit."""
        ...

    async def delete_system_configs_by_prefix(
        self,
        prefix: str,
        *,
        tx: object,
    ) -> None:
        """Delete SystemConfig rows whose keys match `prefix` within an open transaction."""
        ...

    async def list_system_configs_by_prefix(
        self,
        prefix: str,
        *,
        tx: object,
    ) -> list[tuple[str, str]]:
        """Return `(key, value)` pairs for SystemConfig rows matching `prefix`."""
        ...

    async def delete_system_configs_by_keys(
        self,
        keys: Sequence[str],
        *,
        tx: object,
    ) -> None:
        """Delete SystemConfig rows matching the specified keys within an open transaction."""
        ...

    async def update_system_config_values(
        self,
        updates: Mapping[str, str],
        *,
        tx: object,
    ) -> int:
        """Update existing SystemConfig rows in-place within an open transaction and return updated count."""
        ...

    async def check_and_update_budget_status(
        self,
        *,
        tx: object,
        settings: Mapping[str, object],
        bucket: str,
    ) -> dict[str, object]:
        """Synchronize and return LLM cost budget status for `bucket`."""
        ...

    def verify_order_block_model_available(self) -> tuple[bool, Optional[str]]:
        """Check whether the OrderBlock ORM model is importable."""
        ...

    async def probe_dxy_data_table(self, *, engine_override: Optional[object] = None) -> None:
        """Execute a lightweight accessibility probe against the DXY market table."""
        ...

    async def record_session_stream_index_batch(
        self,
        entries: Sequence[Mapping[str, object]],
    ) -> None:
        """Persist a batch of session JSONL stream index offset entries."""
        ...

    def record_subagent_run_start(
        self,
        *,
        db_path: Optional[Path],
        run_id: str,
        parent_session_id: str,
        role_name: str,
        depth: int,
        now_iso: str,
    ) -> None:
        """Insert or replace a running subagent execution record in local WAL storage."""
        ...

    def record_subagent_run_finish(
        self,
        *,
        db_path: Optional[Path],
        run_id: str,
        status: str,
        now_iso: str,
        result_summary: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        """Update a subagent execution record to its terminal status in local WAL storage."""
        ...

    def get_subagent_run(
        self,
        *,
        db_path: Optional[Path],
        run_id: str,
    ) -> Optional[dict[str, object]]:
        """Retrieve a persisted subagent execution record by `run_id`."""
        ...

    async def get_latest_close_price(
        self,
        *,
        tx: object,
        symbol: str,
        as_of: datetime,
    ) -> Optional[float]:
        """Return the latest OHLCV close price for `symbol` at or before `as_of`."""
        ...

    async def emit_trading_event(
        self,
        *,
        tx: object,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str = "system",
    ) -> str:
        """Append an immutable trading event inside an existing transaction."""
        ...

    async def has_unscored_news_items(
        self,
        *,
        since: datetime,
        until: datetime,
        tx: object,
    ) -> bool:
        """Return True if at least one NewsItem with `impact IS NULL` exists in `[since, until]`."""
        ...


__all__ = [
    "AgentRuntimeStorePort",
    "DatabaseSchemaInspectionResult",
    "SessionWalStorePort",
]
