import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.infrastructure.data_ingestion.sources.dxy_yfinance import DXYFetcher
from monika.infrastructure.database.models import DXYData
from tests.conftest import create_mock_async_session


def _make_tracking_session(existing_dates=None):
    session = create_mock_async_session()
    added: list[DXYData] = []
    session.add = MagicMock(side_effect=added.append)
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = list(existing_dates or [])
    session.execute = AsyncMock(return_value=mock_result)
    return session, added


class TestDXYFetcher:
    @pytest.mark.asyncio
    async def test_fetch_tier1_success(self):
        session, added = _make_tracking_session()
        yahoo_payload = {
            "chart": {"result": [{"timestamp": [1704067200], "indicators": {"quote": [{"close": [100.5]}]}}]}
        }
        fetcher = DXYFetcher(session)

        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=yahoo_payload),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download") as mock_yf,
        ):
            res = await fetcher.fetch()

        assert res == 1
        assert len(added) == 1
        assert isinstance(added[0], DXYData)
        assert added[0].close == 100.5
        assert added[0].date == datetime(2024, 1, 1, tzinfo=timezone.utc)
        assert mock_yf.call_count == 0

    @pytest.mark.asyncio
    async def test_fetch_tier2_yfinance_fallback(self):
        session, added = _make_tracking_session()
        df_yf = pd.DataFrame({"Close": [101.2]}, index=[pd.Timestamp("2024-01-01", tz="UTC")])
        captured_calls = []

        def _fake_download(ticker, **kwargs):
            captured_calls.append((ticker, kwargs))
            return df_yf

        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", side_effect=_fake_download),
        ):
            res = await fetcher.fetch(period="5d")

        assert res == 1
        assert len(added) == 1
        assert added[0].close == 101.2
        assert captured_calls == [("DX-Y.NYB", {"period": "5d", "progress": False, "auto_adjust": True, "timeout": 8})]

    @pytest.mark.asyncio
    async def test_fetch_empty(self):
        session, added = _make_tracking_session()
        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download",
                return_value=pd.DataFrame(),
            ),
        ):
            res = await fetcher.fetch()

        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_fetch_all_tiers_failed(self):
        session, added = _make_tracking_session()
        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=None),
        ):
            res = await fetcher.fetch()

        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_fetch_yahoo_direct_success(self):
        session, added = _make_tracking_session()
        payload = {
            "chart": {
                "result": [
                    {"timestamp": [1704067200, 1704153600], "indicators": {"quote": [{"close": [101.5, 102.0]}]}}
                ]
            }
        }
        fetcher = DXYFetcher(session)
        with patch(
            "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
            new=AsyncMock(return_value=payload),
        ):
            res = await fetcher.fetch("10d")

        assert res == 2
        assert [r.close for r in added] == [101.5, 102.0]
        assert [r.date for r in added] == [
            datetime(2024, 1, 1, tzinfo=timezone.utc),
            datetime(2024, 1, 2, tzinfo=timezone.utc),
        ]

    @pytest.mark.asyncio
    async def test_fetch_yahoo_direct_missing_data(self):
        session, added = _make_tracking_session()
        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value={"chart": {"result": []}}),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=None),
        ):
            res = await fetcher.fetch("10d")
        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_fetch_yahoo_direct_http_error(self):
        session, added = _make_tracking_session()
        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(side_effect=Exception("Connection timeout")),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=None),
        ):
            res = await fetcher.fetch("10d")
        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_fetch_yfinance_timeout(self):
        session, added = _make_tracking_session()
        fetcher = DXYFetcher(session)

        async def mock_wait_for(coro, timeout):
            if hasattr(coro, "close"):
                coro.close()
            raise asyncio.TimeoutError()

        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("asyncio.wait_for", side_effect=mock_wait_for),
        ):
            res = await fetcher.fetch("10d")
        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_fetch_yfinance_exception(self):
        session, added = _make_tracking_session()
        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("asyncio.to_thread", side_effect=Exception("Crash")),
        ):
            res = await fetcher.fetch("10d")
        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_download_passes_expected_yfinance_arguments(self):
        session, added = _make_tracking_session()
        captured_calls = []

        def _fake_download(ticker, **kwargs):
            captured_calls.append((ticker, kwargs))
            return pd.DataFrame()

        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", side_effect=_fake_download),
        ):
            res = await fetcher.fetch("5d")

        assert res == 0
        assert added == []
        assert captured_calls == [("DX-Y.NYB", {"period": "5d", "progress": False, "auto_adjust": True, "timeout": 8})]

    @pytest.mark.asyncio
    async def test_save_existing_via_scalars(self):
        """Verify deduplication works with SQLAlchemy scalars().all() result."""
        existing_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
        session, added = _make_tracking_session(existing_dates=[existing_dt])
        df = pd.DataFrame({"Close": [105.0]}, index=[pd.Timestamp("2024-01-01")])

        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_save_partial_existing(self):
        """Verify that existing dates are skipped while new dates are inserted."""
        existing_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
        session, added = _make_tracking_session(existing_dates=[existing_dt])
        df = pd.DataFrame({"Close": [105.0, 106.5]}, index=[pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-02")])

        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 1
        assert len(added) == 1
        assert added[0].date == datetime(2024, 1, 2, tzinfo=timezone.utc)
        assert added[0].close == 106.5

    @pytest.mark.asyncio
    async def test_save_duplicate_in_dataframe(self):
        """Verify that duplicate rows within the same DataFrame are deduplicated."""
        session, added = _make_tracking_session()
        df = pd.DataFrame({"Close": [105.0, 105.5]}, index=[pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-01")])

        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 1
        assert len(added) == 1
        assert added[0].close == 105.0

    @pytest.mark.asyncio
    async def test_save_commit_failure_returns_zero(self):
        """Verify that when safe_commit fails, fetch returns 0."""
        session, _added = _make_tracking_session()
        df = pd.DataFrame({"Close": [105.0]}, index=[pd.Timestamp("2024-01-01")])

        fetcher = DXYFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=df),
            patch("monika.infrastructure.database.safe_ops.safe_commit", new=AsyncMock(return_value=False)),
        ):
            res = await fetcher.fetch("5d")

        assert res == 0

    @pytest.mark.asyncio
    async def test_save_upserts_existing_orm_row_and_skips_unchanged(self):
        """Verify intraday close updates overwrite existing DXYData ORM row, while unchanged values skip."""
        existing_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
        existing_row = DXYData(date=existing_dt, close=104.0)
        session, added = _make_tracking_session(existing_dates=[existing_row, "ignored_non_row"])
        fetcher = DXYFetcher(session)

        df_updated = pd.DataFrame({"Close": [105.25]}, index=[pd.Timestamp("2024-01-01")])
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=df_updated),
        ):
            res = await fetcher.fetch("5d")

        assert res == 1
        assert added == []
        assert existing_row.close == pytest.approx(105.25)

        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.dxy_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.yf.download", return_value=df_updated),
        ):
            res_same = await fetcher.fetch("5d")
        assert res_same == 0

    def test_extract_float_rejects_non_positive_bool_and_inf(self):
        from monika.infrastructure.data_ingestion.sources.dxy_yfinance import _extract_float

        assert _extract_float(0.0) is None
        assert _extract_float(-10.0) is None
        assert _extract_float(float("inf")) is None
        assert _extract_float(True) is None
        assert _extract_float("inf") is None
        assert _extract_float(104.2) == 104.2
