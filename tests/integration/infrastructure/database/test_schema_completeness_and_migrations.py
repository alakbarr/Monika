"""
Unit and integration tests for complete database schema synchronization and Alembic migration chain.
Verifies zero gap between SQLAlchemy 2.0 declarative models (42 tables) and database migrations.
"""

import pytest
import os
import glob
from pathlib import Path
import sys
import types
import importlib.util
import warnings
import sqlite3
from typing import Any
from datetime import datetime, timezone, timedelta
from alembic import command, op as _real_alembic_op  # noqa: F401
from alembic.config import Config
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import select

from monika.infrastructure.database.models import (
    Base,
    Order,
    TradeOutcome,
    AssetAnalysis,
    Position,
    PaperTradeRecord,
    DecisionReflection,
    PrescreenLog,
    CandidateLesson,
)
import monika.infrastructure.database.domain_models.benchmark  # noqa: F401


def _ensure_mock_alembic():
    """Ensure alembic and alembic.op exist in sys.modules to prevent local package shadowing."""
    if "alembic" not in sys.modules or not hasattr(sys.modules["alembic"], "op"):
        mock_alembic = types.ModuleType("alembic")
        mock_op = types.ModuleType("alembic.op")
        setattr(mock_alembic, "op", mock_op)
        mock_ctx = types.ModuleType("alembic.context")
        setattr(mock_alembic, "context", mock_ctx)
        sys.modules["alembic"] = mock_alembic
        sys.modules["alembic.op"] = mock_op
        sys.modules["alembic.context"] = mock_ctx


def test_alembic_migration_chain_continuity():
    """Verify that all migration files in database/migrations/versions form an unbroken chain."""
    candidates = [
        str(
            next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
            / "src"
            / "monika"
            / "infrastructure"
            / "database"
            / "migrations"
            / "versions"
        ),
        str(
            next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
            / "database"
            / "migrations"
            / "versions"
        ),
    ]
    migrations_dir = next((c for c in candidates if os.path.exists(c)), candidates[0])
    migration_files = [f for f in glob.glob(os.path.join(migrations_dir, "*.py")) if not f.endswith("__init__.py")]

    assert len(migration_files) >= 1, f"Expected at least 1 migration file, found {len(migration_files)}"

    nodes = {}
    for f in migration_files:
        spec = importlib.util.spec_from_file_location("mig_mod_" + os.path.basename(f)[:-3], f)
        assert spec is not None and spec.loader is not None
        mod: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        nodes[mod.revision] = {"file": os.path.basename(f), "down": mod.down_revision}

    # Trace from root to head
    root_rev = "t1a2b3c4d5e6"
    assert root_rev in nodes, f"Root revision {root_rev} not found"
    assert nodes[root_rev]["down"] is None, "Root down_revision must be None"

    visited = []
    curr = root_rev
    while curr:
        visited.append(curr)
        next_rev = None
        for rev, data in nodes.items():
            if data["down"] == curr or (isinstance(data["down"], (tuple, list)) and curr in data["down"]):
                next_rev = rev
                break
        curr = next_rev

    assert len(visited) == len(nodes), f"Broken chain! Total nodes: {len(nodes)}, Visited in sequence: {len(visited)}"
    assert visited[0] == "t1a2b3c4d5e6", f"Expected root revision to be t1a2b3c4d5e6, got {visited[0]}"
    assert visited[-1] == "0023_harden_schema_parity_and_64bit_tickets", (
        f"Expected head revision to be 0023_harden_schema_parity_and_64bit_tickets, got {visited[-1]}"
    )


