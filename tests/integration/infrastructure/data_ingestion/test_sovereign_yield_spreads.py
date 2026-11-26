# ==============================================================================
# File: tests/data_sources/test_sovereign_yield_spreads.py
# ==============================================================================

"""Unit tests for SovereignYieldSpreads and macro carry differential calculations."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from monika.infrastructure.data_ingestion.sources.sovereign_yield_spreads import SovereignYieldSpreads
from monika.infrastructure.database.models import BondYieldData


def test_yield_tickers_isolated_to_valid_us_index():
    """Verify YIELD_TICKERS does not contain non-existent/delisted foreign bond tickers."""
    tickers = SovereignYieldSpreads.YIELD_TICKERS
    assert "US_10Y" in tickers
    assert tickers["US_10Y"] == "^TNX"
    # Foreign tickers must not exist in Yahoo Finance map to prevent HTTP 404 pollution
    assert "GERMANY_10Y" not in tickers
    assert "JAPAN_10Y" not in tickers
    assert "UK_10Y" not in tickers
    assert "AUSTRALIA_10Y" not in tickers


@pytest.mark.asyncio
async def test_sovereign_yield_spreads_async_calculation(db_session):
    """Verify get_spreads calculates correct differentials using DB-backed foreign yields."""
    # Seed verified sovereign yields
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc)
    db_session.add(BondYieldData(country_tenor="DE_10Y", date=today, yield_percent=2.50))
    db_session.add(BondYieldData(country_tenor="JP_10Y", date=today, yield_percent=0.90))
    db_session.add(BondYieldData(country_tenor="UK_10Y", date=today, yield_percent=4.10))
    db_session.add(BondYieldData(country_tenor="AU_10Y", date=today, yield_percent=3.80))
    await db_session.commit()

    yahoo_payload = {"chart": {"result": [{"meta": {"regularMarketPrice": 4.50, "chartPreviousClose": 4.40}}]}}
    with patch(
        "monika.infrastructure.data_ingestion.sources.sovereign_yield_spreads.fetch_with_retry",
        new_callable=AsyncMock,
        return_value=yahoo_payload,
    ) as mock_yahoo:
        res = await SovereignYieldSpreads.get_spreads(session=db_session)

        # Ensure Yahoo API is called ONLY once (for US 10Y ^TNX), not for foreign tickers
        assert mock_yahoo.call_count == 1
        assert "%5ETNX" in mock_yahoo.call_args[0][0] or "^TNX" in mock_yahoo.call_args[0][0]

        assert res["us_10y_yield"] == 4.50
        spreads = res["spreads"]
        assert "EURUSD" in spreads
        assert "USDJPY" in spreads
        assert "GBPUSD" in spreads
        assert "AUDUSD" in spreads

        # EURUSD: (4.50 - 2.50) * 100 = 200.0 bps
        assert spreads["EURUSD"]["us_yield"] == 4.50
        assert spreads["EURUSD"]["foreign_yield"] == 2.50
        assert spreads["EURUSD"]["spread_bps"] == 200.0


@pytest.mark.asyncio
async def test_sovereign_yield_spreads_fail_closed():
    """Verify fail-closed behavior when US 10Y is unavailable."""
    empty_res = MagicMock()
    empty_res.scalars.return_value.all.return_value = []
    empty_sess = AsyncMock()
    empty_sess.execute = AsyncMock(return_value=empty_res)

    class _EmptySessCtx:
        async def __aenter__(self):
            return empty_sess

        async def __aexit__(self, *_args):
            return False

    with (
        patch(
            "monika.infrastructure.data_ingestion.sources.sovereign_yield_spreads.fetch_with_retry",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "monika.infrastructure.database.db.get_session",
            return_value=_EmptySessCtx(),
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher.fetch",
            new_callable=AsyncMock,
            return_value={},
        ),
    ):
        res = await SovereignYieldSpreads.get_spreads()
        assert res["status"] == "error"
        assert res["us_10y_yield"] is None
        assert res["spreads"] == {}


@pytest.mark.asyncio
async def test_db_fallback_on_demand_fetch_on_cold_start():
    """Verify _fetch_db_fallback invokes BondYieldFetcher when database has no records."""
    mock_session = AsyncMock()
    mock_empty_res = MagicMock()
    mock_empty_res.scalars.return_value.all.return_value = []

    mock_populated_res = MagicMock()
    mock_populated_res.scalars.return_value.all.return_value = [3.20, 3.15]

    # Return empty first, then populated after fetch
    mock_session.execute.side_effect = [mock_empty_res, mock_populated_res]

    with patch(
        "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher.fetch",
        new_callable=AsyncMock,
        return_value={"DE_10Y": 1},
    ) as mock_fetch:
        result = await SovereignYieldSpreads._fetch_db_fallback("GERMANY_10Y", session=mock_session)

        assert mock_fetch.called
        assert result == (3.20, 3.15)


def test_get_spreads_sync_delegation():
    """Verify get_spreads_sync handles execution safely without KeyError."""
    with patch.object(
        SovereignYieldSpreads,
        "get_spreads",
        new_callable=AsyncMock,
        return_value={"us_10y_yield": 4.50, "spreads": {"EURUSD": {"spread_bps": 200.0}}},
    ):
        res = SovereignYieldSpreads.get_spreads_sync()
        assert res["us_10y_yield"] == 4.50
        assert "EURUSD" in res["spreads"]


@pytest.mark.asyncio
async def test_get_spreads_sync_fails_closed_inside_active_loop():
    """Verify calling sync wrapper inside an active event loop fails closed without blocking I/O."""
    res = SovereignYieldSpreads.get_spreads_sync()
    assert res["status"] == "error"
    assert res["us_10y_yield"] is None
    assert "active event loop" in res["error"]


def test_extract_yahoo_price_and_prev_close_prefers_true_1d_close():
    """Verify helper extracts true 1-day prev_close instead of 5-day chartPreviousClose and fails closed on invalid input."""
    from monika.infrastructure.data_ingestion.sources.gold_physical_radar import GoldPhysicalRadar
    from monika.infrastructure.data_ingestion.sources.sovereign_yield_spreads import (
        _finite_pos_float,
        extract_yahoo_price_and_prev_close,
    )

    assert _finite_pos_float("not_a_number") is None
    assert _finite_pos_float(True) is None
    assert _finite_pos_float(0.0) is None
    assert _finite_pos_float(float("nan")) is None
    assert extract_yahoo_price_and_prev_close({"meta": "invalid"}) is None
    assert extract_yahoo_price_and_prev_close({"meta": {"regularMarketPrice": 0.0}}) is None

    # Prefer explicit meta.previousClose when valid
    assert extract_yahoo_price_and_prev_close(
        {"meta": {"regularMarketPrice": 4.45, "previousClose": 4.42, "chartPreviousClose": 4.10}}
    ) == (4.45, 4.42)

    # Otherwise extract true 1-day close[-2] from indicators.quote[0].close (ignoring 5d chartPreviousClose)
    assert extract_yahoo_price_and_prev_close(
        {
            "meta": {"regularMarketPrice": 252.0, "chartPreviousClose": 240.0},
            "indicators": {"quote": [{"close": [240.0, None, 248.0, 250.0, 252.0]}]},
        }
    ) == (252.0, 250.0)

    # Single valid close in indicators falls back to chartPreviousClose
    assert extract_yahoo_price_and_prev_close(
        {
            "meta": {"regularMarketPrice": 252.0, "chartPreviousClose": 249.0},
            "indicators": {"quote": [{"close": [None, 252.0]}]},
        }
    ) == (252.0, 249.0)

    # GoldPhysicalRadar fails closed when regularMarketPrice is 0.0 / invalid
    import json
    from types import SimpleNamespace

    class _ZeroGldClient:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def get(self, *_a, **_k):
            body = json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 0.0}}]}}).encode("utf-8")
            return SimpleNamespace(status_code=200, content=body)

    with patch(
        "monika.infrastructure.data_ingestion.sources.gold_physical_radar.httpx.Client", return_value=_ZeroGldClient()
    ):
        snap = GoldPhysicalRadar.fetch_radar_sync()
        assert snap.is_available is False
