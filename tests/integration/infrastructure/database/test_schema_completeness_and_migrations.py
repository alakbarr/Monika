"""
Unit and integration tests for complete database schema synchronization and Alembic migration chain.
Verifies zero gap between SQLAlchemy 2.0 declarative models (42 tables) and database migrations.
"""

import pytest
import os
import glob
from pathlib import Path
import importlib.util
import warnings
import sqlite3
from typing import Any
from datetime import datetime, timezone, timedelta
from alembic import command
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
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

    # Trace linear chain from consolidated root to latest head
    root_rev = "0001_initial_schema"
    head_rev = "0010_paired_devices_and_node_leases"
    assert len(nodes) == 10, (
        f"Expected 10 migrations (0001 -> ... -> 0010_paired_devices_and_node_leases), found {len(nodes)}: {nodes}"
    )
    assert root_rev in nodes, f"Root revision {root_rev} not found"
    assert head_rev in nodes, f"Head revision {head_rev} not found"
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
    assert visited[0] == "0001_initial_schema", f"Expected root revision to be 0001_initial_schema, got {visited[0]}"
    assert visited[-1] == head_rev, f"Expected head revision to be {head_rev}, got {visited[-1]}"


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
            assert ver is not None and ver[0] == "0010_paired_devices_and_node_leases"

            # Verify 64-bit ticket storage (> 2**32) and PARTIALLY_FILLED partial unique index enforcement
            raw_conn.execute(
                "INSERT INTO orders (id, client_order_id, symbol, order_type, direction, requested_price, "
                "slippage_pips, requested_volume, filled_volume, status, replay_policy, mt5_ticket, "
                "is_paper, source_strategy_id, created_at, updated_at) "
                "VALUES ('ORD_TEST_1', 'CID_TEST_1', 'XAUUSD', 'MARKET', 'BUY', 2600.0, 0.0, 0.1, 0.0, "
                "'PARTIALLY_FILLED', 'never', 5000000001, 1, 'strat_a', '2026-11-19T00:00:00Z', '2026-11-19T00:00:00Z')"
            )
            stored_ticket = raw_conn.execute("SELECT mt5_ticket FROM orders WHERE id = 'ORD_TEST_1'").fetchone()
            assert stored_ticket is not None and stored_ticket[0] == 5000000001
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

    # Full populated downgrade to base and re-upgrade to head with zero SQLAlchemy warnings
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


def _load_migration_module(filename: str) -> Any:
    mig_path = (
        next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / filename
    )
    spec = importlib.util.spec_from_file_location(filename[:-3], str(mig_path))
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_initial_schema_widens_alembic_version_num_on_postgres(tmp_path):
    """Verify consolidated 0001_initial_schema PostgreSQL DDL emission and SQLite idempotency."""
    mod = _load_migration_module("0001_initial_schema.py")
    db_file = tmp_path / "m0001_pg.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod.upgrade()
                mod.upgrade()  # Idempotent second pass
            idx_pos = {idx["name"] for idx in sa.inspect(conn).get_indexes("positions")}
            idx_ord = {idx["name"] for idx in sa.inspect(conn).get_indexes("orders")}
            assert "uq_position_symbol_open" in idx_pos
            assert "uq_orders_symbol_active" in idx_ord

        # Verify PostgreSQL offline SQL emission through real Operations context
        import io
        from sqlalchemy.dialects import postgresql

        pg_buf = io.StringIO()
        pg_ctx = MigrationContext.configure(
            dialect=postgresql.dialect(),
            opts={"as_sql": True, "output_buffer": pg_buf},
        )
        with Operations.context(pg_ctx):
            mod.upgrade()
            mod.downgrade()
        pg_sql = pg_buf.getvalue()
        assert "ALTER TABLE alembic_version" in pg_sql
        assert "TSVECTOR" in pg_sql
        assert "USING gin" in pg_sql
        assert "BIGINT" in pg_sql
        assert "uq_orders_symbol_active" in pg_sql
    finally:
        engine.dispose()


