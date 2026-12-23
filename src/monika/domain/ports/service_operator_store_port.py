# ==============================================================================
# File: domain/ports/service_operator_store_port.py
# ==============================================================================

"""
Typed Domain Persistence & Runtime Ports for Operator, Config, Webhook, Session,
Topic Binding, Onboarding, and CLI/TUI Services (PR R3.2 Wave A).
"""

from __future__ import annotations

from datetime import datetime
from typing import AsyncContextManager, AsyncGenerator, Mapping, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class ServiceOperatorStorePort(Protocol):
    """Typed store & runtime port for RiskControl, ConfigManagement, Webhook, Session, Topic, and Onboarding."""

    def open_tx(self, *, tx_opener: Optional[object] = None) -> AsyncContextManager[object]:
        """Open a managed async transaction context using an optional explicit opener."""
        ...

    def open_write_tx(self) -> AsyncContextManager[object]:
        """Open a write-locked async transaction context."""
        ...

    def get_tx_factory(self) -> object:
        """Return the underlying async transaction factory callable."""
        ...

    def stream_db_dependency(self) -> AsyncGenerator[object, None]:
        """Yield a managed DB transaction for FastAPI dependency injection."""
        ...

    async def init_storage(self) -> None: ...

    async def close_storage(self) -> None: ...

    def get_storage_models(self) -> object: ...

    def get_storage_backend(self) -> object: ...

    def get_pty_manager(self) -> object: ...

    def run_storage_repair_ledger(self) -> None: ...

    async def test_database_connectivity(self, db_url: str) -> Optional[str]: ...

    def probe_broker_terminal_connection(
        self, account: str, password: str, server: str, path: str
    ) -> dict[str, object]: ...

    def detect_subscription_provider_flags(self, env: Optional[dict[str, str]] = None) -> dict[str, bool]: ...

    def configure_llm_rate_limiters(self, settings: Mapping[str, object]) -> None: ...

    async def ensure_runtime_sidecars(self, settings: Mapping[str, object]) -> None: ...

    async def shutdown_runtime_sidecars(self) -> None: ...

    async def run_mcp_stdio(self, settings: Mapping[str, object]) -> None: ...

    def get_mcp_dispatcher_factory(self) -> object: ...

    async def persist_kill_switch_activation(
        self,
        *,
        actor: str,
        reason: str,
        tx_opener: Optional[object] = None,
    ) -> None: ...

    async def get_system_config_value(
        self,
        key: str,
        *,
        tx: object,
    ) -> Optional[str]: ...

    async def set_system_config_value(
        self,
        key: str,
        value: str,
        *,
        description: str,
        tx: object,
    ) -> None: ...

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
        commit: bool = True,
    ) -> None: ...

    def invalidate_cost_tracker_cache(self) -> None: ...

    async def list_closed_paper_trade_pnl(
        self,
        *,
        tx: object,
        track: Optional[str] = None,
        strategy_ids: Optional[Sequence[str]] = None,
    ) -> list[tuple[Optional[float], Optional[float]]]: ...

    async def record_config_update_audit(
        self,
        *,
        actor: str,
        reason: str,
        override_audit_note: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> None: ...

    def create_webhook_nonce_store(self, db_path: object) -> object: ...

    async def record_webhook_intel(
        self,
        *,
        symbol: str,
        intel_text: str,
        created_at: datetime,
        expires_at: datetime,
        audit_description: str,
        tx_opener: Optional[object] = None,
    ) -> None: ...

    async def create_webhook_trade_trigger(
        self,
        *,
        condition_json: str,
        created_at: datetime,
        direction: str,
        symbol: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[int]: ...

    async def list_conversation_sessions(
        self,
        *,
        source: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_session_messages(
        self,
        *,
        session_id: str,
        limit: int = 100,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def rename_conversation_session(
        self,
        *,
        session_id: str,
        title: str,
        tx_opener: Optional[object] = None,
    ) -> bool: ...

    async def delete_conversation_session(
        self,
        *,
        session_id: str,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def list_tui_active_sessions(
        self,
        *,
        limit: int = 5,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def get_topic_binding_session_id(
        self,
        chat_id: int,
        topic_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[str]: ...

    async def create_or_update_topic_binding(
        self,
        chat_id: int,
        topic_id: int,
        topic_name: str,
        default_session_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> str: ...

    async def delete_topic_binding(
        self,
        chat_id: int,
        topic_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> None: ...

    async def list_topic_bindings(
        self,
        chat_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[object]: ...


@runtime_checkable
class ServiceCliStorePort(Protocol):
    """Typed store & runtime port for CliRuntimeService."""

    async def create_db_backup(self, settings: Mapping[str, object], *, force: bool = True) -> dict[str, object]: ...

    async def inject_tui_steer(self, *, message: str, mode: str) -> None: ...

    async def list_cli_activity_logs(
        self,
        *,
        lines: int = 50,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        after_id: Optional[int] = None,
    ) -> list[dict[str, object]]: ...

    async def list_tui_active_sessions_summary(self, *, limit: int = 5) -> list[dict[str, object]]: ...

    async def get_daemon_status_raw(self, *, tx: object) -> dict[str, object]: ...

    async def fetch_tui_db_snapshot_data(self, *, tx: object) -> dict[str, object]: ...

    def get_context_tracker_summary(self) -> Optional[dict[str, object]]: ...

    async def get_latest_benchmark_results(self, *, run_id: Optional[int] = None) -> dict[str, object]: ...

    async def list_benchmark_runs(self, *, limit: int = 15) -> list[dict[str, object]]: ...

    def get_auth_provider(self) -> object: ...


@runtime_checkable
class ProgrammaticMigrationPort(Protocol):
    """Typed port for programmatic schema migrations independent of CWD."""

    async def run_alembic_upgrade(
        self,
        target_url: Optional[str] = None,
        revision: str = "head",
    ) -> tuple[bool, str]: ...

    def run_alembic_upgrade_sync(
        self,
        target_url: Optional[str] = None,
        revision: str = "head",
    ) -> tuple[bool, str]: ...


__all__ = [
    "ProgrammaticMigrationPort",
    "ServiceCliStorePort",
    "ServiceOperatorStorePort",
]
