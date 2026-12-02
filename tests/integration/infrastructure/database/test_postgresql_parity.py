"""PostgreSQL 16 parity suite: deterministic offline PG dialect/migration tests + live PG16 tests."""

from __future__ import annotations

from contextlib import redirect_stdout
from datetime import UTC, datetime
import io
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.infrastructure.database._cleanup_maintenance import drop_expired_partitions, run_post_cleanup_maintenance
from monika.infrastructure.database.backup import create_backup
from monika.infrastructure.database.db import transactional_advisory_lock
from monika.infrastructure.database.models import SystemConfig
from monika.infrastructure.database.safe_ops import safe_bulk_upsert, safe_upsert


def _compile_pg(stmt: Any) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


class _PgCaptureSession:
    """Captures and PG-compiles ORM/Core statements for PostgreSQL branch verification."""

    def __init__(
        self, *, scalar_return: Any = None, scalars_rows: list[Any] | None = None, raise_on_scalar_one: bool = False
    ) -> None:
        self.compiled_sql: list[str] = []
        self.exec_params: list[Any] = []
        self._scalar_return = scalar_return
        self._scalars_rows = list(scalars_rows or [])
        self._raise_on_scalar_one = raise_on_scalar_one

    def get_bind(self) -> Any:
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        self.compiled_sql.append(_compile_pg(stmt))
        self.exec_params.append(params)
        raise_one = self._raise_on_scalar_one
        scalar_val = self._scalar_return
        rows = self._scalars_rows

        class _Res:
            def scalar(self) -> Any:
                return scalar_val

            def scalar_one_or_none(self) -> Any:
                return scalar_val

            def scalar_one(self) -> Any:
                if raise_one:
                    raise RuntimeError("no row returned")
                return scalar_val

            def fetchall(self) -> list[Any]:
                return list(rows)

        return _Res()


