from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from monika.infrastructure.database.cleanup import (
    cleanup_old_data,
    reset_paper_trading_history,
    run_post_cleanup_maintenance,
)
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    DecisionReflection,
    FundamentalBrief,
    MT5Signal,
    NewsClassificationOutcome,
    NewsItem,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
)


class TestCleanup:
    @pytest.mark.asyncio
    async def test_cleanup_old_data_deletes_expired_rows_and_preserves_recent_and_reflections(self, db_session):
        now = datetime(2026, 6, 1, tzinfo=timezone.utc)

        # Seed old & fresh OHLCV across D1/H1/M15
        db_session.add_all(
            [
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="M15",
                    timestamp=now - timedelta(days=10),
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=100,
                ),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="M15",
                    timestamp=now - timedelta(days=2),
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=100,
                ),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="D1",
                    timestamp=now - timedelta(days=100),
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=100,
                ),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="D1",
                    timestamp=now - timedelta(days=260),
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=100,
                ),
            ]
        )

        # AssetAnalysis + linked DecisionReflection (reflection preserved, analysis_id nullified)
        old_analysis = AssetAnalysis(
            symbol="EURUSD",
            decision="buy",
            confidence=0.8,
            rationale="old",
            generated_at=now - timedelta(days=90),
        )
        fresh_analysis = AssetAnalysis(
            symbol="EURUSD",
            decision="wait",
            confidence=0.5,
            rationale="fresh",
            generated_at=now - timedelta(days=5),
        )
        db_session.add_all([old_analysis, fresh_analysis])
        await db_session.flush()

        reflection = DecisionReflection(
            analysis_id=old_analysis.id,
            symbol="EURUSD",
            decision="buy",
            confidence=0.85,
            was_profitable=True,
        )
        old_news = NewsItem(
            source="kitco",
            title="Old gold note",
            summary="Old",
            url="https://example.com/old-gold",
            published_at=now - timedelta(days=45),
        )
        db_session.add_all([reflection, old_news])
        await db_session.flush()
        db_session.add(
            NewsClassificationOutcome(
                news_item_id=old_news.id,
                symbol_checked="XAUUSD",
                classified_impact="LOW",
            )
        )
        db_session.add_all(
            [
                ActivityLog(
                    category="system", actor="system", description="stale log", timestamp=now - timedelta(days=120)
                ),
                ActivityLog(
                    category="system", actor="system", description="recent log", timestamp=now - timedelta(days=5)
                ),
                SystemConfig(key="context_drift_EURUSD_old", value="{}", updated_at=now - timedelta(days=10)),
                SystemConfig(key="trading_paused", value="false", updated_at=now - timedelta(days=120)),
            ]
        )
        await db_session.commit()

        # Even if D1 configured to 30 days, floor 205 days preserves the 100d D1 bar and deletes the 260d bar
        settings = {"data_retention_days": {"ohlcv_d1": 30, "ohlcv_m15": 7, "asset_analysis": 30, "news_items": 30}}
        await cleanup_old_data(db_session, settings=settings, as_of=now)

        remaining_m15 = (
            (await db_session.execute(select(PriceOHLCV).where(PriceOHLCV.timeframe == "M15"))).scalars().all()
        )
        remaining_d1 = (
            (await db_session.execute(select(PriceOHLCV).where(PriceOHLCV.timeframe == "D1"))).scalars().all()
        )
        assert len(remaining_m15) == 1
        assert len(remaining_d1) == 1

        remaining_ana = (await db_session.execute(select(AssetAnalysis))).scalars().all()
        assert [a.rationale for a in remaining_ana] == ["fresh"]

        kept_refl = (await db_session.execute(select(DecisionReflection))).scalars().all()
        assert len(kept_refl) == 1
        assert kept_refl[0].analysis_id is None

        assert (await db_session.execute(select(NewsItem))).scalars().all() == []
        assert (await db_session.execute(select(NewsClassificationOutcome))).scalars().all() == []
        remaining_logs = (await db_session.execute(select(ActivityLog))).scalars().all()
        assert [row.description for row in remaining_logs] == ["recent log"]

        sys_keys = {r.key for r in (await db_session.execute(select(SystemConfig))).scalars().all()}
        assert "context_drift_EURUSD_old" not in sys_keys
        assert "trading_paused" in sys_keys

    @pytest.mark.asyncio
    async def test_cleanup_old_data_rolls_back_on_db_error(self):
        class _FailingSession:
            def __init__(self) -> None:
                self.commits = 0
                self.rollbacks = 0

            async def execute(self, _stmt):
                raise RuntimeError("DB Error")

            async def commit(self) -> None:
                self.commits += 1

            async def rollback(self) -> None:
                self.rollbacks += 1

        broken_session = _FailingSession()
        await cleanup_old_data(broken_session, settings=None, as_of=datetime(2026, 6, 1, tzinfo=timezone.utc))

        assert broken_session.commits == 0
        assert broken_session.rollbacks == 1

    @pytest.mark.asyncio
    async def test_reset_paper_trading_history_clears_tables_and_writes_backup(self, db_session, tmp_path):
        now = datetime(2026, 6, 1, tzinfo=timezone.utc)
        db_session.add(
            PaperTradeRecord(
                analysis_id="analysis-pt-1",
                symbol="EURUSD",
                direction="BUY",
                entry_price=1.0850,
                stop_loss=1.0800,
                take_profit=1.0950,
                opened_at=now,
                detection_method="smc",
                risk_pct=1.0,
                status="OPEN",
            )
        )
        db_session.add(
            Position(
                order_id=1,
                is_paper=True,
                analysis_id="analysis-pos-2",
                mt5_ticket=123456,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.0850,
                sl=1.0800,
                tp=1.0950,
                opened_at=now,
                status="open",
            )
        )
        db_session.add(
            MT5Signal(
                asset_analysis_id="analysis-pt-1",
                mt5_ticket=123456,
                symbol="EURUSD",
                action="BUY",
                status="EXECUTED",
                created_at=now,
                executed_at=now,
            )
        )
        await db_session.commit()

        res = await reset_paper_trading_history(
            session=db_session,
            create_backup=True,
            backup_dir=str(tmp_path),
            unlock_all=True,
        )

        assert res["status"] == "success"
        assert res["paper_trades_deleted"] == 1
        assert res["positions_deleted"] == 1
        assert res["signals_deleted"] == 1
        backup_path = Path(res["backup_file"])
        assert backup_path.is_file() and backup_path.stat().st_size > 0
        assert (await db_session.execute(select(PaperTradeRecord))).scalars().all() == []
        assert (await db_session.execute(select(Position))).scalars().all() == []
        assert (await db_session.execute(select(MT5Signal))).scalars().all() == []

    @pytest.mark.asyncio
    async def test_reset_paper_trading_history_rollback_on_failure(self):
        broken_session = AsyncMock()
        broken_session.execute = AsyncMock(side_effect=RuntimeError("DB Connection Lost"))
        broken_session.rollback = AsyncMock()
        broken_session.commit = AsyncMock()

        with pytest.raises(RuntimeError, match="DB Connection Lost"):
            await reset_paper_trading_history(
                session=broken_session,
                create_backup=False,
                unlock_all=True,
            )

        broken_session.commit.assert_not_awaited()
        broken_session.rollback.assert_awaited_once()


