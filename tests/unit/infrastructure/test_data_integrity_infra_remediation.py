from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.brokers.mt5.primitives import (
    _copy_rates_from_pos,
    _rates_lag_behind_tick,
    _tf_period_seconds,
)
from monika.infrastructure.data_ingestion.sources.cftc_cot import CFTCCOTFetcher
from monika.infrastructure.data_ingestion.sources.eia_oil_inventory import EIAInventoryFetcher
from monika.infrastructure.data_ingestion.sources.fed_liquidity_h41_fetcher import FedLiquidityH41Fetcher
from monika.infrastructure.data_ingestion.sources.market_stress_auction_fetcher import (
    MarketStressAuctionFetcher,
    _parse_fred_obs_date,
    _parse_fred_series,
)
from monika.infrastructure.database.repositories.analysis_data_repository import (
    SqlAlchemyAnalysisDataRepository,
)
from tests.conftest import create_mock_async_session


class _FakeResp:
    def __init__(self, status: int, payload: object):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **kwargs):
        return self._payload


class _FakeHttpClient:
    def __init__(self, handler):
        self._handler = handler

    def get(self, url, **kwargs):
        return self._handler(url)


@pytest.mark.asyncio
async def test_analysis_repo_filters_null_canonical_and_deduplicates():
    t1 = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 11, 27, 11, 0, tzinfo=timezone.utc)
    rows_mixed = [
        SimpleNamespace(timestamp=t2, canonical_timestamp=t2, open=1.0, high=1.1, low=0.9, close=1.05, volume=10),
        SimpleNamespace(timestamp=t2, canonical_timestamp=t2, open=1.0, high=1.1, low=0.9, close=1.06, volume=11),
        SimpleNamespace(timestamp=t2, canonical_timestamp=None, open=9.0, high=9.1, low=8.9, close=9.05, volume=1),
        SimpleNamespace(timestamp=t1, canonical_timestamp=t1, open=1.0, high=1.1, low=0.9, close=1.02, volume=12),
    ]
    sess = create_mock_async_session()
    sess.execute.return_value.scalars.return_value.all.return_value = rows_mixed

    repo = SqlAlchemyAnalysisDataRepository(sess)
    bars = await repo.get_ohlcv_bars("EURUSD", "H1", limit=10)
    assert len(bars) == 2
    assert [b["close"] for b in bars] == [1.02, 1.05]

    # Legacy rows where both canonical_timestamp and timestamp are None remain pass-through
    rows_none = [
        SimpleNamespace(timestamp=None, canonical_timestamp=None, open=2.0, high=2.1, low=1.9, close=2.05, volume=5)
    ]
    sess.execute.return_value.scalars.return_value.all.return_value = rows_none
    bars_none = await repo.get_ohlcv_bars("EURUSD", "H1", limit=5)
    assert len(bars_none) == 1
    assert bars_none[0]["close"] == 2.05


@pytest.mark.asyncio
async def test_fed_liquidity_skips_empty_value_observations():
    sess = create_mock_async_session()
    sess.execute.return_value.scalar_one_or_none.return_value = None

    def _handler(url: str):
        if "WALCL" in url:
            return _FakeResp(
                200,
                {"observations": [{"date": "2026-11-27", "value": ""}, {"date": "2026-11-27", "value": "6732040"}]},
            )
        if "WTREGEN" in url:
            return _FakeResp(200, {"observations": [{"date": "2026-11-27", "value": "902040"}]})
        return _FakeResp(200, {"observations": [{"date": "2026-11-27", "value": "0.35"}]})

    fake_factory = MagicMock()
    fake_factory.get_public_session = AsyncMock(return_value=_FakeHttpClient(_handler))

    fetcher = FedLiquidityH41Fetcher(sess, api_key="test-key")
    with (
        patch(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.fed_liquidity_h41_fetcher.safe_upsert",
            new_callable=AsyncMock,
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.fed_liquidity_h41_fetcher.safe_commit",
            new_callable=AsyncMock,
        ),
    ):
        res = await fetcher.fetch_and_store_liquidity()

    assert res["status"] == "available"
    assert res["net_liquidity_billions"] == 5829.65
    assert res["record_date"].startswith("2026-11-27")