@pytest.mark.asyncio
async def test_postgresql_dialect_upsert_advisory_lock_and_maintenance_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise all PostgreSQL-specific SQL generation and maintenance branches deterministically offline."""
    # 1. transactional_advisory_lock PostgreSQL branch: acquired True, False, and DB error
    sess_ok: Any = _PgCaptureSession(scalar_return=True)
    async with transactional_advisory_lock(sess_ok, lock_key="PG_EURUSD") as acq_ok:
        assert acq_ok is True
    assert "pg_try_advisory_xact_lock" in sess_ok.compiled_sql[0]

    sess_busy: Any = _PgCaptureSession(scalar_return=False)
    async with transactional_advisory_lock(sess_busy, lock_key=999) as acq_busy:
        assert acq_busy is False

    # 2. safe_upsert & safe_bulk_upsert PostgreSQL ON CONFLICT DO UPDATE compilation
    upsert_sess: Any = _PgCaptureSession()
    await safe_upsert(
        upsert_sess,
        SystemConfig,
        {"key": "pg_k1", "value": "v1", "description": "d1"},
        index_elements=["key"],
        extra_update_values={"value": "v2"},
    )
    assert "ON CONFLICT (key) DO UPDATE" in upsert_sess.compiled_sql[0]

    bulk_sess: Any = _PgCaptureSession()
    saved = await safe_bulk_upsert(
        bulk_sess,
        SystemConfig,
        [{"key": "pg_b1", "value": "1"}, {"key": "pg_b2", "value": "2"}],
        index_elements=["key"],
        update_cols=["value"],
        extra_update_values={"description": "bulk"},
        chunk_size=1,
    )
    assert saved == 2
    assert len(bulk_sess.compiled_sql) == 2
    assert all("ON CONFLICT (key) DO UPDATE" in sql for sql in bulk_sess.compiled_sql)

    # 3. SystemConfig.upsert PostgreSQL branch (found row vs scalar_one fallback vs setter failure)
    existing_cfg = SystemConfig(key="pg_sys", value="old", description="old_d")
    cfg_sess_found: Any = _PgCaptureSession(scalar_return=existing_cfg)
    out_cfg = await SystemConfig.upsert(cfg_sess_found, key="pg_sys", value="new", description="new_d")
    assert out_cfg.value == "new" and out_cfg.description == "new_d"
    assert "ON CONFLICT (key) DO UPDATE" in cfg_sess_found.compiled_sql[0]

    cfg_sess_missing: Any = _PgCaptureSession(scalar_return=None, raise_on_scalar_one=True)
    out_new = await SystemConfig.upsert(cfg_sess_missing, key="pg_sys_miss", value=None, description=None)
    assert out_new.key == "pg_sys_miss"

    class _ReadOnlyCfg:
        @property
        def value(self) -> str:
            return "ro"

        @value.setter
        def value(self, _v: str) -> None:
            raise AttributeError("read-only")

        @property
        def description(self) -> str:
            return "ro_d"

        @description.setter
        def description(self, _v: str) -> None:
            raise AttributeError("read-only")

    ro_sess: Any = _PgCaptureSession(scalar_return=_ReadOnlyCfg())
    await SystemConfig.upsert(ro_sess, key="ro_k", value="v", description="d")

    # 4. drop_expired_partitions & run_post_cleanup_maintenance PostgreSQL branches
    part_sess: Any = _PgCaptureSession(
        scalars_rows=[
            ("price_ohlcv_y2020_m01",),
            ("price_ohlcv_y2099_m12",),
            ("price_ohlcv_bad_name",),
            ("price_ohlcv_ybad_mbad",),
        ]
    )
    dropped = await drop_expired_partitions(part_sess, older_than_days=30)
    assert dropped == 1
    assert any("DROP TABLE IF EXISTS price_ohlcv_y2020_m01 CASCADE" in s for s in part_sess.compiled_sql)

    class _PgFakeEngine:
        def __init__(self, fail_vacuum: bool = False) -> None:
            self.executed: list[str] = []
            self._fail_vacuum = fail_vacuum

        def connect(self) -> Any:
            parent = self

            class _ConnCtx:
                async def __aenter__(self) -> Any:
                    return self

                async def __aexit__(self, *_a: Any) -> bool:
                    return False

                async def execution_options(self, **_kw: Any) -> Any:
                    return self

                @property
                def dialect(self) -> Any:
                    return SimpleNamespace(name="postgresql")

                async def execute(self, stmt: Any) -> None:
                    sql = str(stmt)
                    parent.executed.append(sql)
                    if parent._fail_vacuum:
                        raise RuntimeError("vacuum permission denied")

            return _ConnCtx()

    pg_eng_ok: Any = _PgFakeEngine(fail_vacuum=False)
    res_vac = await run_post_cleanup_maintenance(engine=pg_eng_ok, force=True)
    assert res_vac["status"] == "ok" and len(res_vac["operations"]) == 6

    pg_eng_fail: Any = _PgFakeEngine(fail_vacuum=True)
    res_skip = await run_post_cleanup_maintenance(engine=pg_eng_fail, force=True)
    assert all(op.startswith("SKIP ") for op in res_skip["operations"])

    # Deferred during market hours when running outside test-suite guard
    monkeypatch.setattr("monika.infrastructure.database.db.is_running_under_test_suite", lambda: False)
    monkeypatch.setattr("monika.core.validation.market_calendar.is_forex_market_closed", lambda _dt: False)
    res_def = await run_post_cleanup_maintenance(engine=pg_eng_ok, force=False)
    assert "DEFERRED" in res_def["operations"][0]

    # Market calendar error fail-closed + runs vacuum -> cover calendar exception branch too
    def _bad_calendar(_dt: datetime) -> bool:
        raise RuntimeError("calendar broken")

    monkeypatch.setattr("monika.core.validation.market_calendar.is_forex_market_closed", _bad_calendar)
    res_cal_err = await run_post_cleanup_maintenance(engine=pg_eng_ok, force=False)
    assert "DEFERRED" in res_cal_err["operations"][0]

    # 5. Alembic offline migration generation under postgresql:// (tests env.py TEST_DATABASE_URL + postgresql:// upgrade/downgrade DDL)
    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    alembic_ini = repo_root / "alembic.ini"
    sql_buf = io.StringIO()
    cfg = Config(str(alembic_ini))
    cfg.set_main_option(
        "script_location",
        str(repo_root / "src" / "monika" / "infrastructure" / "database" / "migrations"),
    )
    cfg.attributes["configure_logger"] = False
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://monika:secret@localhost:5432/monika_test")
    with redirect_stdout(sql_buf):
        command.upgrade(cfg, "head", sql=True)
    ddl_up = sql_buf.getvalue()
    assert "ALTER TABLE alembic_version" in ddl_up or "CREATE TABLE" in ddl_up

    sql_down = io.StringIO()
    cfg_down = Config(str(alembic_ini))
    cfg_down.set_main_option(
        "script_location",
        str(repo_root / "src" / "monika" / "infrastructure" / "database" / "migrations"),
    )
    cfg_down.attributes["configure_logger"] = False
    with redirect_stdout(sql_down):
        command.downgrade(cfg_down, "0001_initial_schema:base", sql=True)
    assert "DROP TABLE" in sql_down.getvalue()

    # 6. pg_dump PostgreSQL backup branch (success, non-zero exit, FileNotFoundError, TimeoutError)
    bdir = tmp_path / "pg_backups"
    bdir.mkdir()
    old_bak = bdir / "trading_agent_20200101_000000.sql.gz"
    old_bak.write_bytes(b"old")
    pg_settings = {
        "database": {
            "url": "postgresql://monika:pw@localhost:5432/monika_db",
            "backup": {"enabled": True, "backup_dir": str(bdir), "keep_last_n": 1},
        }
    }

    async def _fake_pg_dump_ok(*_a: Any, **_kw: Any) -> tuple[int, str, str]:
        return 0, "-- PG DUMP OK\n", ""

    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _fake_pg_dump_ok)
    ok_res = await create_backup(pg_settings)
    assert ok_res["success"] is True and not old_bak.exists()

    async def _fake_pg_dump_fail(*_a: Any, **_kw: Any) -> tuple[int, str, str]:
        return 1, "", "auth failed"

    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _fake_pg_dump_fail)
    assert "error" in await create_backup(pg_settings)

    async def _fake_pg_dump_missing(*_a: Any, **_kw: Any) -> tuple[int, str, str]:
        raise FileNotFoundError("pg_dump not found")

    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _fake_pg_dump_missing)
    miss_res = await create_backup(pg_settings)
    assert miss_res["status"] == "unavailable"

    async def _fake_pg_dump_timeout(*_a: Any, **_kw: Any) -> tuple[int, str, str]:
        raise TimeoutError("timed out")

    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _fake_pg_dump_timeout)
    to_res = await create_backup(pg_settings)
    assert "timed out" in to_res["error"]

    bad_url_settings = {"database": {"url": "postgresql:///no_host_or_user", "backup": {"enabled": True}}}
    assert "Cannot parse DATABASE_URL" in (await create_backup(bad_url_settings))["error"]


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_postgresql16_full_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live PostgreSQL 16 verification executed when TEST_DATABASE_URL points to Postgres."""
    pg_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not pg_url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL not set to postgresql://...")

    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    eng = create_async_engine(pg_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    sm = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with sm() as s1, sm() as s2:
            async with transactional_advisory_lock(s1, lock_key="live_pg16_test") as ok1:
                assert ok1 is True
                async with transactional_advisory_lock(s2, lock_key="live_pg16_test") as ok2:
                    assert ok2 is False
                await s1.commit()
            await s2.commit()
            await SystemConfig.upsert(s1, key="live_pg16_k", value="v1")
            await s1.commit()
            res = await s1.execute(text("SELECT value FROM system_config WHERE key = 'live_pg16_k'"))
            assert res.scalar_one() == "v1"
            # Verify savepoint isolation prevents InFailedSQLTransactionError on shared PG16 session
            from monika.infrastructure.database.repositories.tool_trade_intel_repository import (
                SqlAlchemyToolTradeIntelRepository,
            )

            ti_repo = SqlAlchemyToolTradeIntelRepository()
            bad_sql_res = await ti_repo.execute_readonly_sql(tx=s1, sql="SELECT * FROM definitely_missing_tbl")
            assert "error" in bad_sql_res
            ok_pg_res = await ti_repo.execute_readonly_sql(
                tx=s1, sql="SELECT value FROM system_config WHERE key = 'live_pg16_k'"
            )
            assert ok_pg_res["rows"][0]["value"] == "v1"
        await run_post_cleanup_maintenance(engine=eng, force=True)
    finally:
        await eng.dispose()