def _make_alembic_config(db_path) -> Config:
    repo_root = str(next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file()))
    cfg = Config(os.path.join(repo_root, "alembic.ini"))
    cfg.set_main_option(
        "script_location",
        os.path.join(repo_root, "src", "monika", "infrastructure", "database", "migrations"),
    )
    cfg.attributes["sqlalchemy_url"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    cfg.attributes["configure_logger"] = False
    return cfg


def test_schema_completeness_all_models(tmp_path):
    """Gate 10: Run real Alembic upgrade head -> schema/index/FK parity -> populated downgrade guard -> base -> head."""
    db_path = tmp_path / "alembic_gate10.db"
    cfg = _make_alembic_config(db_path)

    with warnings.catch_warnings(record=True) as recorded_warnings:
        warnings.simplefilter("always", sa.exc.SAWarning)
        command.upgrade(cfg, "head")

    sa_warnings = [w for w in recorded_warnings if issubclass(w.category, sa.exc.SAWarning)]
    assert not sa_warnings, (
        f"Unexpected SQLAlchemy warnings during upgrade head: {[str(w.message) for w in sa_warnings]}"
    )

    sync_engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        insp = sa.inspect(sync_engine)
        db_tables = set(insp.get_table_names()) - {"alembic_version"}
        model_tables = Base.metadata.tables

        diff1 = set(model_tables.keys()) - db_tables
        diff2 = db_tables - set(model_tables.keys())
        assert not diff1 and not diff2, (
            f"Table mismatch between Base.metadata and Alembic head. In models only: {diff1}, In DB only: {diff2}"
        )

        with sqlite3.connect(db_path) as raw_conn:
            for t_name, table in model_tables.items():
                db_cols = {c["name"] for c in insp.get_columns(t_name)}
                m_cols = set(table.columns.keys())
                missing_cols = m_cols - db_cols
                assert not missing_cols, f"Table {t_name} missing columns after Alembic head: {missing_cols}"

                db_indexes = {
                    row[0]
                    for row in raw_conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ?",
                        (t_name,),
                    ).fetchall()
                    if isinstance(row[0], str)
                }
                m_indexes = {idx.name for idx in table.indexes if idx.name}
                missing_indexes = m_indexes - db_indexes
                assert not missing_indexes, f"Table {t_name} missing indexes after Alembic head: {missing_indexes}"

            fk_errors = raw_conn.execute("PRAGMA foreign_key_check").fetchall()
            assert fk_errors == [], f"PRAGMA foreign_key_check failed: {fk_errors}"

            ver = raw_conn.execute("SELECT version_num FROM alembic_version").fetchone()
            assert ver is not None and ver[0] == "0023_harden_schema_parity_and_64bit_tickets"

            # Verify 64-bit ticket storage (> 2**32) and PARTIALLY_FILLED partial unique index enforcement
            raw_conn.execute(
                "INSERT INTO orders (id, client_order_id, symbol, order_type, direction, requested_price, "
                "slippage_pips, requested_volume, filled_volume, status, replay_policy, mt5_ticket, "
                "is_paper, source_strategy_id, created_at, updated_at) "
                "VALUES ('ORD_TEST_1', 'CID_TEST_1', 'XAUUSD', 'MARKET', 'BUY', 2600.0, 0.0, 0.1, 0.0, "
                "'PARTIALLY_FILLED', 'never', 5000000001, 1, 'strat_a', '2026-11-19T00:00:00Z', '2026-11-19T00:00:00Z')"
            )
            with pytest.raises(sqlite3.IntegrityError):
                raw_conn.execute(
                    "INSERT INTO orders (id, client_order_id, symbol, order_type, direction, requested_price, "
                    "slippage_pips, requested_volume, filled_volume, status, replay_policy, mt5_ticket, "
                    "is_paper, source_strategy_id, created_at, updated_at) "
                    "VALUES ('ORD_TEST_2', 'CID_TEST_2', 'XAUUSD', 'MARKET', 'BUY', 2601.0, 0.0, 0.1, 0.0, "
                    "'PENDING_SUBMIT', 'never', 5000000002, 1, 'strat_a', '2026-11-19T00:00:00Z', '2026-11-19T00:00:00Z')"
                )
            raw_conn.commit()
    finally:
        sync_engine.dispose()

    # 0023 downgrade must fail closed if >32-bit mt5_ticket exists
    with pytest.raises(RuntimeError, match="32-bit"):
        command.downgrade(cfg, "0022_add_strategy_attribution_and_slot_scope")

    # Clear >32-bit ticket row and test full populated downgrade to base and re-upgrade to head
    with sqlite3.connect(db_path) as raw_conn:
        raw_conn.execute("UPDATE orders SET mt5_ticket = 12345 WHERE mt5_ticket = 5000000001")
        raw_conn.commit()

    with warnings.catch_warnings(record=True) as cycle_warnings:
        warnings.simplefilter("always", sa.exc.SAWarning)
        command.downgrade(cfg, "base")
        sync_engine_base = sa.create_engine(f"sqlite:///{db_path.as_posix()}")
        try:
            remaining = set(sa.inspect(sync_engine_base).get_table_names()) - {"alembic_version"}
            assert remaining == set(), f"Tables leaked after downgrade base: {remaining}"
        finally:
            sync_engine_base.dispose()

        command.upgrade(cfg, "head")

    cycle_sa_warnings = [w for w in cycle_warnings if issubclass(w.category, sa.exc.SAWarning)]
    assert not cycle_sa_warnings, (
        f"Unexpected SQLAlchemy warnings during downgrade base / re-upgrade head: {[str(w.message) for w in cycle_sa_warnings]}"
    )


