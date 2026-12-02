import asyncio
from tests.conftest import create_mock_async_session
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from datetime import datetime, timezone
from monika.infrastructure.data_ingestion.sources.fred_treasury_yield import FREDDataFetcher
from monika.infrastructure.database.models import TreasuryYield, InterestRate


class TestFREDDataFetcher:
    @pytest.mark.asyncio
    async def test_fetch_all_no_key(self):
        fetcher = FREDDataFetcher(AsyncMock(), {}, api_key="")
        res = await fetcher.fetch_all()
        assert res == {"treasury": 0, "interest_rates": 0, "macro_metrics": 0}

    @pytest.mark.asyncio
    async def test_fetch_all_success(self):
        config = {"series": {"2Y Treasury": "DGS2", "Fed Funds": "FEDFUNDS", "Unknown": "UNKNOWN"}}
        fetcher = FREDDataFetcher(AsyncMock(), config, api_key="test")

        fetcher._call_fred = AsyncMock(return_value=[])
        fetcher._fetch_treasury_series = AsyncMock(return_value=2)
        fetcher._fetch_interest_rate = AsyncMock(return_value=1)

        res = await fetcher.fetch_all()

        assert res == {"treasury": 2, "interest_rates": 1, "macro_metrics": 0}
        fetcher._fetch_treasury_series.assert_awaited_once_with("DGS2", "2Y")
        fetcher._fetch_interest_rate.assert_awaited_once_with("FEDFUNDS", "FED")

    @pytest.mark.asyncio
    async def test_fetch_treasury_series(self):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)

        fetcher = FREDDataFetcher(mock_session, {}, api_key="test")

        fetcher._call_fred = AsyncMock(
            return_value=[
                {"date": "2024-01-01", "value": "4.5"},
                {"date": "2024-01-02", "value": "."},  # missing data
            ]
        )

        res = await fetcher._fetch_treasury_series("DGS2", "2Y")

        assert res == 1
        mock_session.add.assert_called_once()
        args, _ = mock_session.add.call_args
        assert isinstance(args[0], TreasuryYield)
        assert args[0].tenor == "2Y"
        assert args[0].yield_percent == 4.5
        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fetch_interest_rate(self):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)

        fetcher = FREDDataFetcher(mock_session, {}, api_key="test")

        fetcher._call_fred = AsyncMock(return_value=[{"date": "2024-01-01", "value": "5.25"}])

        res = await fetcher._fetch_interest_rate("FEDFUNDS", "FED")

        assert res == 1
        mock_session.add.assert_called_once()
        args, _ = mock_session.add.call_args
        assert isinstance(args[0], InterestRate)
        assert args[0].bank == "FED"
        assert args[0].rate_percent == 5.25
        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("monika.infrastructure.data_ingestion.sources.fred_treasury_yield.fetch_with_retry")
    async def test_call_fred(self, mock_fetch):
        mock_fetch.return_value = {"observations": [{"date": "2024-01-01", "value": "1.0"}]}

        fetcher = FREDDataFetcher(AsyncMock(), {}, api_key="test")
        res = await fetcher._call_fred("DGS2", limit=5)

        assert len(res) == 1
        assert res[0]["value"] == "1.0"

        mock_fetch.assert_awaited_once()
        args, kwargs = mock_fetch.call_args
        assert kwargs["params"]["series_id"] == "DGS2"
        assert kwargs["params"]["limit"] == "5"

    def test_parse_date(self):
        dt = FREDDataFetcher._parse_date("2024-05-15")
        assert dt.year == 2024
        assert dt.month == 5
        assert dt.day == 15
        assert dt.tzinfo == timezone.utc

        # invalid date
        dt = FREDDataFetcher._parse_date("invalid")
        assert dt is None

    @pytest.mark.asyncio
    async def test_fetch_treasury_series_handles_nd_gracefully(self):
        """M-10: Guard float conversions when FRED returns 'ND' or empty string."""
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)

        fetcher = FREDDataFetcher(mock_session, {}, api_key="test")
        fetcher._call_fred = AsyncMock(
            return_value=[
                {"date": "2024-01-01", "value": "ND"},
                {"date": "2024-01-02", "value": "."},
                {"date": "2024-01-03", "value": ""},
                {"date": "2024-01-04", "value": "4.25"},
            ]
        )

        res = await fetcher._fetch_treasury_series("DGS10", "10Y")
        assert res == 1
        mock_session.add.assert_called_once()
        args, _ = mock_session.add.call_args
        assert args[0].yield_percent == 4.25

    @pytest.mark.asyncio
    async def test_fetch_interest_rate_handles_nd_gracefully(self):
        """M-10: Guard float conversions in interest rates when FRED returns 'ND'."""
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()

        fetcher = FREDDataFetcher(mock_session, {}, api_key="test")
        fetcher._call_fred = AsyncMock(return_value=[{"date": "2024-01-01", "value": "ND"}])

        res = await fetcher._fetch_interest_rate("FEDFUNDS", "FED")
        assert res == 0
        mock_session.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_macro_metric_saves_to_macro_liquidity_credit_metric(self):
        """Verify macroeconomic aggregates (e.g. WALCL) save to MacroLiquidityCreditMetric."""
        from monika.infrastructure.database.models import MacroLiquidityCreditMetric

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)

        fetcher = FREDDataFetcher(mock_session, {}, api_key="test")
        fetcher._call_fred = AsyncMock(
            return_value=[
                {"date": "2024-01-01", "value": "7500000.0"},
            ]
        )

        spec = {"metric_type": "FED_TOTAL_ASSETS", "country": "US", "unit": "USD_MILLIONS"}
        res = await fetcher._fetch_macro_metric("WALCL", spec)
        assert res == 1
        mock_session.add.assert_called_once()
        args, _ = mock_session.add.call_args
        assert isinstance(args[0], MacroLiquidityCreditMetric)
        assert args[0].metric_type == "FED_TOTAL_ASSETS"
        assert args[0].value == 7500000.0
        assert args[0].unit == "USD_MILLIONS"
        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fetch_all_filters_discontinued_series(self):
        """Verify discontinued BOERUKM and IRSTCB01JPM156N are skipped during fetch_all."""
        config = {
            "series": {
                "boe_base_rate": "BOERUKM",
                "boj_policy_rate": "IRSTCB01JPM156N",
                "treasury_2y": "DGS2",
            }
        }
        mock_session = create_mock_async_session()
        fetcher = FREDDataFetcher(mock_session, config, api_key="test")
        fetcher._call_fred = AsyncMock(return_value=[])
        fetcher._fetch_treasury_series = AsyncMock(return_value=1)
        fetcher._fetch_interest_rate = AsyncMock(return_value=0)

        res = await fetcher.fetch_all()
        assert res["treasury"] == 1
        fetcher._fetch_treasury_series.assert_awaited_once_with("DGS2", "2Y")
        fetcher._fetch_interest_rate.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_all_prevents_double_hammer_and_fails_closed_heartbeat(self):
        """Verify failed preload series is not double-hammered and total failure skips healthy heartbeat."""
        mock_session = create_mock_async_session()
        config = {
            "series": {
                "treasury_10y": "DGS10",
                "fed_funds_rate": "FEDFUNDS",
                "fed_total_assets": "WALCL",
            },
            "min_request_interval_seconds": 0.0,
        }
        fetcher = FREDDataFetcher(mock_session, config, api_key="test")
        calls: list[str] = []

        async def _always_fail(_url: str, *, params: dict | None = None, **_kw):
            calls.append(str((params or {}).get("series_id", "")))
            return None

        with (
            patch(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                return_value=MagicMock(get_public_session=AsyncMock(return_value=object())),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.fred_treasury_yield.fetch_with_retry",
                side_effect=_always_fail,
            ),
            patch("monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat") as mock_hb,
        ):
            res = await fetcher.fetch_all()

        assert res == {"treasury": 0, "interest_rates": 0, "macro_metrics": 0}
        assert sorted(calls) == ["DGS10", "FEDFUNDS", "WALCL"]
        mock_hb.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_all_prefetch_timeout_skips_serial_rehammer(self):
        """Verify prefetch timeout prevents unbounded serial re-fetching of uncompleted series."""
        mock_session = create_mock_async_session()
        config = {
            "series": {"treasury_10y": "DGS10"},
            "prefetch_timeout_seconds": 1.0,
            "min_request_interval_seconds": 0.0,
        }
        fetcher = FREDDataFetcher(mock_session, config, api_key="test")

        async def _timeout_gather(*coros, **_kw):
            for c in coros:
                c.close()
            raise asyncio.TimeoutError("budget exceeded")

        with (
            patch(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                return_value=MagicMock(get_public_session=AsyncMock(return_value=object())),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.fred_treasury_yield.asyncio.gather",
                side_effect=_timeout_gather,
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.fred_treasury_yield.fetch_with_retry",
                side_effect=AssertionError("must not serially re-fetch after prefetch timeout"),
            ),
        ):
            res = await fetcher.fetch_all()

        assert res == {"treasury": 0, "interest_rates": 0, "macro_metrics": 0}

    @pytest.mark.asyncio
    async def test_batch_dedup_skips_in_batch_and_existing_db_dates(self):
        """Verify _fetch_treasury_series and _fetch_macro_metric deduplicate in-batch and existing DB rows."""
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        existing_dt = datetime(2026, 12, 1, tzinfo=timezone.utc)
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_dt]
        mock_session.execute = AsyncMock(return_value=mock_result)

        fetcher = FREDDataFetcher(mock_session, {}, api_key="test")
        fetcher._call_fred = AsyncMock(
            return_value=[
                {"date": "2026-12-01", "value": "4.10"},
                {"date": "2026-12-02", "value": "4.20"},
                {"date": "2026-12-02", "value": "4.20"},
            ]
        )
        assert await fetcher._fetch_treasury_series("DGS10", "10Y") == 1
        assert await fetcher._fetch_macro_metric("WALCL", {"metric_type": "FED_TOTAL_ASSETS"}) == 1
