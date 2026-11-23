"""Regression tests for F6-CRIT-23: composition over inheritance & savepoint isolation."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

import pytest

from monika.application.services.market_structure_service import MarketStructureService
from monika.application.services.technical_indicator_service import TechnicalIndicatorService
from monika.domain.indicators.structure import MarketStructureAnalyzer as DomainMarketStructureAnalyzer
from monika.domain.indicators.technical import TechnicalIndicatorCalculator as DomainTechnicalIndicatorCalculator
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
