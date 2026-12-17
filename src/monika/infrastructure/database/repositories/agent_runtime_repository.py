# ==============================================================================
# File: infrastructure/database/repositories/agent_runtime_repository.py
# ==============================================================================

"""SQLAlchemy & SQLite WAL implementation of `AgentRuntimeStorePort` (PR R3.5 Slice D4)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import logging
from pathlib import Path
import subprocess
import sys
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional, Sequence

from sqlalchemy import delete, select, text

from monika.core.paths import get_repo_root
from monika.domain.ports.agent_runtime_store_port import DatabaseSchemaInspectionResult
from monika.infrastructure.database import cost_tracker as cost_tracker_mod
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import event_store as event_store_mod
from monika.infrastructure.database import safe_ops as safe_ops_mod
from monika.infrastructure.database.models import (
    Base,
    NewsItem,
    PriceOHLCV,
    SessionStreamIndex,
    SubagentRun,
    SystemConfig,
)
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("Monika.Infrastructure.AgentRuntimeRepository")


class SqlAlchemyAgentRuntimeRepository:
    """Concrete persistence repository backing `AgentRuntimeStorePort`."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            async with db_mod.get_session(read_only=read_only) as session:
                try:
                    yield session
                finally:
                    await safe_ops_mod.safe_expunge_all(session)

        return _scope()

    @asynccontextmanager
    async def open_direct_tx(self) -> AsyncIterator[object]:
        async with db_mod.AsyncSessionLocal() as session:
            yield session

    async def commit_tx(self, tx: object, *, label: str = "agent_runtime") -> None:
        session: Any = tx
        await safe_ops_mod.safe_commit(session, label=label)

    async def ping_database(self) -> None:
        eng = db_mod.get_engine()
        async with eng.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def inspect_database_schema(
        self,
        *,
        critical_tables: Sequence[str],
        fallback_url: str,
        read_only: bool,
        environment: str,
        engine_override: Optional[object] = None,
    ) -> DatabaseSchemaInspectionResult:
        ok = True
        warnings: list[str] = []
        missing_tables_list: list[str] = []
        missing_columns_list: list[str] = []
        has_pgvector: Optional[bool] = None
        verified_table_count = 0

        try:
            eng: Any = engine_override or db_mod.engine or db_mod.get_engine()
            eng_url = getattr(eng, "url", None)
            if eng_url is not None and hasattr(eng_url, "render_as_string"):
                render_fn = getattr(eng_url, "render_as_string")
                rendered = render_fn(hide_password=True)
                eng_url = rendered if isinstance(rendered, (str, bytes)) else None
            elif not isinstance(eng_url, (str, bytes)):
                eng_url = None
            db_url = eng_url or fallback_url
            db_url_str = str(db_url)
            db_type = "SQLite" if "sqlite" in db_url_str.lower() else "PostgreSQL"
            db_display = db_url_str.split("@")[-1] if "@" in db_url_str else "local"

            if "sqlite" in db_url_str.lower() and environment == "live":
                ok = False

            async with eng.connect() as conn:
                await conn.execute(text("SELECT 1"))

                try:
                    if "postgresql" in db_url_str.lower():
                        res_tables = await conn.execute(
                            text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
                        )
                        existing_tables = {row[0] for row in res_tables}
                        missing_tables_list = [t for t in critical_tables if t not in existing_tables]

                        if missing_tables_list and not read_only:
                            logger.warning(
                                f"  [WARN] Missing tables in database: {missing_tables_list}. "
                                "Attempting auto-migration..."
                            )
                            try:
                                repo_root = str(get_repo_root())
                                res_mig = await asyncio.to_thread(
                                    subprocess.run,
                                    [sys.executable, "-m", "alembic", "upgrade", "head"],
                                    cwd=repo_root,
                                    capture_output=True,
                                    text=True,
                                    timeout=60,
                                )
                                if res_mig.returncode == 0:
                                    logger.info("  [OK] Alembic auto-migration completed successfully.")
                                    res_tables_retry = await conn.execute(
                                        text(
                                            "SELECT table_name FROM information_schema.tables "
                                            "WHERE table_schema = 'public'"
                                        )
                                    )
                                    existing_tables = {row[0] for row in res_tables_retry}
                                    missing_tables_list = [t for t in critical_tables if t not in existing_tables]
                                else:
                                    logger.warning(
                                        "  [WARN] Alembic auto-migration returned non-zero: "
                                        f"{res_mig.stderr or res_mig.stdout}"
                                    )
                            except Exception as mig_err:
                                logger.warning(f"  [WARN] Auto-migration execution failed: {mig_err}")

                        if missing_tables_list:
                            ok = False
                        else:
                            res_cols = await conn.execute(
                                text(
                                    "SELECT table_name, column_name FROM information_schema.columns "
                                    "WHERE table_schema = 'public'"
                                )
                            )
                            existing_cols: dict[str, set[str]] = {}
                            for row in res_cols:
                                existing_cols.setdefault(row[0], set()).add(row[1])

                            for table_name in critical_tables:
                                if table_name in Base.metadata.tables:
                                    expected_cols = set(Base.metadata.tables[table_name].columns.keys())
                                    actual_cols = existing_cols.get(table_name, set())
                                    missing_cols = expected_cols - actual_cols
                                    if missing_cols:
                                        msg = (
                                            f"Schema mismatch on table '{table_name}': missing column(s) "
                                            f"{missing_cols}. Please apply migrations via 'alembic upgrade head'."
                                        )
                                        missing_columns_list.append(msg)
                                        warnings.append(msg)

                            if missing_columns_list:
                                ok = False
                            else:
                                verified_table_count = len(critical_tables)

                            try:
                                res_ext = await conn.execute(
                                    text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                                )
                                has_pgvector = bool(res_ext.scalar())
                                if not has_pgvector:
                                    msg = (
                                        "pgvector extension not installed in PostgreSQL. "
                                        "Required for vector semantic memory search."
                                    )
                                    if environment == "live":
                                        ok = False
                                    else:
                                        warnings.append(msg)
                            except Exception as ext_err:
                                logger.debug(f"pgvector check query failed: {ext_err}")
                    else:
                        verified_table_count = len(critical_tables)
                except Exception as schema_err:
                    logger.warning(f"  [WARN] Schema check failed: {schema_err}")
                finally:
                    try:
                        await conn.rollback()
                    except Exception as rb_exc:
                        logger.debug("Agent runtime raw connection rollback skipped: %s", rb_exc)

            return DatabaseSchemaInspectionResult(
                ok=ok,
                connected=True,
                db_type=db_type,
                db_display=db_display,
                warnings=tuple(warnings),
                missing_tables=tuple(missing_tables_list),
                missing_columns=tuple(missing_columns_list),
                has_pgvector=has_pgvector,
                verified_table_count=verified_table_count,
            )
        except Exception as err:
            return DatabaseSchemaInspectionResult(
                ok=False,
                connected=False,
                db_type="Unknown",
                db_display="local",
                warnings=tuple(warnings),
                error=str(err),
            )

    async def get_system_config_value(
        self,
        key: str,
        *,
        tx: Optional[object] = None,
    ) -> Optional[str]:
        if tx is not None:
            session: Any = tx
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
            return str(cfg.value) if cfg and cfg.value is not None else None
        async with db_mod.get_session() as session:
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
            return str(cfg.value) if cfg and cfg.value is not None else None

    async def get_or_init_system_config(
        self,
        *,
        key: str,
        default_value: str,
        commit_label: str = "system_config_init",
    ) -> str:
        async with db_mod.get_session() as cfg_session:
            existing = (
                await cfg_session.execute(select(SystemConfig).where(SystemConfig.key == key))
            ).scalar_one_or_none()
            if not existing or existing.value is None:
                await safe_ops_mod.atomic_upsert_system_config(cfg_session, key=key, value=default_value)
                await safe_ops_mod.safe_commit(cfg_session, label=commit_label)
                return default_value
            return str(existing.value)

    async def upsert_system_config(
        self,
        *,
        key: str,
        value: str,
        commit_label: str = "system_config_upsert",
    ) -> None:
        async with db_mod.get_session() as cfg_session:
            await safe_ops_mod.atomic_upsert_system_config(cfg_session, key=key, value=value)
            await safe_ops_mod.safe_commit(cfg_session, label=commit_label)

    async def delete_system_configs_by_prefix(
        self,
        prefix: str,
        *,
        tx: object,
    ) -> None:
        session: Any = tx
        await session.execute(delete(SystemConfig).where(SystemConfig.key.like(f"{prefix}%")))

    async def list_system_configs_by_prefix(
        self,
        prefix: str,
        *,
        tx: object,
    ) -> list[tuple[str, str]]:
        session: Any = tx
        res = await session.execute(select(SystemConfig).where(SystemConfig.key.like(f"{prefix}%")))
        rows = res.scalars().all()
        out: list[tuple[str, str]] = []
        for row in rows:
            if row and row.key is not None and row.value is not None:
                out.append((str(row.key), str(row.value)))
        return out

    async def delete_system_configs_by_keys(
        self,
        keys: Sequence[str],
        *,
        tx: object,
    ) -> None:
        key_list = [str(k) for k in keys]
        if not key_list:
            return
        session: Any = tx
        await session.execute(delete(SystemConfig).where(SystemConfig.key.in_(key_list)))

    async def update_system_config_values(
        self,
        updates: Mapping[str, str],
        *,
        tx: object,
    ) -> int:
        if not updates:
            return 0
        session: Any = tx
        keys = [str(k) for k in updates]
        res = await session.execute(select(SystemConfig).where(SystemConfig.key.in_(keys)))
        updated = 0
        for row in res.scalars().all():
            if row and row.key in updates:
                row.value = updates[row.key]
                updated += 1
        return updated

    async def check_and_update_budget_status(
        self,
        *,
        tx: object,
        settings: Mapping[str, object],
        bucket: str,
    ) -> dict[str, object]:
        session: Any = tx
        cfg = settings if isinstance(settings, dict) else dict(settings)
        res = await cost_tracker_mod.CostTracker.check_and_update_budget_status(session, cfg, bucket=bucket)
        return dict(res) if isinstance(res, Mapping) else {}

    def verify_order_block_model_available(self) -> tuple[bool, Optional[str]]:
        try:
            from monika.infrastructure.database.models import OrderBlock

            _ = OrderBlock
            return True, None
        except ImportError as exc:
            return False, str(exc)

    async def probe_dxy_data_table(self, *, engine_override: Optional[object] = None) -> None:
        eng: Any = engine_override or db_mod.engine or db_mod.get_engine()
        async with eng.connect() as conn:
            await conn.execute(text("SELECT 1 FROM dxy_data LIMIT 1"))

    async def record_session_stream_index_batch(
        self,
        entries: Sequence[Mapping[str, object]],
    ) -> None:
        if not entries:
            return
        async with db_mod.get_session() as db_sess:
            for item in entries:
                db_sess.add(
                    SessionStreamIndex(
                        session_id=str(item["session_id"]),
                        seq=int(str(item["seq"])),
                        turn_id=str(item["turn_id"]) if item.get("turn_id") is not None else None,
                        byte_offset=int(str(item["byte_offset"])),
                        epoch=int(str(item["epoch"])),
                        kind=str(item["kind"]),
                    )
                )
            await db_sess.commit()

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
        eng = get_sync_engine(db_path, isolated=db_path is not None)
        ensure_tables_sync(eng, ("subagent_runs",))
        factory = create_sync_session_factory(eng)
        try:
            with factory() as sess:
                existing = sess.get(SubagentRun, run_id)
                if existing is None:
                    sess.add(
                        SubagentRun(
                            run_id=run_id,
                            parent_session_id=parent_session_id,
                            role_name=role_name,
                            depth=int(depth),
                            status="running",
                            created_at=now_iso,
                            updated_at=now_iso,
                            result_summary=None,
                            error=None,
                        )
                    )
                else:
                    existing.parent_session_id = parent_session_id
                    existing.role_name = role_name
                    existing.depth = int(depth)
                    existing.status = "running"
                    existing.created_at = now_iso
                    existing.updated_at = now_iso
                    existing.result_summary = None
                    existing.error = None
                sess.commit()
        finally:
            if db_path is not None:
                eng.dispose()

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
        eng = get_sync_engine(db_path, isolated=db_path is not None)
        ensure_tables_sync(eng, ("subagent_runs",))
        factory = create_sync_session_factory(eng)
        try:
            with factory() as sess:
                row = sess.get(SubagentRun, run_id)
                if row is not None:
                    row.status = status
                    row.updated_at = now_iso
                    row.result_summary = result_summary
                    row.error = error
                sess.commit()
        finally:
            if db_path is not None:
                eng.dispose()

    def get_subagent_run(
        self,
        *,
        db_path: Optional[Path],
        run_id: str,
    ) -> Optional[dict[str, object]]:
        eng = get_sync_engine(db_path, isolated=db_path is not None)
        ensure_tables_sync(eng, ("subagent_runs",))
        factory = create_sync_session_factory(eng)
        try:
            with factory() as sess:
                row = sess.get(SubagentRun, run_id)
                if row is None:
                    return None
                return {
                    "run_id": row.run_id,
                    "parent_session_id": row.parent_session_id,
                    "role_name": row.role_name,
                    "depth": int(row.depth),
                    "status": row.status,
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                    "result_summary": row.result_summary,
                    "error": row.error,
                }
        finally:
            if db_path is not None:
                eng.dispose()

    async def get_latest_close_price(
        self,
        *,
        tx: object,
        symbol: str,
        as_of: datetime,
    ) -> Optional[float]:
        session: Any = tx
        last_bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timestamp <= as_of)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last_bar is None or last_bar.close is None:
            return None
        return float(last_bar.close)

    async def emit_trading_event(
        self,
        *,
        tx: object,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str = "system",
    ) -> str:
        session: Any = tx
        return str(
            await event_store_mod.TradingEventStore.emit(
                session=session,
                event_type=event_type,
                payload=dict(payload),
                correlation_id=correlation_id,
            )
        )

    async def has_unscored_news_items(
        self,
        *,
        since: datetime,
        until: datetime,
        tx: object,
    ) -> bool:
        session: Any = tx
        row = (
            await session.execute(
                select(NewsItem.id)
                .where(NewsItem.fetched_at >= since)
                .where(NewsItem.fetched_at <= until)
                .where(NewsItem.impact.is_(None))
                .limit(1)
            )
        ).scalar_one_or_none()
        return row is not None


__all__ = ["SqlAlchemyAgentRuntimeRepository"]