def test_initial_schema_decision_reflections_position_id_index(tmp_path):
    """Verify consolidated 0001_initial_schema creates and drops ix_decision_reflections_position_id idempotently."""
    mod = _load_migration_module("0001_initial_schema.py")
    db_file = tmp_path / "m0001_drefl.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod.upgrade()
                assert "ix_decision_reflections_position_id" in {
                    idx["name"] for idx in sa.inspect(conn).get_indexes("decision_reflections")
                }
                # Idempotent second upgrade
                mod.upgrade()
                assert "ix_decision_reflections_position_id" in {
                    idx["name"] for idx in sa.inspect(conn).get_indexes("decision_reflections")
                }
                mod.downgrade()
                assert "decision_reflections" not in sa.inspect(conn).get_table_names()
                # Idempotent second downgrade
                mod.downgrade()
    finally:
        engine.dispose()


def test_initial_schema_dedup_price_ohlcv_indexes(tmp_path):
    """Verify consolidated 0001_initial_schema uses canonical uq_price_sym_tf_ts without duplicate idx_price_sym_tf_ts."""
    mod = _load_migration_module("0001_initial_schema.py")
    db_file = tmp_path / "m0001_ohlcv.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod.upgrade()
                idx_names = {idx["name"] for idx in sa.inspect(conn).get_indexes("price_ohlcv")}
                uq_names = {uc["name"] for uc in sa.inspect(conn).get_unique_constraints("price_ohlcv")}
                assert "idx_price_sym_tf_ts" not in idx_names
                assert "uq_price_sym_tf_ts" in (idx_names | uq_names)
    finally:
        engine.dispose()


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

        # Multiple manual pending orders on the same symbol+paper -> ALLOWED
        m1 = Order(
            symbol="EURUSD",
            order_type="BUY_LIMIT",
            direction="BUY",
            requested_price=1.0800,
            requested_volume=0.1,
            stop_loss=1.0750,
            take_profit=1.0950,
            is_paper=True,
            decision_source="manual",
        )
        m2 = Order(
            symbol="EURUSD",
            order_type="BUY_LIMIT",
            direction="BUY",
            requested_price=1.0760,
            requested_volume=0.1,
            stop_loss=1.0710,
            take_profit=1.0900,
            is_paper=True,
            decision_source="manual",
        )
        session.add_all([m1, m2])
        await session.commit()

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


def test_0002_scraper_perf_indexes_idempotent(tmp_path):
    """Verify 0002_scraper_perf_indexes upgrade/downgrade/idempotency and offline SQL mode."""
    mod_0001 = _load_migration_module("0001_initial_schema.py")
    mod_0002 = _load_migration_module("0002_scraper_perf_indexes.py")
    db_file = tmp_path / "m0002_idx.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    expected = {
        "news_items": {"idx_news_fetched_at", "idx_news_impact_fetched"},
        "news_digest": {"idx_news_digest_generated_at"},
        "fedwatch_probabilities": {"idx_fedwatch_fetched_at"},
    }
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod_0001.upgrade()
                mod_0002.upgrade()
                mod_0002.upgrade()  # Idempotent repeat call
            insp = sa.inspect(conn)
            for tbl, names in expected.items():
                idx_names = {idx["name"] for idx in insp.get_indexes(tbl)}
                assert names.issubset(idx_names), f"Missing {names - idx_names} on {tbl}"

            with Operations.context(ctx):
                mod_0002.downgrade()
                mod_0002.downgrade()  # Idempotent repeat downgrade
            insp2 = sa.inspect(conn)
            for tbl, names in expected.items():
                idx_names2 = {idx["name"] for idx in insp2.get_indexes(tbl)}
                assert names.isdisjoint(idx_names2), f"Leftover indexes on {tbl}: {names & idx_names2}"
    finally:
        engine.dispose()

    # Offline SQL verification (mock dialect, no live DB inspection)
    import io

    offline_buf = io.StringIO()
    ctx_off = MigrationContext.configure(
        dialect=sa.dialects.sqlite.dialect(),
        opts={"as_sql": True, "output_buffer": offline_buf},
    )
    with Operations.context(ctx_off):
        mod_0002.upgrade()
        mod_0002.downgrade()
    joined = offline_buf.getvalue()
    assert "CREATE INDEX idx_news_fetched_at" in joined
    assert "CREATE INDEX idx_fedwatch_fetched_at" in joined
    assert "DROP INDEX idx_news_digest_generated_at" in joined
