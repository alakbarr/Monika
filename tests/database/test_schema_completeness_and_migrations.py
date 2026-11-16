"""
Unit and integration tests for complete database schema synchronization and Alembic migration chain.
Verifies zero gap between SQLAlchemy 2.0 declarative models (42 tables) and database migrations.
"""

import pytest
import os
import glob
import sys
import types
import importlib.util
from typing import Any
from datetime import datetime, timezone, timedelta
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import select

from monika.infrastructure.database.models import (
    Base,
    TradeOutcome,
    AssetAnalysis,
    Position,
    PaperTradeRecord,
    DecisionReflection,
    PrescreenLog,
    CandidateLesson,
)
import monika.application.benchmark.db_models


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
        os.path.join(os.path.dirname(__file__), "../../src/monika/infrastructure/database/migrations/versions"),
        os.path.join(os.path.dirname(__file__), "../../database/migrations/versions"),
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
    assert visited[-1] == "0022_add_strategy_attribution_and_slot_scope", (
        f"Expected head revision to be 0022_add_strategy_attribution_and_slot_scope, got {visited[-1]}"
    )


def test_schema_completeness_all_models():
    """Verify that 100% of all 42 tables and columns in Base.metadata are covered across migrations."""
    _ensure_mock_alembic()
    tables = {}

    class MockBatchOp:
        def __init__(self, table_name):
            self.table_name = table_name

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

        def add_column(self, column):
            tables.setdefault(self.table_name, {})[column.name] = str(column.type)

        def drop_column(self, col_name):
            if self.table_name in tables and col_name in tables[self.table_name]:
                del tables[self.table_name][col_name]

        def alter_column(self, col_name, new_column_name=None, type_=None, **kw):
            if self.table_name in tables and col_name in tables[self.table_name]:
                val = tables[self.table_name].pop(col_name)
                target = new_column_name if new_column_name else col_name
                tables[self.table_name][target] = str(type_) if type_ is not None else val

        def create_foreign_key(self, *a, **kw):
            pass

        def create_unique_constraint(self, *a, **kw):
            pass

        def drop_constraint(self, *a, **kw):
            pass

    class MockOp:
        @staticmethod
        def f(name):
            return name

        @staticmethod
        def get_bind():
            class MockDialect:
                name = "postgresql"

            class MockConn:
                dialect = MockDialect()

                def execute(self, stmt):
                    pass

            return MockConn()

        @staticmethod
        def create_table(table_name, *columns, **kw):
            cols = {}
            for col in columns:
                if isinstance(col, sa.Column):
                    cols[col.name] = str(col.type)
            tables[table_name] = cols

        @staticmethod
        def drop_table(table_name, **kw):
            tables.pop(table_name, None)

        @staticmethod
        def add_column(table_name, column, **kw):
            tables.setdefault(table_name, {})[column.name] = str(column.type)

        @staticmethod
        def drop_column(table_name, col_name, **kw):
            if table_name in tables and col_name in tables[table_name]:
                del tables[table_name][col_name]

        @staticmethod
        def alter_column(table_name, col_name, new_column_name=None, **kw):
            if table_name in tables and col_name in tables[table_name]:
                val = tables[table_name].pop(col_name)
                target = new_column_name if new_column_name else col_name
                tables[table_name][target] = val

        @staticmethod
        def create_index(*a, **kw):
            pass

        @staticmethod
        def drop_index(*a, **kw):
            pass

        @staticmethod
        def create_unique_constraint(*a, **kw):
            pass

        @staticmethod
        def drop_constraint(*a, **kw):
            pass

        @staticmethod
        def create_foreign_key(*a, **kw):
            pass

        @staticmethod
        def batch_alter_table(table_name, **kw):
            return MockBatchOp(table_name)

        @staticmethod
        def execute(sql, **kw):
            if isinstance(sql, str) and "drop table if exists" in sql.lower():
                for part in sql.split():
                    if part.lower() not in ("drop", "table", "if", "exists", "cascade", ";") and not part.endswith(
                        "CASCADE"
                    ):
                        tables.pop(part.replace(";", "").strip(), None)

    candidates = [
        os.path.join(os.path.dirname(__file__), "../../src/monika/infrastructure/database/migrations/versions"),
        os.path.join(os.path.dirname(__file__), "../../database/migrations/versions"),
    ]
    migrations_dir = next((c for c in candidates if os.path.exists(c)), candidates[0])
    migration_files = [f for f in glob.glob(os.path.join(migrations_dir, "*.py")) if not f.endswith("__init__.py")]
    nodes = {}
    for f in migration_files:
        spec = importlib.util.spec_from_file_location("mig_mod_" + os.path.basename(f)[:-3], f)
        assert spec is not None and spec.loader is not None
        mod: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        nodes[mod.revision] = {"down": mod.down_revision, "mod": mod}

    curr = "t1a2b3c4d5e6"
    while curr:
        mod = nodes[curr]["mod"]
        setattr(mod, "op", MockOp)

        def mock_insp(conn):
            class MockInsp:
                def get_table_names(self):
                    return list(tables.keys())

                def get_columns(self, t_name):
                    return [{"name": c} for c in tables.get(t_name, {})]

                def get_indexes(self, t_name):
                    return []

                def get_foreign_keys(self, t_name):
                    return []

                def get_unique_constraints(self, t_name):
                    return []

            return MockInsp()

        sa.inspect = mock_insp
        mod.upgrade()
        next_rev = None
        for rev, data in nodes.items():
            if data["down"] == curr:
                next_rev = rev
                break
        curr = next_rev

    model_tables = Base.metadata.tables
    diff1 = set(model_tables.keys()) - set(tables.keys())
    diff2 = set(tables.keys()) - set(model_tables.keys())
    assert len(tables) == len(model_tables), (
        f"Mismatch table counts: {len(tables)} vs {len(model_tables)}. In models not in mig: {diff1}, In mig not in models: {diff2}"
    )

    for t_name, table in model_tables.items():
        assert t_name in tables, f"Table {t_name} is in models.py but missing in migrations!"
        m_cols = set(table.columns.keys())
        db_cols = set(tables[t_name].keys())
        missing = m_cols - db_cols
        assert not missing, f"Table {t_name} has missing columns in migrations: {missing}"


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

    mig_path = os.path.join(
        os.path.dirname(__file__),
        "../../src/monika/infrastructure/database/migrations/versions/0012_sync_indexes_and_constraints.py",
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

    mig_path = os.path.join(
        os.path.dirname(__file__),
        "../../src/monika/infrastructure/database/migrations/versions/0015_decision_refl_pos_idx.py",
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

    mig_path = os.path.join(
        os.path.dirname(__file__),
        "../../src/monika/infrastructure/database/migrations/versions/0016_dedup_price_ohlcv_indexes.py",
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