@pytest.mark.asyncio
async def test_market_stress_parsers_and_30d_backfill_and_non_200_auction():
    assert _parse_fred_obs_date("2026-11-26") == datetime(2026, 11, 26, tzinfo=timezone.utc)
    assert _parse_fred_obs_date("not-a-date") is None
    assert _parse_fred_obs_date("") is None
    assert _parse_fred_series("not-a-list", scale=100.0, digits=1) == []
    parsed = _parse_fred_series(
        [
            "bad-row",
            {"date": "2026-11-26", "value": ""},
            {"date": "2026-11-26", "value": "."},
            {"date": "2026-11-26", "value": "3.77"},
        ],
        scale=100.0,
        digits=1,
    )
    assert parsed == [(datetime(2026, 11, 26, tzinfo=timezone.utc), 377.0)]

    sess = create_mock_async_session()
    sess.execute.return_value.scalar_one_or_none.return_value = None

    def _handler(url: str):
        if "BAMLH0A0HYM2" in url:
            return _FakeResp(
                200,
                {
                    "observations": [
                        {"date": "2026-11-26", "value": "3.77"},
                        {"date": "2026-11-25", "value": "4.60"},
                        {"date": "2026-11-24", "value": "3.90"},
                        {"date": "2026-11-23", "value": "3.20"},
                    ]
                },
            )
        if "SOFR" in url:
            return _FakeResp(
                200,
                {
                    "observations": [
                        {"date": "2026-11-25", "value": "3.95"},
                        {"date": "2026-11-24", "value": "3.92"},
                        {"date": "2026-11-23", "value": "3.90"},
                    ]
                },
            )
        return _FakeResp(503, {})

    fake_factory = MagicMock()
    fake_factory.get_public_session = AsyncMock(return_value=_FakeHttpClient(_handler))

    upsert_calls: list[dict] = []

    async def _capture_upsert(**kwargs):
        upsert_calls.append(kwargs["values"])

    fetcher = MarketStressAuctionFetcher(sess, api_key="test-key")
    with (
        patch(
            "monika.infrastructure.data_ingestion.sources.market_stress_auction_fetcher.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.market_stress_auction_fetcher.safe_upsert",
            side_effect=_capture_upsert,
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.market_stress_auction_fetcher.safe_commit",
            new_callable=AsyncMock,
        ),
    ):
        # Non-200 auction fails closed
        auc = await fetcher.fetch_and_store_treasury_auction("10Y")
        assert auc["status"] == "unavailable"

        # 30d dated backfill + latest upsert
        items = await fetcher.fetch_and_store_credit_and_money_market()

    assert len(items) == 2
    hy_backfills = [c for c in upsert_calls if c["metric_type"] == "ICE_BOFA_HY_OAS"]
    regimes = {c["regime"] for c in hy_backfills}
    assert {"BENIGN", "ELEVATED", "STRESS"}.issubset(regimes)
    sofr_backfills = [c for c in upsert_calls if c["metric_type"] == "SOFR_RATE"]
    assert len(sofr_backfills) == 3


