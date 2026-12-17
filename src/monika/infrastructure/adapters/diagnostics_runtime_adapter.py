# ==============================================================================
# File: infrastructure/adapters/diagnostics_runtime_adapter.py
# ==============================================================================

"""Infrastructure adapter implementing `DiagnosticsRuntimePort`."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Mapping, Optional

from sqlalchemy import text

from monika.domain.ports.diagnostics_runtime_port import (
    AuthCliDiagnosticsSnapshot,
    DatabaseDiagnosticsResult,
    DiagnosticsRuntimePort,
    PriceIntegrityDiagnosticsResult,
    TerminalSdkProbeResult,
)

logger = logging.getLogger("TradingAgent.DiagnosticsRuntimeAdapter")


class InfrastructureDiagnosticsRuntimeAdapter(DiagnosticsRuntimePort):
    """Concrete diagnostics and plugin infrastructure runtime adapter."""

    def probe_broker_terminal_sdk(self) -> TerminalSdkProbeResult:
        try:
            from monika.infrastructure.brokers.mt5_compat import (
                ensure_mt5_module,
                is_mt5linux_available,
                is_native_mt5_available,
            )

            mt5 = ensure_mt5_module()
            native = bool(is_native_mt5_available())
            rpc = bool(is_mt5linux_available())
            version = str(getattr(mt5, "__version__", "unknown")) if mt5 is not None else "unknown"
            return TerminalSdkProbeResult(
                native_available=native,
                rpc_bridge_available=rpc,
                version=version,
            )
        except Exception as exc:
            return TerminalSdkProbeResult(
                native_available=False,
                rpc_bridge_available=False,
                error=str(exc) or type(exc).__name__,
            )

    def inspect_cli_auth_providers(self) -> AuthCliDiagnosticsSnapshot:
        from monika.infrastructure.auth import (
            check_antigravity_bridge_health,
            find_agy_binary,
            get_codex_cli_auth_path,
            get_oauth_tokens,
            probe_agy_cli_auth_status,
            probe_opencode_cli_readiness,
        )

        agy_bin = find_agy_binary()
        agy_bridge_healthy = False
        agy_bridge_tier: Optional[str] = None
        agy_cli_authenticated = False
        agy_cli_tier: Optional[str] = None
        agy_cli_message = ""
        if agy_bin:
            agy_health = check_antigravity_bridge_health(timeout=0.6)
            if agy_health.get("healthy"):
                agy_bridge_healthy = True
                raw_tier = agy_health.get("tier")
                agy_bridge_tier = str(raw_tier) if raw_tier is not None else None
            else:
                cli_probe = probe_agy_cli_auth_status(timeout=6.0)
                agy_cli_authenticated = bool(cli_probe.get("authenticated"))
                raw_cli_tier = cli_probe.get("tier")
                agy_cli_tier = str(raw_cli_tier) if raw_cli_tier is not None else None
                agy_cli_message = str(cli_probe.get("message") or "")

        oc_probe = probe_opencode_cli_readiness(timeout=2.0)
        raw_oc_bin = oc_probe.get("binary")
        raw_oc_ver = oc_probe.get("version")

        return AuthCliDiagnosticsSnapshot(
            agy_binary=str(agy_bin) if agy_bin else None,
            agy_bridge_healthy=agy_bridge_healthy,
            agy_bridge_tier=agy_bridge_tier,
            agy_cli_authenticated=agy_cli_authenticated,
            agy_cli_tier=agy_cli_tier,
            agy_cli_message=agy_cli_message,
            opencode_oauth_configured=bool(get_oauth_tokens("opencode")),
            opencode_cli_binary=str(raw_oc_bin) if raw_oc_bin else None,
            opencode_cli_version=str(raw_oc_ver) if raw_oc_ver else None,
            opencode_cli_v2_ready=bool(oc_probe.get("v2_ready", False)),
            codex_oauth_configured=bool(get_oauth_tokens("codex")),
            codex_cli_auth_exists=Path(get_codex_cli_auth_path()).exists(),
        )

    def get_configured_broker_offset_hours(self, settings: Mapping[str, object]) -> float:
        from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

        return float(BrokerTimeResolver.get_configured_offset_hours(dict(settings)))

    async def probe_database_and_migrations(self) -> DatabaseDiagnosticsResult:
        from monika.infrastructure.database.db import get_session, init_db

        db_type_label = "SQLite" if "sqlite" in os.getenv("DATABASE_URL", "") else "PostgreSQL"
        blocked_count: Optional[int] = None
        alembic_ver: Optional[str] = None
        alembic_missing = False
        try:
            async with asyncio.timeout(5.0):
                await init_db()
                async with get_session() as session:
                    await session.execute(text("SELECT 1"))

                    try:
                        lock_res = await session.execute(
                            text(
                                """
                                SELECT pid, usename, pg_blocking_pids(pid) AS blocked_by, query
                                FROM pg_stat_activity
                                WHERE cardinality(pg_blocking_pids(pid)) > 0;
                                """
                            )
                        )
                        blocked_count = len(lock_res.fetchall())
                    except Exception as exc:
                        logger.debug("PostgreSQL blocked-locks count query unavailable: %s", exc)

                    try:
                        alembic_res = await session.execute(text("SELECT version_num FROM alembic_version;"))
                        raw_ver = alembic_res.scalar_one_or_none()
                        alembic_ver = str(raw_ver) if raw_ver else None
                    except Exception:
                        alembic_missing = True

            return DatabaseDiagnosticsResult(
                connected=True,
                backend_label=db_type_label,
                blocked_transactions=blocked_count,
                alembic_version=alembic_ver,
                alembic_table_missing=alembic_missing,
            )
        except Exception as exc:
            return DatabaseDiagnosticsResult(
                connected=False,
                backend_label=db_type_label,
                error=(str(exc) or type(exc).__name__)[:150],
            )

    async def check_price_ohlcv_integrity(self) -> PriceIntegrityDiagnosticsResult:
        from monika.infrastructure.database.db import get_session

        try:
            async with asyncio.timeout(15.0):
                async with get_session() as session:
                    bind = session.get_bind()
                    dialect = getattr(getattr(bind, "dialect", None), "name", "postgresql")
                    if dialect == "sqlite":
                        tbl_res = await session.execute(
                            text("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='price_ohlcv'")
                        )
                        exists = int(tbl_res.scalar() or 0)
                        if not exists:
                            return PriceIntegrityDiagnosticsResult(table_exists=False, canonical_column_exists=False)
                        col_res = await session.execute(text("PRAGMA table_info(price_ohlcv)"))
                        col_exists = any(row[1] == "canonical_timestamp" for row in col_res.fetchall())
                    else:
                        tbl_check = text(
                            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'price_ohlcv'"
                        )
                        exists = int((await session.execute(tbl_check)).scalar() or 0)
                        if not exists:
                            return PriceIntegrityDiagnosticsResult(table_exists=False, canonical_column_exists=False)
                        col_check = text(
                            "SELECT count(*) FROM information_schema.columns "
                            "WHERE table_name = 'price_ohlcv' AND column_name = 'canonical_timestamp'"
                        )
                        col_exists = bool((await session.execute(col_check)).scalar() or 0)

                    if not col_exists:
                        return PriceIntegrityDiagnosticsResult(table_exists=True, canonical_column_exists=False)

                    dup_check = text(
                        """
                        SELECT count(*) FROM (
                            SELECT symbol, timeframe, canonical_timestamp
                            FROM price_ohlcv
                            WHERE canonical_timestamp IS NOT NULL
                            GROUP BY symbol, timeframe, canonical_timestamp
                            HAVING count(*) > 1
                        ) sub
                        """
                    )
                    dup_count = int((await session.execute(dup_check)).scalar() or 0)
                    return PriceIntegrityDiagnosticsResult(
                        table_exists=True,
                        canonical_column_exists=True,
                        duplicate_groups=dup_count,
                    )
        except Exception as exc:
            return PriceIntegrityDiagnosticsResult(
                table_exists=False,
                canonical_column_exists=False,
                error=str(exc) or type(exc).__name__,
            )

    async def count_delivery_dead_letters(self) -> int:
        from monika.infrastructure.database.repositories.delivery_ledger_repo import (
            SqlAlchemyDeliveryLedgerRepository,
        )

        async with asyncio.timeout(3.0):
            return int(await SqlAlchemyDeliveryLedgerRepository().count_dead_letters())

    async def call_mcp_tool(
        self,
        server: str,
        tool: str,
        arguments: Mapping[str, object],
        *,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        from monika.infrastructure.mcp.client import McpClientManager

        manager = McpClientManager.get_instance()
        if manager:
            res: Any = await manager.call_tool(server, tool, dict(arguments), timeout=timeout)
            if isinstance(res, dict):
                return {str(k): v for k, v in res.items()}
        return {"ok": False, "error": f"MCP tool {server}/{tool} unavailable."}

    def register_llm_provider_plugin(self, plugin_id: str, plugin: object) -> None:
        from monika.infrastructure.providers.provider_registry import ProviderRegistry

        ProviderRegistry.register(plugin_id, plugin)


__all__ = ["InfrastructureDiagnosticsRuntimeAdapter"]
