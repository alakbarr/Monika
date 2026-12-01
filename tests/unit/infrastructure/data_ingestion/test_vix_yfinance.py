from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.infrastructure.data_ingestion.sources.vix_yfinance import VIXFetcher
from monika.infrastructure.database.models import VIXData
from tests.conftest import create_mock_async_session


def _make_tracking_session(existing_dates=None, scalar_one=None):
    session = create_mock_async_session()
    added: list[VIXData] = []
    session.add = MagicMock(side_effect=added.append)
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = list(existing_dates or [])
    mock_result.scalar_one_or_none.return_value = scalar_one
    session.execute = AsyncMock(return_value=mock_result)
    return session, added


class TestVIXFetcher:
    @pytest.mark.asyncio
    async def test_fetch_tier1_success(self):
        """Tier 1 Yahoo Direct succeeds, saves data, no further tiers invoked."""
        session, added = _make_tracking_session()
        called_urls: list[str] = []
        yahoo_payload = {
            "chart": {"result": [{"timestamp": [1704067200], "indicators": {"quote": [{"close": [15.5]}]}}]}
        }

        async def _fake_fetch(url, **kwargs):
            called_urls.append(url)
            if "yahoo" in url:
                return yahoo_payload
            return None

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry", side_effect=_fake_fetch
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download") as mock_yf,
        ):
            res = await fetcher.fetch()

        assert res == 1
        assert len(added) == 1
        assert isinstance(added[0], VIXData)
        assert added[0].close == 15.5
        assert added[0].date == datetime(2024, 1, 1, tzinfo=timezone.utc)
        assert len(called_urls) == 1
        assert "yahoo" in called_urls[0]
        assert mock_yf.call_count == 0

    @pytest.mark.asyncio
    async def test_fetch_tier2_cboe_fallback(self):
        """Tier 1 fails, Tier 2 CBOE succeeds."""
        session, added = _make_tracking_session()
        called_urls: list[str] = []
        cboe_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n01/01/2024,16.0,16.5,15.8,16.2\n"

        async def _fake_fetch(url, **kwargs):
            called_urls.append(url)
            if "cboe" in url:
                return cboe_csv
            return None

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry", side_effect=_fake_fetch
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download") as mock_yf,
        ):
            res = await fetcher.fetch(period="5d")

        assert res == 1
        assert len(added) == 1
        assert added[0].close == 16.2
        assert any("cboe" in u for u in called_urls)
        assert not any("stlouisfed" in u for u in called_urls)
        assert mock_yf.call_count == 0

    @pytest.mark.asyncio
    async def test_fetch_tier3_fred_fallback(self):
        """Tier 1 & Tier 2 fail, Tier 3 FRED succeeds when fred_api_key is present."""
        session, added = _make_tracking_session()
        called_urls: list[str] = []
        fred_payload = {"observations": [{"date": "2024-01-01", "value": "14.8"}]}

        async def _fake_fetch(url, **kwargs):
            called_urls.append(url)
            if "stlouisfed" in url:
                return fred_payload
            return None

        fetcher = VIXFetcher(session, fred_api_key="mock_key")
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry", side_effect=_fake_fetch
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download") as mock_yf,
        ):
            res = await fetcher.fetch(period="5d")

        assert res == 1
        assert len(added) == 1
        assert added[0].close == 14.8
        assert any("stlouisfed" in u for u in called_urls)
        assert mock_yf.call_count == 0

    @pytest.mark.asyncio
    async def test_fetch_tier4_yfinance_fallback(self):
        """Tiers 1-3 fail, Tier 4 yfinance succeeds."""
        session, added = _make_tracking_session()
        df_yf = pd.DataFrame({"Close": [15.0]}, index=[pd.Timestamp("2024-01-01", tz="UTC")])
        captured_calls = []

        def _fake_download(ticker, **kwargs):
            captured_calls.append((ticker, kwargs))
            return df_yf

        fetcher = VIXFetcher(session, fred_api_key="")
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", side_effect=_fake_download),
        ):
            res = await fetcher.fetch()

        assert res == 1
        assert len(added) == 1
        assert added[0].close == 15.0
        assert captured_calls == [("^VIX", {"period": "10d", "progress": False, "auto_adjust": True, "timeout": 8})]

    @pytest.mark.asyncio
    async def test_fetch_all_tiers_failed(self):
        """All tiers fail gracefully returning 0 without raising exceptions."""
        session, added = _make_tracking_session()
        fetcher = VIXFetcher(session, fred_api_key="")
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=None),
        ):
            res = await fetcher.fetch()

        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_fetch_yahoo_direct_parsing(self):
        """Test parsing of direct Yahoo Finance chart v8 json payload."""
        session, added = _make_tracking_session()
        payload = {
            "chart": {
                "result": [{"timestamp": [1704067200, 1704153600], "indicators": {"quote": [{"close": [14.5, 15.2]}]}}]
            }
        }
        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=payload),
            ),
        ):
            res = await fetcher.fetch("5d")

        assert res == 2
        assert [r.close for r in added] == [14.5, 15.2]

    @pytest.mark.asyncio
    async def test_fetch_cboe_cdn_parsing(self):
        """Test parsing of CBOE daily price CSV."""
        session, added = _make_tracking_session()
        cboe_csv = "DATE,OPEN,HIGH,LOW,CLOSE\n09/24/2026,15.83,16.57,15.34,15.67\n09/25/2026,15.61,15.94,14.68,14.87\n"

        async def _fake_fetch(url, **kwargs):
            return cboe_csv if "cboe" in url else None

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry", side_effect=_fake_fetch
            ),
        ):
            res = await fetcher.fetch("5d")

        assert res == 2
        assert [r.close for r in added] == [15.67, 14.87]

    @pytest.mark.asyncio
    async def test_fetch_fred_parsing(self):
        """Test parsing of FRED VIXCLS series json."""
        session, added = _make_tracking_session()
        fred_payload = {
            "observations": [
                {"date": "2026-09-25", "value": "14.87"},
                {"date": "2026-09-24", "value": "15.67"},
                {"date": "2026-09-23", "value": "."},
            ]
        }

        async def _fake_fetch(url, **kwargs):
            return fred_payload if "stlouisfed" in url else None

        fetcher = VIXFetcher(session, fred_api_key="mock_key")
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry", side_effect=_fake_fetch
            ),
        ):
            res = await fetcher.fetch("5d")

        assert res == 2
        assert sorted(r.close for r in added) == [14.87, 15.67]

    @pytest.mark.asyncio
    async def test_save_new(self):
        session, added = _make_tracking_session()
        df = pd.DataFrame({"Close": [20.0]}, index=[pd.Timestamp("2024-01-01")])

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 1
        assert len(added) == 1
        assert isinstance(added[0], VIXData)
        assert added[0].close == 20.0
        assert added[0].date == datetime(2024, 1, 1, tzinfo=timezone.utc)

    @pytest.mark.asyncio
    async def test_save_existing(self):
        session, added = _make_tracking_session(existing_dates=[datetime(2024, 1, 1, tzinfo=timezone.utc)])
        df = pd.DataFrame({"Close": [20.0]}, index=[pd.Timestamp("2024-01-01")])

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_get_latest(self):
        row = VIXData(date=datetime(2024, 1, 1, tzinfo=timezone.utc), close=18.5)
        session, _ = _make_tracking_session(scalar_one=row)

        fetcher = VIXFetcher(session)
        res = await fetcher.get_latest()

        assert res["close"] == 18.5
        assert res["date"] == datetime(2024, 1, 1, tzinfo=timezone.utc)

    @pytest.mark.asyncio
    async def test_get_latest_none(self):
        session, _ = _make_tracking_session(scalar_one=None)

        fetcher = VIXFetcher(session)
        res = await fetcher.get_latest()

        assert res is None

    @pytest.mark.asyncio
    async def test_download_passes_expected_yfinance_arguments(self):
        session, added = _make_tracking_session()
        captured_calls = []

        def _fake_download(ticker, **kwargs):
            captured_calls.append((ticker, kwargs))
            return pd.DataFrame()

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", side_effect=_fake_download),
        ):
            res = await fetcher.fetch("5d")

        assert res == 0
        assert added == []
        assert captured_calls == [("^VIX", {"period": "5d", "progress": False, "auto_adjust": True, "timeout": 8})]

    @pytest.mark.asyncio
    async def test_save_existing_via_scalars(self):
        """Verify deduplication works with SQLAlchemy scalars().all() result."""
        existing_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
        session, added = _make_tracking_session(existing_dates=[existing_dt])
        df = pd.DataFrame({"Close": [20.0]}, index=[pd.Timestamp("2024-01-01")])

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 0
        assert added == []

    @pytest.mark.asyncio
    async def test_save_partial_existing(self):
        """Verify that existing dates are skipped while new dates are inserted."""
        existing_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
        session, added = _make_tracking_session(existing_dates=[existing_dt])
        df = pd.DataFrame({"Close": [20.0, 21.5]}, index=[pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-02")])

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 1
        assert len(added) == 1
        assert added[0].date == datetime(2024, 1, 2, tzinfo=timezone.utc)
        assert added[0].close == 21.5

    @pytest.mark.asyncio
    async def test_save_duplicate_in_dataframe(self):
        """Verify that duplicate rows within the same DataFrame are deduplicated."""
        session, added = _make_tracking_session()
        df = pd.DataFrame({"Close": [20.0, 20.5]}, index=[pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-01")])

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df),
        ):
            res = await fetcher.fetch("5d")

        assert res == 1
        assert len(added) == 1
        assert added[0].close == 20.0

    @pytest.mark.asyncio
    async def test_save_commit_failure_returns_zero(self):
        """Verify that when safe_commit fails, fetch returns 0."""
        session, _added = _make_tracking_session()
        df = pd.DataFrame({"Close": [20.0]}, index=[pd.Timestamp("2024-01-01")])

        fetcher = VIXFetcher(session)
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df),
            patch("monika.infrastructure.database.safe_ops.safe_commit", new=AsyncMock(return_value=False)),
        ):
            res = await fetcher.fetch("5d")

        assert res == 0

    @pytest.mark.asyncio
    async def test_rejects_non_positive_or_non_finite_vix_values(self):
        """Verify <= 0, NaN, and inf VIX values are rejected fail-closed."""
        from monika.infrastructure.data_ingestion.sources.vix_yfinance import _extract_float

        assert _extract_float(0.0) is None
        assert _extract_float(-5.0) is None
        assert _extract_float(float("nan")) is None
        assert _extract_float(float("inf")) is None
        assert _extract_float(18.5) == 18.5

        for bad_val in (0.0, -1.0, float("inf")):
            session, added = _make_tracking_session()
            df_bad = pd.DataFrame({"Close": [bad_val]}, index=[pd.Timestamp("2026-01-01", tz="UTC")])
            fetcher = VIXFetcher(session)
            with (
                patch(
                    "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                    new=AsyncMock(return_value=None),
                ),
                patch(
                    "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                    new=AsyncMock(return_value=None),
                ),
                patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df_bad),
            ):
                res = await fetcher.fetch()
            assert res == 0
            assert added == []

    @pytest.mark.asyncio
    async def test_save_upserts_existing_orm_row_and_normalizes_single_midnight(self):
        """Verify VIX _save upserts changed ORM rows, ignores non-row scalars, and _save_single normalizes to midnight UTC."""
        existing_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
        existing_row = VIXData(date=existing_dt, close=18.0)
        session, added = _make_tracking_session(existing_dates=[existing_row, "ignored_non_row"])
        fetcher = VIXFetcher(session)

        df_updated = pd.DataFrame({"Close": [21.75]}, index=[pd.Timestamp("2024-01-01")])
        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_mt5.MT5VIXFetcher.fetch_vix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "monika.infrastructure.data_ingestion.sources.vix_yfinance.fetch_with_retry",
                new=AsyncMock(return_value=None),
            ),
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.yf.download", return_value=df_updated),
        ):
            res = await fetcher.fetch("5d")

        assert res == 1
        assert added == []
        assert existing_row.close == pytest.approx(21.75)

        # _save_single normalizes intraday timestamp to UTC midnight
        session2, added2 = _make_tracking_session(scalar_one=None)
        fetcher2 = VIXFetcher(session2)
        saved_single = await fetcher2._save_single(datetime(2024, 1, 2, 14, 35, 12, tzinfo=timezone.utc), 19.4)
        assert saved_single == 1
        assert added2[0].date == datetime(2024, 1, 2, 0, 0, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_mt5_vix_fetcher_sta_serialization_and_negative_cache(monkeypatch):
    """Verify MT5VIXFetcher routes through active MT5Client STA worker and caches negative probes for 6h."""
    from types import SimpleNamespace
    from monika.core.container import clear_container_singleton, get_container
    from monika.infrastructure.data_ingestion.sources import vix_mt5

    vix_mt5.MT5VIXFetcher.reset_cache()
    sta_calls: list[object] = []

    async def _run_sta_no_sym(fn, *, priority=None, timeout=None):
        sta_calls.append((fn, priority, timeout))
        return vix_mt5._NO_VIX_SYMBOL

    fake_client = SimpleNamespace(_run_in_executor=_run_sta_no_sym)
    container = get_container()
    prev = container.get("singleton:mt5_client")
    container.register("singleton:mt5_client", fake_client)
    try:
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None
        assert len(sta_calls) == 1
        # Second call hits 6h negative cache without touching MT5 STA worker
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None
        assert len(sta_calls) == 1

        # Reset cache and return live tick via STA worker
        vix_mt5.MT5VIXFetcher.reset_cache()
        live_ts = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)

        async def _run_sta_ok(fn, *, priority=None, timeout=None):
            sta_calls.append((fn, priority, timeout))
            return (21.5, live_ts)

        fake_client._run_in_executor = _run_sta_ok
        res = await vix_mt5.MT5VIXFetcher.fetch_vix()
        assert res == (21.5, live_ts)
        assert len(sta_calls) == 2

        # Symbol present but no live tick -> returns None without negative caching
        async def _run_sta_none(fn, *, priority=None, timeout=None):
            sta_calls.append((fn, priority, timeout))
            return None

        fake_client._run_in_executor = _run_sta_none
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None
        assert len(sta_calls) == 3
    finally:
        vix_mt5.MT5VIXFetcher.reset_cache()
        if prev is None:
            clear_container_singleton("singleton:mt5_client")
        else:
            container.register("singleton:mt5_client", prev)
