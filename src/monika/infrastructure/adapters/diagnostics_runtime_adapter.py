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
    MissionCronHealthDTO,
    OfflineSqliteCheckDTO,
    PriceIntegrityDiagnosticsResult,
    TerminalSdkProbeResult,
    WalIntegrityItemDTO,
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

    def probe_mission_and_cron_health(self, data_dir: Optional[Path] = None) -> MissionCronHealthDTO:
        import sqlite3
        from contextlib import closing
        from sqlalchemy import func, inspect, select
        from monika.core.paths import get_data_dir
        from monika.infrastructure.database.models import CronJob, Mission
        from monika.infrastructure.database.sync_engine import (
            create_sync_session_factory,
            get_sync_engine,
            resolve_sync_database_url,
        )

        base_dir = data_dir if data_dir is not None else get_data_dir()
        missions_db = base_dir / "missions" / "missions.db"
        cron_db = base_dir / "universal_cron.db"
        canonical_db = base_dir / "monika.db"
        running_cnt = 0
        active_cron = 0
        canonical_has_tables = False
        try:
            eng = None
            sync_url = resolve_sync_database_url()
            if data_dir is not None and (data_dir != get_data_dir() or sync_url.startswith("sqlite")):
                if canonical_db.exists():
                    eng = get_sync_engine(canonical_db, isolated=True)
            elif not sync_url.startswith("sqlite") or canonical_db.exists():
                eng = get_sync_engine()

            if eng is not None:
                insp = inspect(eng)
                tbls = set(insp.get_table_names())
                if "missions" in tbls or "cron_jobs" in tbls:
                    canonical_has_tables = True
                    with create_sync_session_factory(eng)() as sess:
                        if "missions" in tbls:
                            running_cnt = int(
                                sess.execute(
                                    select(func.count(Mission.mission_id)).where(
                                        Mission.status.in_(("RUNNING", "running", "QUEUED"))
                                    )
                                ).scalar_one_or_none()
                                or 0
                            )
                        if "cron_jobs" in tbls:
                            active_cron = int(
                                sess.execute(
                                    select(func.count(CronJob.job_id)).where(CronJob.is_active == 1)
                                ).scalar_one_or_none()
                                or 0
                            )
        except Exception as exc:
            logger.debug("Canonical mission/cron probe fallback: %s", exc)

        if not canonical_has_tables and not missions_db.exists() and not cron_db.exists():
            return MissionCronHealthDTO(initialized=False)

        if not canonical_has_tables and missions_db.exists():
            try:
                with closing(sqlite3.connect(str(missions_db), timeout=1.0)) as conn:
                    row = conn.execute("SELECT COUNT(*) FROM missions WHERE LOWER(status) = 'running'").fetchone()
                    running_cnt = int(row[0]) if row else 0
            except sqlite3.Error as exc:
                return MissionCronHealthDTO(initialized=True, error=str(exc))

        return MissionCronHealthDTO(
            initialized=True,
            running_missions=running_cnt,
            active_cron_jobs=active_cron,
        )

    def probe_offline_sqlite_file(self, file_path: Path) -> OfflineSqliteCheckDTO:
        import sqlite3

        if file_path.exists():
            try:
                conn = sqlite3.connect(str(file_path), timeout=5.0)
                cursor = conn.cursor()
                cursor.execute("PRAGMA integrity_check;")
                res = cursor.fetchone()
                conn.close()
                if res and res[0] == "ok":
                    return OfflineSqliteCheckDTO(
                        status="OK",
                        detail=f"Offline SQLite integrity verified ({file_path.name}).",
                    )
                return OfflineSqliteCheckDTO(status="WARN", detail=f"Integrity check returned: {res}")
            except Exception as e:
                return OfflineSqliteCheckDTO(status="WARN", detail=f"Offline SQLite check failed: {e}")

        parent_dir = file_path.parent
        if parent_dir.exists() and os.access(parent_dir, os.W_OK):
            return OfflineSqliteCheckDTO(
                status="OK",
                detail=f"SQLite target file will be initialized in {parent_dir}.",
            )
        return OfflineSqliteCheckDTO(
            status="WARN",
            detail=f"SQLite directory not writable or missing: {parent_dir}",
        )

    def probe_wal_stores_health(self) -> list[WalIntegrityItemDTO]:
        import sqlite3
        from monika.core.paths import (
            get_checkpoints_db_path,
            get_data_dir,
            get_harness_state_db_path,
            get_session_db_path,
        )
        from monika.infrastructure.database.db import get_canonical_db_path

        candidates = [
            get_canonical_db_path(),
            get_session_db_path(),
            get_checkpoints_db_path(),
            get_harness_state_db_path(),
            get_data_dir() / "universal_cron.db",
        ]
        seen: set[Path] = set()
        items: list[WalIntegrityItemDTO] = []
        for db_file in candidates:
            resolved = db_file.resolve()
            if resolved in seen or not resolved.exists():
                continue
            seen.add(resolved)
            try:
                conn = sqlite3.connect(str(resolved), timeout=5.0)
                cursor = conn.cursor()
                cursor.execute("PRAGMA integrity_check;")
                res = cursor.fetchone()
                conn.close()
                if res and res[0] == "ok":
                    items.append(
                        WalIntegrityItemDTO(
                            name=f"wal:{resolved.name}",
                            status="OK",
                            detail=f"Integrity check passed ({resolved.name}).",
                        )
                    )
                else:
                    items.append(
                        WalIntegrityItemDTO(
                            name=f"wal:{resolved.name}",
                            status="WARN",
                            detail=f"Integrity check returned: {res}",
                        )
                    )
            except Exception as e:
                items.append(
                    WalIntegrityItemDTO(
                        name=f"wal:{resolved.name}",
                        status="WARN",
                        detail=f"WAL check error: {e}",
                    )
                )
        return items


__all__ = ["InfrastructureDiagnosticsRuntimeAdapter"]
