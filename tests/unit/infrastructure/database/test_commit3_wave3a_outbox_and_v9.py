"""Unit & integration tests for Commit 3 Wave 3A: TradeCloseOutbox migration, port, repo, and Config v9."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AsyncIterator

from alembic import command
from alembic.config import Config
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.config._strategy_profile_catalog import STRATEGY_PROFILES
from monika.core.config.migrations import CURRENT_CONFIG_VERSION, migrate_config, migrate_settings
from monika.domain.ports.learning_outbox_port import (
    TradeCloseOutboxPort,
    build_trade_close_idempotency_key,
)
from monika.infrastructure.database.models import Base, TradeCloseOutbox
from monika.infrastructure.database.repositories.learning_outbox_repository import (
    SqlAlchemyLearningOutboxRepository,
    _normalize_event_type,
    _normalize_status,
)


def test_build_trade_close_idempotency_key_and_normalizers() -> None:
    assert (
        build_trade_close_idempotency_key(is_paper=True, entity_id=42, event_type="final_close", close_seq=0)
        == "paper:42:final_close:0"
    )
    assert (
        build_trade_close_idempotency_key(is_paper=False, entity_id=7, event_type="partial_tp", close_seq=1)
        == "live:7:partial_tp:1"
    )
    with pytest.raises(ValueError, match="entity_id"):
        build_trade_close_idempotency_key(is_paper=True, entity_id=0, event_type="final_close")
    with pytest.raises(ValueError, match="entity_id"):
        build_trade_close_idempotency_key(is_paper=True, entity_id=True, event_type="final_close")
    with pytest.raises(ValueError, match="close_seq"):
        build_trade_close_idempotency_key(is_paper=True, entity_id=1, event_type="final_close", close_seq=-1)
    with pytest.raises(ValueError, match="final_close"):
        build_trade_close_idempotency_key(is_paper=True, entity_id=1, event_type="final_close", close_seq=1)
    with pytest.raises(ValueError, match="partial_tp"):
        build_trade_close_idempotency_key(is_paper=False, entity_id=1, event_type="partial_tp", close_seq=0)

    assert _normalize_event_type("partial_tp") == "partial_tp"
    assert _normalize_event_type("other") == "final_close"
    assert _normalize_status("done") == "done"
    assert _normalize_status("unexpected") == "pending"


def test_config_v9_non_destructive_and_hf9_calibrated_defaults() -> None:
    assert CURRENT_CONFIG_VERSION == 9
    hf9 = STRATEGY_PROFILES["hyper_fortress_9"]
    assert hf9.risk["quant_max_concurrent"] == 24
    assert hf9.risk["ai_council_max_concurrent"] == 4
    assert hf9.risk["quant_daily_new_entry_heat_pct"] == pytest.approx(6.5)
    assert hf9.risk["ai_daily_new_entry_heat_pct"] == pytest.approx(2.0)
    assert hf9.risk["quant_max_daily_trades"] == 30
    assert hf9.risk["ai_max_daily_trades"] == 5
    assert hf9.risk["max_single_trade_risk_pct"] == pytest.approx(1.85)
    assert hf9.risk["ai_council_risk_percent_per_trade"] == pytest.approx(0.90)
    assert hf9.risk["sleeve_vol_parity_multipliers"] == {
        "connors_rsi2_equity": 2.50,
        "index_ibs_pullback": 2.15,
        "metals_donchian_trend": 1.35,
        "london_gold_breakout": 1.35,
        "equity_intraday_gap_fade": 1.05,
        "equity_gap_fade_bear_short": 1.00,
        "fx_yield_carry_jpy": 1.25,
        "crypto_asymmetric_trend": 1.25,
    }

    # Explicit decision_mode="hybrid" MUST NEVER be overwritten by v8 -> v9!
    v8_hybrid = {
        "_config_version": 8,
        "trading": {
            "strategy_profile": "hyper_fortress_9",
            "decision_mode": "hybrid",
            "risk": {"max_concurrent_positions": 28},
        },
        "paper_trading": {},
    }
    m_cfg, modified = migrate_config(v8_hybrid)
    assert modified is True
    assert m_cfg["_config_version"] == 9
    assert m_cfg["trading"]["decision_mode"] == "hybrid"
    assert m_cfg["trading"]["risk"]["quant_max_concurrent"] == 24
    assert m_cfg["trading"]["risk"]["max_single_trade_risk_pct"] == pytest.approx(1.85)
    assert m_cfg["paper_trading"]["enabled"] is True

    # Explicit paper_trading=None also defaults safely to enabled=True
    m_set, notes = migrate_settings({"_config_version": 8, "trading": {"decision_mode": "ai_only"}})
    assert m_set["_config_version"] == 9
    assert m_set["trading"]["decision_mode"] == "ai_only"
    assert m_set["paper_trading"]["enabled"] is True
    assert any("version to 9" in n for n in notes)


@pytest.mark.asyncio
async def test_learning_outbox_repository_full_lifecycle(tmp_path: Path) -> None:
    db_file = tmp_path / "outbox_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    @asynccontextmanager
    async def _open_tx() -> AsyncIterator[AsyncSession]:
        async with session_factory() as sess:
            yield sess

    repo = SqlAlchemyLearningOutboxRepository(tx_opener=_open_tx)
    assert isinstance(repo, TradeCloseOutboxPort)

    t0 = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    key1 = build_trade_close_idempotency_key(is_paper=True, entity_id=101, event_type="final_close")
    key2 = build_trade_close_idempotency_key(is_paper=False, entity_id=202, event_type="partial_tp", close_seq=1)

    # Enqueue standalone + duplicate returns False (SAVEPOINT idempotency)
    assert (
        await repo.enqueue_event(
            idempotency_key=key1,
            event_type="final_close",
            is_paper=True,
            symbol="eurusd",
            payload_json='{"pnl": 10.5}',
            paper_trade_id=101,
            broker_ticket=5001,
            max_attempts=2,
        )
        is True
    )
    assert (
        await repo.enqueue_event(
            idempotency_key=key1,
            event_type="final_close",
            is_paper=True,
            symbol="EURUSD",
            payload_json='{"pnl": 10.5}',
            paper_trade_id=101,
        )
        is False
    )

    # Enqueue inside caller tx + duplicate inside same tx keeps outer tx healthy!
    async with session_factory() as caller_tx:
        assert (
            await repo.enqueue_event(
                idempotency_key=key2,
                event_type="partial_tp",
                is_paper=False,
                symbol="XAUUSD",
                payload_json='{"pnl": 55.0}',
                position_id=202,
                broker_ticket=6002,
                max_attempts=2,
                tx=caller_tx,
            )
            is True
        )
        assert (
            await repo.enqueue_event(
                idempotency_key=key2,
                event_type="partial_tp",
                is_paper=False,
                symbol="XAUUSD",
                payload_json='{"pnl": 55.0}',
                position_id=202,
                tx=caller_tx,
            )
            is False
        )
        await caller_tx.commit()

    counts = await repo.count_by_status()
    assert counts == {"pending": 2}

    # Claim batch -> both claimed; immediate second claim returns []
    batch = await repo.claim_pending_batch(limit=10, lease_seconds=300, now_utc=t0)
    assert len(batch) == 2
    assert batch[0].symbol == "EURUSD" and batch[0].attempts == 1 and batch[0].status == "processing"
    assert batch[1].symbol == "XAUUSD" and batch[1].event_type == "partial_tp" and batch[1].is_paper is False
    assert await repo.claim_pending_batch(limit=10, lease_seconds=300, now_utc=t0 + timedelta(seconds=10)) == []

    # Complete first row
    assert await repo.mark_done(batch[0].id, now_utc=t0 + timedelta(seconds=5)) is True

    # Fail second row once -> pending with retry delay; reclaim after retry delay -> fail again -> dead_letter
    st1 = await repo.mark_failed(batch[1].id, error="transient timeout", retry_delay_seconds=60, now_utc=t0)
    assert st1 == "pending"
    assert await repo.claim_pending_batch(limit=10, now_utc=t0 + timedelta(seconds=30)) == []
    reclaimed = await repo.claim_pending_batch(limit=10, lease_seconds=60, now_utc=t0 + timedelta(seconds=61))
    assert len(reclaimed) == 1 and reclaimed[0].attempts == 2
    st2 = await repo.mark_failed(reclaimed[0].id, error="permanent failure", now_utc=t0 + timedelta(seconds=65))
    assert st2 == "dead_letter"
    assert await repo.mark_failed(999999, error="missing") == "dead_letter"

    # Lease expiry recovery for stuck 'processing' row
    key3 = build_trade_close_idempotency_key(is_paper=True, entity_id=303, event_type="final_close")
    await repo.enqueue_event(
        idempotency_key=key3,
        event_type="final_close",
        is_paper=True,
        symbol="BTCUSD",
        payload_json="{}",
        paper_trade_id=303,
        max_attempts=3,
    )
    c3 = await repo.claim_pending_batch(limit=5, lease_seconds=30, now_utc=t0)
    assert len(c3) == 1 and c3[0].symbol == "BTCUSD"
    c3_expired = await repo.claim_pending_batch(limit=5, lease_seconds=30, now_utc=t0 + timedelta(seconds=31))
    assert len(c3_expired) == 1 and c3_expired[0].attempts == 2
    await repo.mark_done(c3_expired[0].id, now_utc=t0 + timedelta(seconds=35))

    # Prune terminal rows older than 30 days
    async with session_factory() as sess:
        old_ts = t0 - timedelta(days=31)
        await sess.execute(
            sa.update(TradeCloseOutbox).where(TradeCloseOutbox.id == batch[0].id).values(updated_at=old_ts)
        )
        await sess.commit()
    pruned = await repo.prune_terminal(retention_days=30, now_utc=t0)
    assert pruned == 1

    # Simulate concurrent claim contention (conditional UPDATE returns rowcount=0)
    class _ContendedSession:
        def __init__(self) -> None:
            self._calls = 0

        async def execute(self, _stmt: object) -> object:
            self._calls += 1
            if self._calls == 1:
                return type("_R", (), {"scalars": lambda self: type("_S", (), {"all": lambda s: [999]})()})()
            return type("_U", (), {"rowcount": 0})()

        async def commit(self) -> None:
            return None

    @asynccontextmanager
    async def _contended_tx() -> AsyncIterator[_ContendedSession]:
        yield _ContendedSession()

    contended_repo = SqlAlchemyLearningOutboxRepository(tx_opener=_contended_tx)
    assert await contended_repo.claim_pending_batch(limit=5, now_utc=t0) == []

    # Also verify default db_mod session branch when tx_opener is omitted
    from monika.infrastructure.database import db as db_mod

    default_repo = SqlAlchemyLearningOutboxRepository()
    orig_w, orig_r = db_mod.get_write_session, db_mod.get_read_session
    db_mod.get_write_session = _open_tx
    db_mod.get_read_session = _open_tx
    try:
        assert isinstance(await default_repo.count_by_status(), dict)
        assert await default_repo.mark_done(999999, now_utc=t0) is False
    finally:
        db_mod.get_write_session = orig_w
        db_mod.get_read_session = orig_r

    await engine.dispose()


def test_alembic_0013_upgrade_downgrade_idempotent(tmp_path: Path) -> None:
    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    db_path = tmp_path / "alembic_0013.db"
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option(
        "script_location",
        str(repo_root / "src" / "monika" / "infrastructure" / "database" / "migrations"),
    )
    cfg.attributes["sqlalchemy_url"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    cfg.attributes["configure_logger"] = False

    command.upgrade(cfg, "head")
    eng = sa.create_engine(f"sqlite:///{db_path.as_posix()}")
    with eng.connect() as conn:
        assert "trade_close_outbox" in sa.inspect(conn).get_table_names()

    command.downgrade(cfg, "0012_autonomous_orchestration_control_plane")
    with eng.connect() as conn:
        assert "trade_close_outbox" not in sa.inspect(conn).get_table_names()

    command.upgrade(cfg, "0013_trade_close_outbox")
    with eng.connect() as conn:
        assert "trade_close_outbox" in sa.inspect(conn).get_table_names()
    eng.dispose()
