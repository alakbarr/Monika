# ==============================================================================
# File: tests/utils/test_f6_crit30_protocol_fail_closed_and_batch_cds.py
# ==============================================================================

"""Regression tests for F6-CRIT-30: Fail-closed CDS=1.0 and batched GROUP BY temporal queries."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard
from monika.application.protocol.enhanced_cds import (
    compute_spatial_cds,
    compute_task_cds,
    compute_temporal_cds,
)
from monika.application.protocol.ssvp_coordinator import SSVPCoordinator
from monika.infrastructure.database.models import (
    Base,
    FundamentalBrief,
    PriceOHLCV,
    TechnicalIndicator,
    VIXData,
)


@pytest.mark.asyncio
async def test_f6_crit30_cds_fails_closed_on_db_error_and_missing_data() -> None:
    """F6-CRIT-30: Missing bars/timestamps or DB errors must return 1.0 (never 0.0)."""
    broken_session = MagicMock()
    broken_session.execute = AsyncMock(side_effect=RuntimeError("DB connection lost"))

    assert await compute_spatial_cds(broken_session, "EURUSD", {"EUR": "bullish"}) == 1.0
    assert await compute_temporal_cds(broken_session, "EURUSD", is_weekend=False) == 1.0
    assert await compute_task_cds(broken_session, "EURUSD", "buy") == 1.0

    empty_session = MagicMock()
    empty_res = MagicMock()
    empty_res.scalars.return_value.all.return_value = []
    empty_res.scalar_one_or_none.return_value = None
    empty_session.execute = AsyncMock(return_value=empty_res)

    assert await compute_spatial_cds(empty_session, "EURUSD", {"EUR": "bullish"}) == 1.0
    assert await compute_temporal_cds(empty_session, "EURUSD", is_weekend=False) == 1.0

    coord = SSVPCoordinator()
    ok, max_cds, msg = await coord.check_pre_stage2_sync(empty_session, {})
    assert ok is False
    assert max_cds == 1.0
    assert "brief" in msg.lower()


@pytest.mark.asyncio
async def test_f6_crit30_per_symbol_safety_batches_temporal_queries_no_n_plus_1(tmp_path: Path) -> None:
    """F6-CRIT-30: compute_per_symbol_safety uses GROUP BY symbol (<=4 temporal queries for 8 symbols, not 32)."""
    db_file = tmp_path / "f6_crit30.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        symbols = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XTIUSD", "XBRUSD", "BTCUSD"]
        now = datetime.now(timezone.utc)
        async with session_factory() as session:
            session.add(
                FundamentalBrief(
                    generated_at=now - timedelta(hours=1),
                    valid_until=now + timedelta(hours=11),
                    content_markdown="Balanced brief",
                    structured_json='{"currency_bias": {"USD": "neutral"}, "risk_sentiment": "mixed"}',
                    risk_sentiment="mixed",
                )
            )
            session.add(VIXData(date=now - timedelta(days=1), close=17.5))
            for sym in symbols:
                for i in range(6):
                    ts = now - timedelta(hours=(6 - i) * 4)
                    session.add(
                        PriceOHLCV(
                            symbol=sym,
                            timeframe="H4",
                            timestamp=ts,
                            canonical_timestamp=ts,
                            open=1.10,
                            high=1.11,
                            low=1.09,
                            close=1.10,
                            volume=100,
                        )
                    )
                session.add(
                    TechnicalIndicator(
                        symbol=sym,
                        timeframe="H4",
                        timestamp=now - timedelta(hours=1),
                        indicator_name="RSI_14",
                        value_json='{"value": 50.0}',
                    )
                )
            await session.commit()

        sql_statements: list[str] = []

        def _capture_sql(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
            sql_statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _capture_sql)
        try:
            async with session_factory() as session:
                safety = await BriefContaminationGuard.compute_per_symbol_safety(
                    session,
                    {"currency_bias": {"USD": "neutral"}},
                    symbols,
                    {},
                )
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _capture_sql)

        assert set(safety.keys()) == set(symbols)
        temporal_ind_queries = [s for s in sql_statements if "technical_indicators" in s.lower()]
        temporal_brief_queries = [s for s in sql_statements if "fundamental_brief" in s.lower()]
        assert len(temporal_ind_queries) == 1, (
            f"Expected 1 batched GROUP BY indicator query, got {len(temporal_ind_queries)}"
        )
        assert len(temporal_brief_queries) == 1, (
            f"Expected 1 cycle-level brief query, got {len(temporal_brief_queries)}"
        )
    finally:
        await engine.dispose()