@pytest.mark.asyncio
async def test_cftc_cot_adaptive_limit_8_and_timeout():
    sess = create_mock_async_session()
    cnt_result = MagicMock()
    cnt_result.all.return_value = [("13874A", 24), ("099741", 5), ("malformed",)]
    sess.execute.return_value = cnt_result

    captured_params: dict[str, str] = {}

    async def _fake_fetch(url, params=None, **kwargs):
        if params and "$where" in params:
            for code in ("13874A", "099741"):
                if code in params["$where"]:
                    captured_params[code] = params["$limit"]
        return []

    fake_factory = MagicMock()
    fake_factory.get_public_session = AsyncMock(return_value=MagicMock())

    fetcher = CFTCCOTFetcher(sess, {"markets": {"sp500_emini": "13874A", "eur": "099741"}})
    with (
        patch(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
        patch("monika.infrastructure.data_ingestion.sources.cftc_cot.fetch_with_retry", side_effect=_fake_fetch),
    ):
        saved = await fetcher.fetch_all()

    assert saved == 0
    assert captured_params["13874A"] == "8"
    assert captured_params["099741"] == "52"

    # Non-list .all() return value degrades safely to cold-start 52w limit
    cnt_non_list = MagicMock()
    cnt_non_list.all.return_value = None
    sess.execute.return_value = cnt_non_list
    captured_params.clear()
    with (
        patch(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
        patch("monika.infrastructure.data_ingestion.sources.cftc_cot.fetch_with_retry", side_effect=_fake_fetch),
    ):
        await fetcher.fetch_all()
    assert captured_params["13874A"] == "52"

    # Prefetch timeout path is handled cleanly
    async def _slow_fetch(*args, **kwargs):
        return []

    def _timeout_gather(*coros, **kwargs):
        for c in coros:
            if asyncio.iscoroutine(c):
                c.close()
        raise TimeoutError("budget")

    with (
        patch(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
        patch("monika.infrastructure.data_ingestion.sources.cftc_cot.fetch_with_retry", side_effect=_slow_fetch),
        patch("monika.infrastructure.data_ingestion.sources.cftc_cot.asyncio.gather", side_effect=_timeout_gather),
    ):
        saved_to = await fetcher.fetch_all()
    assert saved_to == 0


@pytest.mark.asyncio
async def test_eia_oil_is_stale_missing_naive_and_fresh():
    sess = create_mock_async_session()
    fetcher = EIAInventoryFetcher(sess)

    # Missing row -> stale
    sess.execute.return_value.scalar_one_or_none.return_value = None
    assert await fetcher.is_stale(max_age_days=7.0) is True

    # Naive 10-day-old timestamp -> stale
    sess.execute.return_value.scalar_one_or_none.return_value = (
        datetime.now(timezone.utc) - timedelta(days=10)
    ).replace(tzinfo=None)
    assert await fetcher.is_stale(max_age_days=7.0) is True

    # Fresh aware timestamp -> not stale
    sess.execute.return_value.scalar_one_or_none.return_value = datetime.now(timezone.utc) - timedelta(days=2)
    assert await fetcher.is_stale(max_age_days=7.0) is False


def test_mt5_primitives_lag_detection_and_bounded_retry(monkeypatch):
    fake_mt5 = SimpleNamespace(
        TIMEFRAME_M1=1,
        TIMEFRAME_M5=5,
        TIMEFRAME_M15=15,
        TIMEFRAME_H1=16385,
        TIMEFRAME_H4=16388,
        TIMEFRAME_D1=16408,
        TIMEFRAME_W1=32769,
    )
    assert _tf_period_seconds(fake_mt5, 16408) == 86400
    assert _tf_period_seconds(fake_mt5, 99999) == 0

    # _rates_lag_behind_tick edge cases
    assert _rates_lag_behind_tick([{"time": 1000}], None, 3600) is False
    assert _rates_lag_behind_tick([{"time": 1000}], SimpleNamespace(time=10000), 0) is False
    assert _rates_lag_behind_tick([{"time": 1000}], SimpleNamespace(time=0), 3600) is False
    assert _rates_lag_behind_tick([], SimpleNamespace(time=20000), 3600) is False
    assert _rates_lag_behind_tick([{"time": "bad"}], SimpleNamespace(time=20000), 3600) is False
    assert _rates_lag_behind_tick([{"time": 10000}], SimpleNamespace(time=20000), 3600) is True
    assert _rates_lag_behind_tick([{"time": 18000}], SimpleNamespace(time=20000), 3600) is False

    # _copy_rates_from_pos: start > 0 skips tick retry
    calls: list[tuple[str, int, int, int]] = []
    stub_mt5 = MagicMock()
    stub_mt5.TIMEFRAME_D1 = 16408
    stub_mt5.symbol_select.return_value = True
    stub_mt5.symbol_info.return_value = SimpleNamespace(name="NVDA")
    stub_mt5.symbol_info_tick.return_value = SimpleNamespace(time=500000)

    def _copy_start_pos(sym, tf, start, count):
        calls.append((sym, tf, start, count))
        return [{"time": 100000}]

    stub_mt5.copy_rates_from_pos.side_effect = _copy_start_pos
    import sys

    monkeypatch.setitem(sys.modules, "MetaTrader5", stub_mt5)
    with patch("time.sleep") as mock_sleep:
        res_offset = _copy_rates_from_pos("NVDA", 16408, 1, 5)
        assert len(res_offset) == 1
        assert len(calls) == 1
        mock_sleep.assert_not_called()

    # _copy_rates_from_pos: start == 0 with lagging .hcc cache retries once and returns refreshed bars
    seq = iter([[{"time": 100000}], [{"time": 490000}]])
    stub_mt5.copy_rates_from_pos.side_effect = lambda *a: next(seq)
    with patch("time.sleep") as mock_sleep:
        res_retry = _copy_rates_from_pos("NVDA", 16408, 0, 5)
        assert res_retry == [{"time": 490000}]
        mock_sleep.assert_called_once_with(0.5)

    # _copy_rates_from_pos: retry still empty falls back to initial empty result
    seq_empty = iter([[], []])
    stub_mt5.copy_rates_from_pos.side_effect = lambda *a: next(seq_empty)
    with patch("time.sleep") as mock_sleep:
        res_empty = _copy_rates_from_pos("NVDA", 16408, 0, 5)
        assert res_empty == []
        mock_sleep.assert_called_once_with(0.5)