@pytest.mark.asyncio
async def test_trade_outcome_orm_query_execution():
    """Verify that TradeOutcome query with was_debate_modified and decision_source compiles and runs cleanly."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with async_session() as session:
        # Insert a sample TradeOutcome
        to = TradeOutcome(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            exit_price=1.1050,
            pnl_usd=50.0,
            was_profitable=True,
            was_debate_modified=True,
            decision_source="llm_debate",
            opened_at=datetime.now(timezone.utc) - timedelta(hours=2),
            closed_at=datetime.now(timezone.utc) - timedelta(hours=1),
            exit_reason="tp_hit",
        )
        session.add(to)
        await session.commit()

        # Simulate the exact query executed by CycleScheduler._send_daily_report
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        stmt = select(TradeOutcome).where(TradeOutcome.closed_at >= yesterday)
        res = (await session.execute(stmt)).scalars().all()

        assert len(res) == 1
        assert res[0].symbol == "EURUSD"
        assert res[0].was_debate_modified is True
        assert res[0].decision_source == "llm_debate"

    await engine.dispose()


def test_migration_0012_widens_alembic_version_num_on_postgres():
    """Verify migration 0012 widens alembic_version.version_num to String(64) on PostgreSQL for >32-char revision IDs."""
    _ensure_mock_alembic()
    altered_columns = []

    class MockOp0012:
        @staticmethod
        def get_bind():
            class MockDialect:
                name = "postgresql"

            class MockConn:
                dialect = MockDialect()

            return MockConn()

        @staticmethod
        def alter_column(table_name, col_name, **kw):
            altered_columns.append((table_name, col_name, kw.get("type_")))

        @staticmethod
        def drop_index(*a, **kw):
            pass

        @staticmethod
        def create_index(*a, **kw):
            pass

        @staticmethod
        def batch_alter_table(table_name, **kw):
            class _NoopBatch:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    pass

                def create_foreign_key(self, *a, **k):
                    pass

            return _NoopBatch()

    mig_path = str(
        next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0012_sync_indexes_and_constraints.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0012", mig_path)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    setattr(mod, "op", MockOp0012)

    orig_inspect = sa.inspect
    try:

        def mock_insp(conn):
            class MockInsp:
                def get_table_names(self):
                    return ["alembic_version"]

                def get_indexes(self, t_name):
                    return []

                def get_foreign_keys(self, t_name):
                    return []

                def get_unique_constraints(self, t_name):
                    return []

            return MockInsp()

        sa.inspect = mock_insp
        mod.upgrade()
    finally:
        sa.inspect = orig_inspect

    assert len(altered_columns) == 1
    table_name, col_name, col_type = altered_columns[0]
    assert table_name == "alembic_version"
    assert col_name == "version_num"
    assert isinstance(col_type, sa.String)
    assert col_type.length == 64


def test_migration_0015_decision_reflections_position_id_index():
    """Verify migration 0015 idempotently creates and drops ix_decision_reflections_position_id."""
    _ensure_mock_alembic()
    created_indexes: list[tuple[str, str, list[str], bool]] = []
    dropped_indexes: list[tuple[str, str | None]] = []

    class MockOp0015:
        @staticmethod
        def get_bind():
            return object()

        @staticmethod
        def create_index(idx_name, table_name, cols, unique=False, **kw):
            created_indexes.append((idx_name, table_name, list(cols), bool(unique)))

        @staticmethod
        def drop_index(idx_name, table_name=None, **kw):
            dropped_indexes.append((idx_name, table_name))

    mig_path = str(
        next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0015_decision_refl_pos_idx.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0015", mig_path)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    setattr(mod, "op", MockOp0015)

    orig_inspect = sa.inspect
    try:
        current_indexes: list[dict[str, str]] = []

        def mock_insp(conn):
            class MockInsp:
                def get_table_names(self):
                    return ["decision_reflections"]

                def get_indexes(self, t_name):
                    return list(current_indexes)

            return MockInsp()

        sa.inspect = mock_insp
        mod.upgrade()
        assert created_indexes == [
            ("ix_decision_reflections_position_id", "decision_reflections", ["position_id"], False)
        ]

        # Idempotent second upgrade should not recreate existing index
        current_indexes.append({"name": "ix_decision_reflections_position_id"})
        mod.upgrade()
        assert len(created_indexes) == 1

        # Downgrade drops existing index
        mod.downgrade()
        assert dropped_indexes == [("ix_decision_reflections_position_id", "decision_reflections")]

        # Idempotent second downgrade should not drop missing index
        current_indexes.clear()
        mod.downgrade()
        assert len(dropped_indexes) == 1
    finally:
        sa.inspect = orig_inspect


def test_migration_0016_dedup_price_ohlcv_indexes():
    """Verify migration 0016 idempotently drops and recreates idx_price_sym_tf_ts."""
    _ensure_mock_alembic()
    created_indexes: list[tuple[str, str, list[str], bool]] = []
    dropped_indexes: list[tuple[str, str | None]] = []

    class MockOp0016:
        @staticmethod
        def get_bind():
            return object()

        @staticmethod
        def create_index(idx_name, table_name, cols, unique=False, **kw):
            created_indexes.append((idx_name, table_name, list(cols), bool(unique)))

        @staticmethod
        def drop_index(idx_name, table_name=None, **kw):
            dropped_indexes.append((idx_name, table_name))

    mig_path = str(
        next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0016_dedup_price_ohlcv_indexes.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0016", mig_path)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    setattr(mod, "op", MockOp0016)

    orig_inspect = sa.inspect
    try:
        current_indexes: list[dict[str, str]] = [{"name": "idx_price_sym_tf_ts"}, {"name": "uq_price_sym_tf_ts"}]

        def mock_insp(conn):
            class MockInsp:
                def get_table_names(self):
                    return ["price_ohlcv"]

                def get_indexes(self, t_name):
                    return list(current_indexes)

            return MockInsp()

        sa.inspect = mock_insp
        # Upgrade drops the redundant index
        mod.upgrade()
        assert dropped_indexes == [("idx_price_sym_tf_ts", "price_ohlcv")]

        # Idempotent second upgrade should not drop missing index
        current_indexes.pop(0)  # remove idx_price_sym_tf_ts
        mod.upgrade()
        assert len(dropped_indexes) == 1

        # Downgrade recreates missing index
        mod.downgrade()
        assert created_indexes == [("idx_price_sym_tf_ts", "price_ohlcv", ["symbol", "timeframe", "timestamp"], False)]

        # Idempotent second downgrade should not recreate existing index
        current_indexes.append({"name": "idx_price_sym_tf_ts"})
        mod.downgrade()
        assert len(created_indexes) == 1
    finally:
        sa.inspect = orig_inspect


@pytest.mark.asyncio
async def test_multi_strategy_scoped_unique_indexes_on_orders_and_positions():
    """Verify 0022 unique indexes allow different strategies on same symbol+mode while blocking exact duplicates."""
    from sqlalchemy.exc import IntegrityError

    from monika.infrastructure.database.models import Order

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with async_session() as session:
        # Two distinct strategies holding XAUUSD concurrently on same paper mode -> ALLOWED
        p1 = Position(
            symbol="XAUUSD",
            direction="buy",
            volume=0.10,
            entry_price=2600.0,
            sl=2580.0,
            tp=2640.0,
            is_paper=True,
            status="open",
            source_strategy_id="asia_brk_metals",
            decision_source="quant_profile",
        )
        p2 = Position(
            symbol="XAUUSD",
            direction="buy",
            volume=0.10,
            entry_price=2605.0,
            sl=2585.0,
            tp=2705.0,
            is_paper=True,
            status="open",
            source_strategy_id="metals_donchian_trend",
            decision_source="quant_profile",
        )
        session.add_all([p1, p2])
        await session.commit()

        # Two active orders on same symbol+paper with DIFFERENT strategies -> ALLOWED
        o1 = Order(
            symbol="XAUUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=2600.0,
            requested_volume=0.1,
            is_paper=True,
            source_strategy_id="asia_brk_metals",
        )
        o2 = Order(
            symbol="XAUUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=2605.0,
            requested_volume=0.1,
            is_paper=True,
            source_strategy_id="metals_donchian_trend",
        )
        session.add_all([o1, o2])
        await session.commit()

        # Exact duplicate active order (same symbol, same is_paper, same strategy) -> REJECTED
        o_dup = Order(
            symbol="XAUUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=2610.0,
            requested_volume=0.1,
            is_paper=True,
            source_strategy_id="asia_brk_metals",
        )
        session.add(o_dup)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Exact duplicate open position (same symbol, same is_paper, same strategy) -> REJECTED
        p_dup = Position(
            symbol="XAUUSD",
            direction="buy",
            volume=0.10,
            entry_price=2615.0,
            sl=2595.0,
            tp=2655.0,
            is_paper=True,
            status="open",
            source_strategy_id="asia_brk_metals",
        )
        session.add(p_dup)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    await engine.dispose()
