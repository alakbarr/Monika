from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.domain.market.usd_strength_proxy import compute_usd_strength_proxy
from monika.domain.ports import RiskPortRegistry, register_risk_data_provider_factory


class _FakeRiskDataProvider:
    def __init__(
        self, bars_by_symbol: dict[str, list[dict[str, Any]]], dxy_points: list[tuple[datetime, float]] | None = None
    ):
        self.bars_by_symbol = bars_by_symbol
        self.dxy_points = dxy_points or []
        self.received_as_of: list[datetime | None] = []
        self.received_end_time: list[datetime | None] = []

    async def get_recent_price_bars(
        self,
        symbol: str,
        timeframe: str,
        limit: int,
        session: Any = None,
        as_of: datetime | None = None,
    ) -> list[dict[str, Any]]:
        self.received_as_of.append(as_of)
        return self.bars_by_symbol.get(symbol, [])

    async def get_series_points(
        self,
        symbol: str,
        end_time: datetime | None = None,
        limit: int = 20,
        descending: bool = True,
        series_kind: str = "dxy",
        session: Any = None,
    ) -> list[tuple[datetime, float]]:
        self.received_end_time.append(end_time)
        return self.dxy_points


@pytest.mark.asyncio
async def test_usd_strength_proxy_basket_strengthening_and_as_of_proof() -> None:
    as_of_dt = datetime(2026, 11, 15, 14, 0, 0, tzinfo=timezone.utc)
    # EURUSD down 1.0% (from 1.1000 to 1.0890) -> USD strengthening (+1.0% inverted)
    # GBPUSD down 0.8% (from 1.2500 to 1.2400) -> USD strengthening (+0.8% inverted)
    # USDJPY up 1.5% (from 150.0 to 152.25) -> USD strengthening (+1.5% direct)
    bars_data = {
        "EURUSD": [{"close": 1.1000}, {"close": 1.0890}],
        "GBPUSD": [{"close": 1.2500}, {"close": 1.2400}],
        "USDJPY": [{"close": 150.0}, {"close": 152.25}],
    }
    fake_provider = _FakeRiskDataProvider(bars_data)
    register_risk_data_provider_factory(lambda **kwargs: fake_provider)

    try:
        res = await compute_usd_strength_proxy(session="mock_session", as_of=as_of_dt)
        assert res["method"] == "basket_proxy"
        assert res["direction"] == "strengthening"
        assert res["weighted_usd_change_pct"] > 0
        assert res["basket_weight_coverage"] >= 0.99
        # Proof of look-ahead-free as_of propagation
        assert len(fake_provider.received_as_of) == 3
        for recv in fake_provider.received_as_of:
            assert recv == as_of_dt
    finally:
        RiskPortRegistry.risk_data_provider_factory = None


@pytest.mark.asyncio
async def test_usd_strength_proxy_basket_weakening() -> None:
    # EURUSD up 1.0% -> USD weakening (-1.0% inverted)
    # GBPUSD up 1.0% -> USD weakening (-1.0% inverted)
    # USDJPY down 1.0% -> USD weakening (-1.0% direct)
    bars_data = {
        "EURUSD": [{"close": 1.0000}, {"close": 1.0100}],
        "GBPUSD": [{"close": 1.2000}, {"close": 1.2120}],
        "USDJPY": [{"close": 150.0}, {"close": 148.5}],
    }
    fake_provider = _FakeRiskDataProvider(bars_data)
    register_risk_data_provider_factory(lambda **kwargs: fake_provider)

    try:
        res = await compute_usd_strength_proxy(session="mock_session")
        assert res["method"] == "basket_proxy"
        assert res["direction"] == "weakening"
        assert res["weighted_usd_change_pct"] < 0
    finally:
        RiskPortRegistry.risk_data_provider_factory = None


@pytest.mark.asyncio
async def test_usd_strength_proxy_fallback_to_dxy() -> None:
    as_of_dt = datetime(2026, 11, 15, 14, 0, 0, tzinfo=timezone.utc)
    # Only EURUSD available (coverage = 0.686 < 0.5? No, coverage is 0.686 >= 0.5.
    # To test fallback, provide only USDJPY (coverage = 0.162 < 0.50)
    bars_data = {
        "USDJPY": [{"close": 150.0}, {"close": 151.0}],
    }
    t1 = datetime(2026, 11, 15, 0, 0, 0, tzinfo=timezone.utc)
    t0 = datetime(2026, 11, 14, 0, 0, 0, tzinfo=timezone.utc)
    dxy_points = [(t1, 105.0), (t0, 104.0)]  # descending: recent first
    fake_provider = _FakeRiskDataProvider(bars_data, dxy_points=dxy_points)
    register_risk_data_provider_factory(lambda **kwargs: fake_provider)

    try:
        res = await compute_usd_strength_proxy(session="mock_session", as_of=as_of_dt)
        assert res["method"] == "dxy_daily_fallback"
        assert res["direction"] == "strengthening"
        assert fake_provider.received_end_time == [as_of_dt]
    finally:
        RiskPortRegistry.risk_data_provider_factory = None


@pytest.mark.asyncio
async def test_usd_strength_proxy_no_session() -> None:
    res = await compute_usd_strength_proxy(session=None)
    assert res["method"] == "dxy_daily_fallback_no_session"
    assert res["direction"] == "flat"
    assert res["weighted_usd_change_pct"] == 0.0
