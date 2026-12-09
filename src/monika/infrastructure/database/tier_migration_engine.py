"""Deterministic Trial (SQLite) to Full (PostgreSQL 16) migration engine (G27, G44)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
from typing import Any, Optional
from urllib.parse import unquote

import sqlalchemy as sa
from sqlalchemy import Boolean, DateTime, JSON, Numeric, Table, select, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import create_async_engine

from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.config.settings import resolve_config_path
from monika.core.paths import atomic_write_text, get_data_dir, get_tier_marker_path
from monika.domain.ports.onboarding_infra_port import TierUpgradeResultDTO
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.alembic_runner import run_alembic_upgrade_sync
from monika.infrastructure.database.domain_models import Base

logger = logging.getLogger("TradingAgent.Database.TierMigration")

_BATCH_SIZE = 500
_TSVECTOR_RECOMPUTE_STATEMENTS: tuple[tuple[str, str], ...] = (
    (
        "market_chronicle",
        "UPDATE market_chronicle SET search_vector = "
        "to_tsvector('english', concat_ws(' ', category, headline, narrative, currencies_affected))",
    ),
    (
        "decision_reflections",
        "UPDATE decision_reflections SET search_vector = "
        "to_tsvector('english', concat_ws(' ', symbol, decision, rationale_summary, exit_reason, "
        "reflection_text, alpha_lesson, specific_lesson))",
    ),
    (
        "trading_state_logs",
        "UPDATE trading_state_logs SET search_vector = to_tsvector('english', coalesce(summary_text, ''))",
    ),
)


def _sqlite_path_from_url(url: str) -> Optional[Path]:
    clean = url.strip()
    if not clean.startswith("sqlite"):
        return None
    if ":///" not in clean:
        return None
    raw_file = clean.split(":///", 1)[1].split("?", 1)[0]
    if raw_file == ":memory:":
        return None
    return Path(unquote(raw_file))


def _create_sqlite_snapshot_backup(source_db_path: Path) -> tuple[Path, str]:
    if not source_db_path.is_file():
        raise FileNotFoundError(f"Source Trial SQLite database not found: {source_db_path}")
    backup_dir = get_data_dir() / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"monika_pre_upgrade_{ts}.db"
    with sqlite3.connect(str(source_db_path)) as src_conn:
        with sqlite3.connect(str(backup_path)) as dst_conn:
            src_conn.backup(dst_conn)
    hasher = hashlib.sha256()
    with backup_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return backup_path, hasher.hexdigest()


def _coerce_datetime(val: Any) -> Optional[datetime]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str):
        clean = val.strip()
        if not clean:
            return None
        parsed = datetime.fromisoformat(clean.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    raise ValueError(f"Unsupported DateTime value: {val!r}")


def _coerce_bool(val: Any) -> Optional[bool]:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return bool(val)
    if isinstance(val, str):
        lowered = val.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off", ""):
            return False
    raise ValueError(f"Unsupported Boolean value: {val!r}")


def _coerce_json(val: Any) -> Any:
    if val is None or isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        clean = val.strip()
        if not clean:
            return None
        return json.loads(clean)
    return val


def _coerce_numeric(val: Any) -> Optional[Decimal]:
    if val is None:
        return None
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError("Non-finite Decimal value")
        return val
    if isinstance(val, float) and not math.isfinite(val):
        raise ValueError("Non-finite float value for Numeric column")
    try:
        dec = Decimal(str(val))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid Numeric value: {val!r}") from exc
    if not dec.is_finite():
        raise ValueError("Non-finite Decimal value")
    return dec


def _coerce_row_for_table(
    table: Table,
    row_mapping: RowMapping,
    *,
    skip_tsvector: bool,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for col in table.columns:
        if skip_tsvector and col.name == "search_vector":
            continue
        raw = row_mapping.get(col.name)
        if isinstance(col.type, DateTime):
            out[col.name] = _coerce_datetime(raw)
        elif isinstance(col.type, Boolean):
            out[col.name] = _coerce_bool(raw)
        elif isinstance(col.type, JSON):
            out[col.name] = _coerce_json(raw)
        elif isinstance(col.type, Numeric):
            out[col.name] = _coerce_numeric(raw)
        else:
            out[col.name] = raw
    return out


def _source_select_order(table: Table) -> Sequence[sa.ColumnElement[Any]]:
    pk_cols = list(table.primary_key.columns)
    return pk_cols if pk_cols else [list(table.columns)[0]]


async def _prepare_postgresql_target(conn: Any, warnings_out: list[str]) -> None:
    try:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
    except Exception as ext_err:
        warnings_out.append(f"pgvector extension unavailable ({ext_err}); continuing without vector extension")


def _reset_pg_sequence_sql(table_name: str, pk_col_name: str) -> sa.TextClause:
    safe_tbl = table_name.replace('"', "")
    safe_pk = pk_col_name.replace('"', "")
    return text(
        f'SELECT setval(pg_get_serial_sequence(:tbl, :pk), COALESCE(MAX("{safe_pk}"), 1), MAX("{safe_pk}") IS NOT NULL) '
        f'FROM "{safe_tbl}"'
    )


class SqlAlchemyTierMigrationEngine:
    """Adapter implementing `TierMigrationPort` for SQLite-to-PostgreSQL upgrades."""

    def __init__(self, *, source_url: Optional[str] = None) -> None:
        self._source_url = source_url

    async def upgrade_trial_to_full(
        self,
        *,
        target_database_url: Optional[str] = None,
        dry_run: bool = False,
    ) -> TierUpgradeResultDTO:
        """Execute 7-step deterministic upgrade from SQLite to PostgreSQL 16 (fail-closed rollback)."""
        source_url = (self._source_url or db_mod.resolve_effective_database_url()).strip()
        target_url = (target_database_url or "").strip()
        if not target_url:
            raise ValueError("Target PostgreSQL DATABASE_URL is required.")
        if not (target_url.startswith("postgresql+asyncpg://") or target_url.startswith("sqlite+aiosqlite:///")):
            raise ValueError(
                "target_database_url must use 'postgresql+asyncpg://' (or 'sqlite+aiosqlite:///' in test)."
            )
        if target_url == source_url:
            raise ValueError("Target database URL matches current source database URL.")

        source_sqlite_path = _sqlite_path_from_url(source_url)
        if source_sqlite_path is None:
            raise ValueError("Current source database must be a file-backed SQLite database to migrate from Trial.")

        backup_path, backup_sha = await asyncio.to_thread(_create_sqlite_snapshot_backup, source_sqlite_path)
        ok_alembic, alembic_msg = await asyncio.to_thread(run_alembic_upgrade_sync, target_url=target_url)
        if not ok_alembic:
            raise RuntimeError(f"Programmatic Alembic upgrade failed on target: {alembic_msg}")

        warnings: list[str] = []
        src_engine = create_async_engine(source_url, echo=False)
        dst_engine = create_async_engine(target_url, echo=False)
        ordered_tables = [t for t in Base.metadata.sorted_tables if t.name != "alembic_version"]
        tables_migrated = 0
        rows_migrated = 0
        sequences_reset = 0
        tsvectors_recomputed = 0

        try:
            is_pg_target = dst_engine.dialect.name == "postgresql"
            async with src_engine.connect() as src_conn:
                async with dst_engine.begin() as dst_conn:
                    if is_pg_target:
                        await _prepare_postgresql_target(dst_conn, warnings)

                    for table in reversed(ordered_tables):
                        await dst_conn.execute(table.delete())

                    for table in ordered_tables:
                        tables_migrated += 1
                        insert_stmt = table.insert()

                        offset = 0
                        order_cols = _source_select_order(table)
                        while True:
                            res = await src_conn.execute(
                                select(table).order_by(*order_cols).limit(_BATCH_SIZE).offset(offset)
                            )
                            batch = res.mappings().all()
                            if not batch:
                                break
                            payload = [_coerce_row_for_table(table, row, skip_tsvector=is_pg_target) for row in batch]
                            await dst_conn.execute(insert_stmt, payload)
                            rows_migrated += len(payload)
                            offset += len(batch)

                    if is_pg_target:
                        for tbl_name, sql_str in _TSVECTOR_RECOMPUTE_STATEMENTS:
                            await dst_conn.execute(text(sql_str))
                            tsvectors_recomputed += 1

                        for table in ordered_tables:
                            pk_cols = list(table.primary_key.columns)
                            if len(pk_cols) == 1 and isinstance(pk_cols[0].type, sa.Integer):
                                seq_res = await dst_conn.execute(
                                    _reset_pg_sequence_sql(table.name, pk_cols[0].name),
                                    {"tbl": table.name, "pk": pk_cols[0].name},
                                )
                                if seq_res.scalar() is not None:
                                    sequences_reset += 1

                    for table in ordered_tables:
                        src_cnt = int(
                            (await src_conn.execute(select(sa.func.count()).select_from(table))).scalar() or 0
                        )
                        dst_cnt = int(
                            (await dst_conn.execute(select(sa.func.count()).select_from(table))).scalar() or 0
                        )
                        if src_cnt != dst_cnt:
                            raise RuntimeError(
                                f"Row-count parity mismatch on table '{table.name}': source={src_cnt}, target={dst_cnt}"
                            )

                    if dry_run:
                        await dst_conn.rollback()
        finally:
            await src_engine.dispose()
            await dst_engine.dispose()

        if not dry_run:
            atomic_write_text(get_tier_marker_path(), "full\n")
            AtomicConfigWriter.update_in_place(resolve_config_path(), {"installation_tier": "full"})
            EnvFileManager.update_env_values(
                {"DATABASE_URL": target_url},
                env_path=EnvFileManager.get_active_env_path(),
                allow_bootstrap_vars=True,
            )
            os.environ["DATABASE_URL"] = target_url
            os.environ["MONIKA_TIER"] = "full"

        return TierUpgradeResultDTO(
            upgraded=not dry_run,
            backup_path=str(backup_path),
            backup_sha256=backup_sha,
            tables_migrated=tables_migrated,
            rows_migrated=rows_migrated,
            sequences_reset=sequences_reset,
            tsvectors_recomputed=tsvectors_recomputed,
            warnings=tuple(warnings),
        )


__all__ = [
    "SqlAlchemyTierMigrationEngine",
]