class TestPostCleanupMaintenance:
    @pytest.mark.asyncio
    async def test_run_post_cleanup_maintenance_sqlite_real_engine(self, tmp_path):
        db_file = tmp_path / "maint.db"
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.text("CREATE TABLE IF NOT EXISTS probe (id INTEGER PRIMARY KEY)"))
            res = await run_post_cleanup_maintenance(engine=engine)
            assert res["status"] == "ok"
            assert "PRAGMA wal_checkpoint(TRUNCATE)" in res["operations"]
            assert "PRAGMA optimize" in res["operations"]
            assert "PRAGMA shrink_memory" in res["operations"]
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_run_post_cleanup_maintenance_postgres_sql_statements(self):
        executed_sql: list[str] = []

        class _FakeAutocommitConn:
            async def execute(self, stmt):
                executed_sql.append(str(stmt))

        class _FakeDialect:
            name = "postgresql"

        class _FakeConn:
            dialect = _FakeDialect()

            async def execution_options(self, **kwargs):
                assert kwargs.get("isolation_level") == "AUTOCOMMIT"
                return _FakeAutocommitConn()

        class _FakeConnectCtx:
            async def __aenter__(self):
                return _FakeConn()

            async def __aexit__(self, *args):
                return None

        fake_engine = MagicMock()
        fake_engine.connect.return_value = _FakeConnectCtx()

        res = await run_post_cleanup_maintenance(engine=fake_engine)
        assert res["status"] == "ok"
        assert len(executed_sql) == 6
        assert any("VACUUM (ANALYZE) technical_indicators" in s for s in executed_sql)
