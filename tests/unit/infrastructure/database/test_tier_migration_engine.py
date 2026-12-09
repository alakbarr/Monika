"""Tests for S1-C Trial (SQLite) -> Full (PostgreSQL 16) topological migration engine."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.paths import get_tier_marker_path
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import tier_migration_engine as tm_mod
from monika.infrastructure.database.domain_models import (
    Base,
    DecisionReflection,
    MarketChronicle,
    OnboardingState,
    PairedDevice,
    TradingStateLog,
)
from monika.infrastructure.database.tier_migration_engine import (
    SqlAlchemyTierMigrationEngine,
    _coerce_bool,
    _coerce_datetime,
    _coerce_json,
    _coerce_numeric,
    _create_sqlite_snapshot_backup,
    _prepare_postgresql_target,
    _reset_pg_sequence_sql,
    _sqlite_path_from_url,
)


def test_tier_migration_coercion_and_validation_helpers(tmp_path: Path) -> None:
    assert _sqlite_path_from_url("postgresql+asyncpg://u:p@host/db") is None
    assert _sqlite_path_from_url("sqlite+aiosqlite:///:memory:") is None
    assert _sqlite_path_from_url("sqlite://no-triple") is None
    assert _sqlite_path_from_url("sqlite+aiosqlite:///D:/data/monika.db") == Path("D:/data/monika.db")

    # DateTime coercion
    assert _coerce_datetime(None) is None
    assert _coerce_datetime("  ") is None
    dt_naive = datetime(2026, 12, 1, 10, 0, 0)
    assert _coerce_datetime(dt_naive) == datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    assert _coerce_datetime("2026-12-01T10:00:00Z") == datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="Unsupported DateTime"):
        _coerce_datetime(12345)

    # Boolean coercion
    assert _coerce_bool(None) is None
    assert _coerce_bool(True) is True
    assert _coerce_bool(0) is False and _coerce_bool(1) is True
    assert _coerce_bool("true") is True and _coerce_bool("0") is False
    with pytest.raises(ValueError, match="Unsupported Boolean"):
        _coerce_bool("maybe")
    with pytest.raises(ValueError, match="Unsupported Boolean"):
        _coerce_bool(object())

    # JSON coercion
    assert _coerce_json(None) is None
    assert _coerce_json("") is None
    assert _coerce_json({"a": 1}) == {"a": 1}
    assert _coerce_json('{"k": [1, 2]}') == {"k": [1, 2]}
    assert _coerce_json(42) == 42

    # Numeric -> Decimal(str(x)) fail-closed on NaN/Inf
    assert _coerce_numeric(None) is None
    assert _coerce_numeric(Decimal("12.34")) == Decimal("12.34")
    assert _coerce_numeric(0.15) == Decimal("0.15")
    with pytest.raises(ValueError, match="Non-finite"):
        _coerce_numeric(float("nan"))
    with pytest.raises(ValueError, match="Non-finite Decimal"):
        _coerce_numeric(Decimal("Infinity"))
    with pytest.raises(ValueError, match="Invalid Numeric"):
        _coerce_numeric("not-a-num")
    with pytest.raises(ValueError, match="Non-finite Decimal"):
        _coerce_numeric("NaN")

    with pytest.raises(FileNotFoundError):
        _create_sqlite_snapshot_backup(tmp_path / "missing.db")

    pg_sql = _reset_pg_sequence_sql('market"chronicle', "id")
    assert "pg_get_serial_sequence" in str(pg_sql)


@pytest.mark.asyncio
async def test_upgrade_trial_to_full_e2e_parity_dry_run_and_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mhome = tmp_path / "mhome_upg"
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("MONIKA_TIER", "trial")
    (mhome / "config").mkdir(parents=True, exist_ok=True)
    cfg_path = mhome / "config" / "settings.yaml"
    cfg_path.write_text("installation_tier: trial\npaper_trading:\n  enabled: true\n", encoding="utf-8")
    env_path = mhome / ".env"
    env_path.write_text("# trial\n", encoding="utf-8")
    get_tier_marker_path().write_text("trial\n", encoding="utf-8")

    monkeypatch.setattr(tm_mod, "resolve_config_path", lambda: str(cfg_path))
    monkeypatch.setattr(EnvFileManager, "get_active_env_path", staticmethod(lambda: str(env_path)))

    src_db = tmp_path / "trial_src.db"
    dst_db = tmp_path / "full_dst.db"
    src_url = f"sqlite+aiosqlite:///{src_db.as_posix()}"
    dst_url = f"sqlite+aiosqlite:///{dst_db.as_posix()}"
    monkeypatch.setattr(db_mod, "resolve_effective_database_url", lambda: src_url)

    # Seed source Trial DB with schema & representative data (TSVECTOR, Boolean, JSON, DateTime)
    src_eng = create_async_engine(src_url, echo=False)
    async with src_eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with src_eng.begin() as conn:
        now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
        await conn.execute(
            MarketChronicle.__table__.insert(),
            {
                "id": 1,
                "event_date": now,
                "category": "policy_change",
                "headline": "Fed holds rates",
                "narrative": "Neutral tone",
                "currencies_affected": "USD",
                "severity": "high",
                "is_ongoing": True,
                "created_at": now,
                "search_vector": "legacy text",
            },
        )
        await conn.execute(
            DecisionReflection.__table__.insert(),
            {
                "id": 1,
                "symbol": "XAUUSD",
                "decision": "buy",
                "confidence": 0.82,
                "rationale_summary": "Macro breakout",
                "is_paper_whatif": False,
                "is_context_contaminated": False,
                "status": "resolved",
                "created_at": now,
                "search_vector": "old",
            },
        )
        await conn.execute(
            TradingStateLog.__table__.insert(),
            {
                "id": 1,
                "cycle_id": "cyc_1",
                "recorded_at": now,
                "summary_text": "All clear",
                "state_payload": {"equity": 10000.0},
                "search_vector": "old",
            },
        )
        await conn.execute(
            PairedDevice.__table__.insert(),
            {
                "id": "dev_mig_1",
                "device_name": "Pixel 9",
                "platform": "android",
                "token_salt": "a" * 32,
                "token_hash": "b" * 64,
                "created_at": now,
            },
        )
        await conn.execute(
            OnboardingState.__table__.insert(),
            {
                "id": "singleton",
                "installation_tier": "trial",
                "deployment_mode": "local",
                "steps_json": {"ai": True},
                "tour_completed": False,
                "updated_at": now,
            },
        )
    await src_eng.dispose()

    # Real programmatic Alembic upgrade initializes target schema during upgrade_trial_to_full
    engine = SqlAlchemyTierMigrationEngine()

    # Validation guardrails fail closed
    with pytest.raises(ValueError, match="required"):
        await engine.upgrade_trial_to_full(target_database_url="")
    with pytest.raises(ValueError, match="postgresql\\+asyncpg"):
        await engine.upgrade_trial_to_full(target_database_url="mysql://bad/db")
    with pytest.raises(ValueError, match="matches current source"):
        await engine.upgrade_trial_to_full(target_database_url=src_url)
    bad_src_eng = SqlAlchemyTierMigrationEngine(source_url="postgresql+asyncpg://u:p@localhost/db")
    with pytest.raises(ValueError, match="file-backed SQLite"):
        await bad_src_eng.upgrade_trial_to_full(target_database_url=dst_url)

    # 1. dry_run=True migrates 91 tables, verifies parity, does NOT mutate .monika_tier
    dry_res = await engine.upgrade_trial_to_full(target_database_url=dst_url, dry_run=True)
    assert dry_res.upgraded is False
    assert dry_res.tables_migrated == len(Base.metadata.sorted_tables)
    assert dry_res.rows_migrated == 5
    assert Path(dry_res.backup_path).is_file() and len(dry_res.backup_sha256) == 64
    assert get_tier_marker_path().read_text(encoding="utf-8").strip() == "trial"

    # 2. Live run commits parity across all tables and flips .monika_tier + settings.yaml + .env
    real_res = await engine.upgrade_trial_to_full(target_database_url=dst_url, dry_run=False)
    assert real_res.upgraded is True and real_res.rows_migrated == 5
    assert get_tier_marker_path().read_text(encoding="utf-8").strip() == "full"
    assert "installation_tier: full" in cfg_path.read_text(encoding="utf-8")
    assert f"DATABASE_URL={dst_url}" in env_path.read_text(encoding="utf-8")

    # Verify PostgreSQL vector extension helper handles missing pgvector warning gracefully
    class _ErrConn:
        async def execute(self, _stmt: object) -> None:
            raise RuntimeError("pgvector dll missing")

    warns: list[str] = []
    await _prepare_postgresql_target(_ErrConn(), warns)
    assert len(warns) == 1 and "pgvector extension unavailable" in warns[0]

    # Alembic failure aborts cleanly without flipping tier
    monkeypatch.setattr(tm_mod, "run_alembic_upgrade_sync", lambda **_kw: (False, "pg unreachable"))
    with pytest.raises(RuntimeError, match="Alembic upgrade failed"):
        await engine.upgrade_trial_to_full(target_database_url=dst_url)


@pytest.mark.asyncio
async def test_upgrade_postgresql_dialect_paths_and_parity_abort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src_db = tmp_path / "pg_src.db"
    src_url = f"sqlite+aiosqlite:///{src_db.as_posix()}"
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_pg"))
    src_eng = create_async_engine(src_url, echo=False)
    async with src_eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            TradingStateLog.__table__.insert(),
            {
                "id": 1,
                "cycle_id": "cyc_pg",
                "recorded_at": datetime.now(timezone.utc),
                "summary_text": "PG test",
                "state_payload": None,
            },
        )
    await src_eng.dispose()

    executed_sql: list[str] = []

    class _FakeScalarRes:
        def __init__(self, val: object) -> None:
            self._v = val

        def scalar(self) -> object:
            return self._v

    class _FakePgConn:
        def __init__(self, *, parity_mismatch: bool = False) -> None:
            self._mismatch = parity_mismatch

        async def execute(self, stmt: object, _params: object = None) -> _FakeScalarRes:
            sql_txt = str(stmt)
            executed_sql.append(sql_txt)
            if "count(*)" in sql_txt.lower():
                if self._mismatch and "trading_state_logs" in sql_txt.lower():
                    return _FakeScalarRes(0)
                return _FakeScalarRes(1 if "trading_state_logs" in sql_txt.lower() else 0)
            if "setval" in sql_txt.lower() and "market_chronicle" in sql_txt.lower():
                return _FakeScalarRes(None)
            return _FakeScalarRes(1)

        async def rollback(self) -> None:
            return None

    class _Ctx:
        def __init__(self, conn: _FakePgConn) -> None:
            self._c = conn

        async def __aenter__(self) -> _FakePgConn:
            return self._c

        async def __aexit__(self, *_a: object) -> None:
            return None

    class _FakePgEngine:
        dialect = SimpleNamespace(name="postgresql")

        def __init__(self, conn: _FakePgConn) -> None:
            self._c = conn

        def begin(self) -> _Ctx:
            return _Ctx(self._c)

        async def dispose(self) -> None:
            return None

    monkeypatch.setattr(tm_mod, "run_alembic_upgrade_sync", lambda **_kw: (True, "ok"))
    monkeypatch.setattr(
        tm_mod,
        "create_async_engine",
        lambda url, **_kw: (
            create_async_engine(url, echo=False) if url.startswith("sqlite") else _FakePgEngine(_FakePgConn())
        ),
    )

    eng = SqlAlchemyTierMigrationEngine(source_url=src_url)
    res = await eng.upgrade_trial_to_full(
        target_database_url="postgresql+asyncpg://postgres:secret@localhost:5432/monika_trading",
        dry_run=True,
    )
    assert res.tsvectors_recomputed == 3
    assert res.sequences_reset >= 70
    assert any("CREATE EXTENSION IF NOT EXISTS vector" in s for s in executed_sql)
    assert any("to_tsvector" in s for s in executed_sql)
    assert any("setval(pg_get_serial_sequence" in s for s in executed_sql)

    # Row-count parity mismatch aborts fail-closed
    monkeypatch.setattr(
        tm_mod,
        "create_async_engine",
        lambda url, **_kw: (
            create_async_engine(url, echo=False)
            if url.startswith("sqlite")
            else _FakePgEngine(_FakePgConn(parity_mismatch=True))
        ),
    )
    with pytest.raises(RuntimeError, match="Row-count parity mismatch"):
        await eng.upgrade_trial_to_full(
            target_database_url="postgresql+asyncpg://postgres:secret@localhost:5432/monika_trading",
            dry_run=True,
        )
