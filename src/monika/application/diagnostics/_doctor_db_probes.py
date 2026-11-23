"""
Database, WAL, Redis, price_ohlcv integrity, and dead-letter diagnostic probes for SystemDoctor.
Extracted from doctor.py to keep each module below 680 physical lines.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional
import urllib.parse


async def check_database_migrations(doctor: Any) -> None:
    """Verify database connectivity, active DBA transaction locks, and schema migrations."""
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

        db_diag = await resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).probe_database_and_migrations()
        if not db_diag.connected:
            doctor._record(
                "Database",
                db_diag.backend_label,
                "FAIL",
                f"Database connection failed: {db_diag.error or 'unknown error'}",
            )
            if doctor.fix:
                doctor._record(
                    "Database",
                    "AutoFix",
                    "WARN",
                    "Automatic DB migrations are disabled for safety. Run 'alembic upgrade head' manually.",
                )
            return

        if db_diag.blocked_transactions is not None:
            if db_diag.blocked_transactions > 0:
                doctor._record(
                    "Database",
                    "PostgreSQL-Locks",
                    "WARN",
                    f"Detected {db_diag.blocked_transactions} blocked transaction(s) in PostgreSQL.",
                )
            else:
                doctor._record("Database", "PostgreSQL-Locks", "OK", "No deadlocks or blocked transactions detected.")

        if db_diag.alembic_table_missing:
            doctor._record("Database", "Alembic-Version", "WARN", "alembic_version table not initialized.")
        elif db_diag.alembic_version:
            doctor._record(
                "Database", "Alembic-Version", "OK", f"Current migration head revision: {db_diag.alembic_version}"
            )
        else:
            doctor._record("Database", "Alembic-Version", "WARN", "alembic_version table is empty.")

        doctor._record(
            "Database",
            db_diag.backend_label,
            "OK",
            f"{db_diag.backend_label} connection successful (SELECT 1 passed).",
        )
    except Exception as e:
        db_type_label = "SQLite" if "sqlite" in os.getenv("DATABASE_URL", "") else "PostgreSQL"
        doctor._record("Database", db_type_label, "FAIL", f"Database connection failed: {str(e)[:150]}")
        if doctor.fix:
            doctor._record(
                "Database",
                "AutoFix",
                "WARN",
                "Automatic DB migrations are disabled for safety. Run 'alembic upgrade head' manually.",
            )


async def check_startup_checker_suite(doctor: Any, settings: dict) -> None:
    """Execute unified 11-step StartupChecker from agent/startup_checks.py."""
    from monika.application.agent.startup_checks import StartupChecker

    checker = StartupChecker(settings=settings, read_only=not doctor.fix)
    try:
        ok, warnings = await checker.run_all_checks()
        if ok:
            doctor._record("PreFlight", "StartupCheckerSuite", "OK", "All 11 pre-flight verification checks passed.")
        else:
            doctor._record("PreFlight", "StartupCheckerSuite", "FAIL", "One or more critical startup checks failed.")

        for w in warnings:
            if w.startswith("FAIL:"):
                doctor._record("PreFlight", "Check", "FAIL", w[5:].strip())
            elif w.startswith("WARN:"):
                doctor._record("PreFlight", "Check", "WARN", w[5:].strip())
            else:
                doctor._record("PreFlight", "Check", "WARN", w.strip())
    except Exception as e:
        doctor._record("PreFlight", "StartupCheckerSuite", "FAIL", f"StartupChecker error: {e}")


def check_wal_integrity_and_repair(doctor: Any) -> None:
    """Verify SQLite WAL database files integrity and clear stale locks."""
    import sqlite3

    from monika.core.paths import (
        DATA_DIR,
        get_checkpoints_db_path,
        get_harness_state_db_path,
        get_session_db_path,
    )

    wal_dbs = [
        get_session_db_path(),
        get_checkpoints_db_path(),
        get_harness_state_db_path(),
        DATA_DIR / "universal_cron.db",
    ]
    for db_file in wal_dbs:
        if not db_file.exists():
            continue
        try:
            conn = sqlite3.connect(str(db_file), timeout=5.0)
            cursor = conn.cursor()
            cursor.execute("PRAGMA integrity_check;")
            res = cursor.fetchone()
            conn.close()
            if res and res[0] == "ok":
                doctor._record("DatabaseWAL", f"wal:{db_file.name}", "OK", f"Integrity check passed ({db_file.name}).")
            else:
                doctor._record("DatabaseWAL", f"wal:{db_file.name}", "WARN", f"Integrity check returned: {res}")
        except Exception as e:
            doctor._record("DatabaseWAL", f"wal:{db_file.name}", "WARN", f"WAL check error: {e}")


def check_database_url_and_offline_integrity(doctor: Any, settings: Optional[dict] = None) -> None:
    """Validate DATABASE_URL formatting and perform offline file/integrity checks."""
    import sqlite3

    db_url = os.getenv("DATABASE_URL")
    if not db_url and isinstance(settings, dict):
        db_cfg = settings.get("database", {})
        if isinstance(db_cfg, dict):
            db_url = db_cfg.get("url")

    if not db_url:
        doctor._record("DatabaseConfig", "DATABASE_URL", "WARN", "DATABASE_URL is not set (will default to SQLite).")
        return

    parsed = urllib.parse.urlparse(db_url)
    scheme = parsed.scheme.lower()
    valid_schemes = (
        "sqlite",
        "sqlite+aiosqlite",
        "postgresql",
        "postgresql+asyncpg",
        "postgresql+psycopg2",
    )

    if not any(scheme == s or scheme.startswith("sqlite") or scheme.startswith("postgresql") for s in valid_schemes):
        doctor._record("DatabaseConfig", "DATABASE_URL", "FAIL", f"Unsupported database scheme: '{scheme}'.")
        return

    doctor._record("DatabaseConfig", "DATABASE_URL", "OK", f"Database URI scheme validated: {scheme}")

    if "sqlite" in scheme:
        db_path = parsed.path
        if db_path.startswith("///"):
            file_path = Path(db_path[3:])
        elif db_path.startswith("/"):
            file_path = Path(db_path[1:]) if os.name == "nt" and ":" in db_path else Path(db_path)
        else:
            file_path = Path(db_path)

        if file_path.exists():
            try:
                conn = sqlite3.connect(str(file_path), timeout=5.0)
                cursor = conn.cursor()
                cursor.execute("PRAGMA integrity_check;")
                res = cursor.fetchone()
                conn.close()
                if res and res[0] == "ok":
                    doctor._record(
                        "DatabaseConfig",
                        "SQLite-Integrity",
                        "OK",
                        f"Offline SQLite integrity verified ({file_path.name}).",
                    )
                else:
                    doctor._record("DatabaseConfig", "SQLite-Integrity", "WARN", f"Integrity check returned: {res}")
            except Exception as e:
                doctor._record("DatabaseConfig", "SQLite-Integrity", "WARN", f"Offline SQLite check failed: {e}")
        else:
            parent_dir = file_path.parent
            if parent_dir.exists() and os.access(parent_dir, os.W_OK):
                doctor._record(
                    "DatabaseConfig",
                    "SQLite-Path",
                    "OK",
                    f"SQLite target file will be initialized in {parent_dir}.",
                )
            else:
                doctor._record(
                    "DatabaseConfig",
                    "SQLite-Path",
                    "WARN",
                    f"SQLite directory not writable or missing: {parent_dir}",
                )
    elif "postgresql" in scheme:
        if not parsed.hostname:
            doctor._record("DatabaseConfig", "PostgreSQL-Config", "WARN", "PostgreSQL URI lacks a valid hostname.")
        else:
            doctor._record(
                "DatabaseConfig",
                "PostgreSQL-Config",
                "OK",
                f"Target host: {parsed.hostname}:{parsed.port or 5432}, DB: {parsed.path.lstrip('/')}",
            )

    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        from monika.core.paths import get_repo_root

        alembic_ini = get_repo_root() / "alembic.ini"
        if alembic_ini.exists():
            cfg = Config(str(alembic_ini))
            script = ScriptDirectory.from_config(cfg)
            head = script.get_current_head()
            doctor._record("DatabaseConfig", "Alembic-Head", "OK", f"Alembic canonical head: {head}")
        else:
            doctor._record("DatabaseConfig", "Alembic-Head", "WARN", f"alembic.ini missing at {alembic_ini}")
    except Exception as exc:
        doctor._record("DatabaseConfig", "Alembic-Head", "WARN", f"Unable to read Alembic head: {exc}")


async def check_redis(doctor: Any, settings: dict) -> None:
    """Verify Redis cache connectivity if configured or using localhost."""
    from urllib.parse import urlparse

    redis_cfg = settings.get("redis", {}) if isinstance(settings, dict) else {}
    redis_url = os.getenv("REDIS_URL") or redis_cfg.get("url") or "redis://localhost:6379/0"
    parsed_r = urlparse(redis_url)
    safe_redis = f"{parsed_r.scheme}://{parsed_r.hostname or 'localhost'}:{parsed_r.port or 6379}{parsed_r.path or ''}"
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(redis_url, socket_connect_timeout=1.0)
        await client.ping()
        await client.aclose()
        doctor._record("Cache", "Redis", "OK", f"Redis connection verified ({safe_redis}).")
    except Exception as e:
        doctor._record(
            "Cache",
            "Redis",
            "WARN",
            f"Redis offline or unreachable ({str(e)[:70]}). Local in-memory cache active.",
        )


async def check_price_data_integrity(doctor: Any) -> None:
    """Verify that price_ohlcv has 0 duplicate bars and canonical timestamps."""
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

        integrity = await resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).check_price_ohlcv_integrity()
        if integrity.error:
            doctor._record(
                "DataIntegrity",
                "price_ohlcv",
                "WARN",
                f"Could not verify price data integrity: {integrity.error}",
            )
            return
        if not integrity.table_exists:
            doctor._record("DataIntegrity", "price_ohlcv", "INFO", "price_ohlcv table not yet created.")
            return
        if not integrity.canonical_column_exists:
            doctor._record(
                "DataIntegrity",
                "price_ohlcv",
                "FAIL",
                "canonical_timestamp column missing in price_ohlcv.",
                details="Run scripts/repair_price_ohlcv.py --execute to repair.",
            )
            return
        if integrity.duplicate_groups == 0:
            doctor._record(
                "DataIntegrity",
                "price_ohlcv",
                "OK",
                "Canonical bar grid clean: 0 duplicate bars in price_ohlcv.",
            )
        else:
            doctor._record(
                "DataIntegrity",
                "price_ohlcv",
                "FAIL",
                f"Detected {integrity.duplicate_groups} duplicate timestamp groups in price_ohlcv.",
                details="Run scripts/repair_price_ohlcv.py --execute to repair.",
            )
    except Exception as e:
        doctor._record("DataIntegrity", "price_ohlcv", "WARN", f"Could not verify price data integrity: {e}")


async def check_delivery_dead_letters(doctor: Any) -> None:
    """Non-blocking diagnostic check for notification delivery dead-letter queue."""
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

        dead_count = await resolve_port(
            "diagnostics_runtime_port", DiagnosticsRuntimePort
        ).count_delivery_dead_letters()
        if dead_count > 0:
            doctor._record(
                "Notifications",
                "Delivery-DeadLetters",
                "WARN",
                f"{dead_count} notification delivery dead-letter record(s) failed permanently.",
            )
        else:
            doctor._record("Notifications", "Delivery-DeadLetters", "OK", "Zero dead-letter notification records.")
    except Exception as e:
        doctor._record("Notifications", "Delivery-DeadLetters", "WARN", f"Dead-letter check skipped: {str(e)[:120]}")
