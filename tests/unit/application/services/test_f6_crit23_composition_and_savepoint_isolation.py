"""Regression tests for F6-CRIT-23: composition over inheritance & savepoint isolation."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import AsyncIterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.services.market_structure_service import MarketStructureService
from monika.application.services.technical_indicator_service import TechnicalIndicatorService
from monika.core.primitives.async_session_lock import has_active_tx_context_manager
from monika.domain.indicators.smc.structure_breaks import MarketStructureAnalyzer as DomainMarketStructureAnalyzer
from monika.domain.indicators.technical import TechnicalIndicatorCalculator as DomainTechnicalIndicatorCalculator
from monika.domain.market.market_data_bus import MarketDataBus
from monika.infrastructure.database.models import Base, PriceOHLCV, TechnicalIndicator
from monika.infrastructure.database.repositories.market_structure_repository import (
    SqlAlchemyMarketStructureRepository,
)
from monika.infrastructure.database.repositories.technical_indicator_repository import (
    SqlAlchemyTechnicalIndicatorRepository,
)


def test_services_use_composition_instead_of_domain_inheritance():
    """F6-CRIT-23: Application services MUST compose domain calculators, not inherit from them."""
    assert not issubclass(MarketStructureService, DomainMarketStructureAnalyzer)
    assert not issubclass(TechnicalIndicatorService, DomainTechnicalIndicatorCalculator)


@pytest.mark.asyncio
async def test_market_structure_analyze_all_isolates_failures_via_savepoint(monkeypatch: pytest.MonkeyPatch):
    """F6-CRIT-23: A failure on one symbol/timeframe rolls back only its savepoint; remaining pairs succeed."""
    savepoints_entered: list[int] = []
    rollbacks: list[int] = []

    class _FakeSession:
        @asynccontextmanager
        async def begin_nested(self) -> AsyncIterator[None]:
            savepoints_entered.append(1)
            yield

        async def rollback(self) -> None:
            rollbacks.append(1)

        async def commit(self) -> None:
            return None

    svc = MarketStructureService(
        session=_FakeSession(),
        store=SqlAlchemyMarketStructureRepository(),
    )

    calls: list[tuple[str, str]] = []

    async def _fake_analyze(symbol: str, timeframe: str, force: bool = False) -> dict[str, int]:
        calls.append((symbol, timeframe))
        if symbol == "BADSYM":
            raise RuntimeError("simulated DB constraint error")
        return {
            "swing_points": 3,
            "sr_zones": 2,
            "liquidity_zones": 1,
            "fvg_zones": 1,
            "order_blocks": 1,
            "struct_breaks": 1,
        }

    monkeypatch.setattr(svc, "analyze", _fake_analyze)
    results = await svc.analyze_all(["BADSYM", "EURUSD"], ["H1"])

    assert calls == [("BADSYM", "H1"), ("EURUSD", "H1")]
    assert len(savepoints_entered) == 2
    assert len(rollbacks) == 1
    assert results["BADSYM/H1"]["swing_points"] == 0
    assert results["EURUSD/H1"]["swing_points"] == 3


@pytest.mark.asyncio
async def test_technical_indicator_compute_all_isolates_failures_via_savepoint(monkeypatch: pytest.MonkeyPatch):
    """F6-CRIT-23: compute_all_symbols isolates failing symbols via nested savepoints."""
    savepoints_entered: list[int] = []
    expunges: list[int] = []

    class _FakeSession:
        @asynccontextmanager
        async def begin_nested(self) -> AsyncIterator[None]:
            savepoints_entered.append(1)
            yield

        async def rollback(self) -> None:
            return None

        def expunge_all(self) -> None:
            expunges.append(1)

    svc = TechnicalIndicatorService(
        session=_FakeSession(),
        store=SqlAlchemyTechnicalIndicatorRepository(),
    )

    async def _fake_compute(symbol: str, timeframe: str) -> int:
        if symbol == "BROKEN":
            raise RuntimeError("simulated write failure")
        return 12

    monkeypatch.setattr(svc, "compute_and_save", _fake_compute)
    results = await svc.compute_all_symbols(["BROKEN", "GBPUSD"], ["H4"], force=True)

    assert len(savepoints_entered) == 2
    assert results["BROKEN/H4"] == 0
    assert results["GBPUSD/H4"] == 12
    assert len(expunges) >= 1


@pytest.mark.asyncio
async def test_real_async_session_compute_all_symbols_and_analyze_all_no_closed_tx_error() -> None:
    """Real AsyncSession compute_all_symbols (with OrderFlow) and analyze_all must never fail with closed tx."""
    MarketDataBus.reset()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # Seed 65 FX market-open hourly bars (skip Fri 22:00 - Sun 20:59 UTC weekend filter) so CI never flakes on weekends
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    market_hours: list[datetime] = []
    cursor = now - timedelta(hours=1)
    while len(market_hours) < 65:
        dow, hr = cursor.weekday(), cursor.hour
        if not (dow == 5 or (dow == 6 and hr < 21) or (dow == 4 and hr >= 22)):
            market_hours.append(cursor)
        cursor -= timedelta(hours=1)
    market_hours.reverse()

    async with sm() as seed:
        for i, ts in enumerate(market_hours):
            seed.add(
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H1",
                    timestamp=ts,
                    canonical_timestamp=ts,
                    open=1.08 + i * 0.0001,
                    high=1.082 + i * 0.0001,
                    low=1.078 + i * 0.0001,
                    close=1.081 + i * 0.0001,
                    volume=100.0 + i,
                )
            )
        await seed.commit()

    async with sm() as sess:
        ti_svc = TechnicalIndicatorService(
            session=sess,
            settings={"trading": {"indicators": {"ma_periods": [20, 50]}}},
            store=SqlAlchemyTechnicalIndicatorRepository(),
        )
        # First pair has no data -> 0; second pair saves indicators AND ORDER_FLOW_SNAPSHOT inside same savepoint
        res_ti = await ti_svc.compute_all_symbols(["MISSING", "EURUSD"], ["H1"], force=True)
        assert res_ti["MISSING/H1"] == 0
        assert res_ti["EURUSD/H1"] > 0
        assert has_active_tx_context_manager(sess) is False
        assert sess.in_nested_transaction() is False

        of_rows = (
            (
                await sess.execute(
                    select(TechnicalIndicator).where(
                        TechnicalIndicator.symbol == "EURUSD",
                        TechnicalIndicator.indicator_name == "ORDER_FLOW_SNAPSHOT",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(of_rows) >= 1

        ms_svc = MarketStructureService(
            session=sess,
            store=SqlAlchemyMarketStructureRepository(),
        )
        res_ms = await ms_svc.analyze_all(["MISSING", "EURUSD"], ["H1"])
        assert res_ms["MISSING/H1"]["swing_points"] == 0
        assert sum(res_ms["EURUSD/H1"].values()) >= 0
        assert has_active_tx_context_manager(sess) is False
        assert sess.in_nested_transaction() is False

    await engine.dispose()
    MarketDataBus.reset()
