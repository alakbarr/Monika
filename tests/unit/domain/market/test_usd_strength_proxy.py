from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock

import pytest

import monika.core.primitives.clock as clock
from monika.domain.market.usd_strength_proxy import _parse_bar_timestamp, compute_usd_strength_proxy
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


@pytest.mark.asyncio
async def test_usd_strength_proxy_ignores_stale_bars_and_falls_back_to_dxy() -> None:
    # Friday 17:15 UTC (market open): 111h-old EURUSD/GBPUSD/USDJPY bars must be rejected -> DXY fallback
    as_of_fri = datetime(2026, 12, 4, 17, 15, 0, tzinfo=timezone.utc)
    stale_iso = (as_of_fri - timedelta(hours=111)).isoformat()
    stale_bars = {
        "EURUSD": [{"time": stale_iso, "close": 1.1000}, {"time": stale_iso, "close": 1.0950}],
        "GBPUSD": [{"time": stale_iso, "close": 1.2500}, {"time": stale_iso, "close": 1.2450}],
        "USDJPY": [{"time": stale_iso, "close": 150.0}, {"time": stale_iso, "close": 151.0}],
    }
    dxy_pts = [
        (datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc), 105.0),
        (datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc), 102.5),
    ]
    fake_provider = _FakeRiskDataProvider(stale_bars, dxy_points=dxy_pts)
    register_risk_data_provider_factory(lambda **kwargs: fake_provider)
    try:
        res = await compute_usd_strength_proxy(session="mock_session", as_of=as_of_fri)
        assert res["method"] == "dxy_daily_fallback"
        assert res["direction"] == "strengthening"

        # Weekend allowance (Saturday): 48h-old bars remain valid -> uses basket_proxy
        as_of_sat = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
        fri_close_naive = datetime(2026, 12, 4, 21, 0, 0)  # naive datetime timestamp branch
        weekend_bars = {
            "EURUSD": [
                {"timestamp": fri_close_naive, "close": 1.1000},
                {"timestamp": fri_close_naive, "close": 1.0890},
            ],
            "GBPUSD": [{"time": "bad-ts", "close": 1.2500}, {"time": "bad-ts", "close": 1.2400}],
            "USDJPY": [
                {"time": datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc), "close": 150.0},
                {"time": datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc), "close": 152.25},
            ],
        }
        fake_provider.bars_by_symbol = weekend_bars
        clock.set_simulated_now(as_of_sat)
        try:
            res_wk = await compute_usd_strength_proxy(session="mock_session", as_of=None)
            assert res_wk["method"] == "basket_proxy"
            assert res_wk["direction"] == "strengthening"
        finally:
            clock.reset_to_system_time()

        # _parse_bar_timestamp naive datetime & invalid string checks
        assert _parse_bar_timestamp({"timestamp": fri_close_naive}) == datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc)
        assert _parse_bar_timestamp({"time": "not-a-date"}) is None
        assert _parse_bar_timestamp({"close": 1.0}) is None
    finally:
        RiskPortRegistry.risk_data_provider_factory = None
