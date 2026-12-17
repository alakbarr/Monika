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
        from monika.core.container import resolve_port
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
    """Execute unified 11-step StartupChecker resolved via composition root."""
    from monika.core.container import invoke_runtime_hook

    StartupChecker = invoke_runtime_hook("get_startup_checker_cls")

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
    """Verify runtime WAL stores integrity via DiagnosticsRuntimePort."""
    from monika.core.container import resolve_port
    from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

    try:
        items = resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).probe_wal_stores_health()
        for item in items:
            doctor._record("DatabaseWAL", item.name, item.status, item.detail)
    except Exception as e:
        doctor._record("DatabaseWAL", "wal:probe", "WARN", f"WAL probe error: {e}")


def check_database_url_and_offline_integrity(doctor: Any, settings: Optional[dict] = None) -> None:
    """Validate DATABASE_URL formatting and perform offline file/integrity checks."""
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

        from monika.core.container import resolve_port
        from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

        chk = resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).probe_offline_sqlite_file(file_path)
        tag = "SQLite-Integrity" if file_path.exists() else "SQLite-Path"
        doctor._record("DatabaseConfig", tag, chk.status, chk.detail)
    else:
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
        from monika.core.paths import get_alembic_migrations_dir, get_repo_root, is_packaged_runtime

        alembic_ini = get_repo_root() / "alembic.ini"
        migrations_dir = get_alembic_migrations_dir()
        if not is_packaged_runtime() and alembic_ini.exists():
            cfg = Config(str(alembic_ini))
        elif migrations_dir.exists():
            cfg = Config()
            cfg.set_main_option("script_location", str(migrations_dir))
        else:
            cfg = None
        if cfg is not None:
            script = ScriptDirectory.from_config(cfg)
            head = script.get_current_head()
            doctor._record("DatabaseConfig", "Alembic-Head", "OK", f"Alembic canonical head: {head}")
        else:
            doctor._record("DatabaseConfig", "Alembic-Head", "WARN", f"Alembic migrations missing at {migrations_dir}")
    except Exception as exc:
        doctor._record("DatabaseConfig", "Alembic-Head", "WARN", f"Unable to read Alembic head: {exc}")


async def check_price_data_integrity(doctor: Any) -> None:
    """Verify that price_ohlcv has 0 duplicate bars and canonical timestamps."""
    try:
        from monika.core.container import resolve_port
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
        from monika.core.container import resolve_port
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
