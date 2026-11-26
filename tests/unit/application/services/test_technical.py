from tests.conftest import create_mock_async_session
import pytest
import pandas as pd
import numpy as np
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch, MagicMock
from monika.application.services.technical_indicator_service import (
    TechnicalIndicatorService as TechnicalIndicatorCalculator,
)
from monika.infrastructure.database.models import TechnicalIndicator


class TestTechnicalIndicatorCalculator:
    @pytest.fixture
    def calc(self):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        settings = {
            "indicators": {
                "ma_periods": [5],
                "rsi_period": 3,
                "stochastic_k": 3,
                "stochastic_d": 3,
                "macd_fast": 3,
                "macd_slow": 5,
                "macd_signal": 3,
                "bollinger_period": 5,
                "bollinger_std": 2.0,
            }
        }
        return TechnicalIndicatorCalculator(mock_session, settings)

    @pytest.mark.asyncio
    async def test_compute_and_save_insufficient_data(self, calc):
        calc._load_ohlcv = AsyncMock(return_value=pd.DataFrame())
        saved = await calc.compute_and_save("XAUUSD", "H1")
        assert saved == 0

    @pytest.mark.asyncio
    async def test_compute_and_save_success(self, calc):
        df = pd.DataFrame(
            {
                "timestamp": pd.date_range("2024-01-01", periods=10),
                "open": [10] * 10,
                "high": [12] * 10,
                "low": [8] * 10,
                "close": [11] * 10,
                "volume": [100] * 10,
            }
        ).set_index("timestamp")

        calc._load_ohlcv = AsyncMock(return_value=df)
        calc._save = AsyncMock(return_value=15)

        saved = await calc.compute_and_save("XAUUSD", "H1")
        assert saved == 15

    @pytest.mark.asyncio
    async def test_compute_all_symbols(self, calc):
        calc.compute_and_save = AsyncMock(return_value=5)
        res = await calc.compute_all_symbols(["XAUUSD"], ["H1"])
        assert "XAUUSD/H1" in res
        assert res["XAUUSD/H1"] == 5

    def test_compute_all(self, calc):
        df = pd.DataFrame(
            {
                "timestamp": pd.date_range("2024-01-01", periods=20),
                "open": [float(x) for x in range(10, 30)],
                "high": [float(x) for x in range(12, 32)],
                "low": [float(x) for x in range(8, 28)],
                "close": [float(x) for x in range(11, 31)],
                "volume": [100.0] * 20,
            }
        ).set_index("timestamp")

        inds = calc._compute_all(df)
        assert len(inds) > 0
        last_ts = max(inds.keys())

        has_sma = False
        has_rsi = False
        has_macd = False
        has_bb = False
        has_stoch = False
        for ind in inds[last_ts]:
            if "SMA_5" in ind["name"]:
                has_sma = True
            if "RSI_3" in ind["name"]:
                has_rsi = True
            if "MACD" in ind["name"]:
                has_macd = True
            if "BBANDS" in ind["name"]:
                has_bb = True
            if "STOCH" in ind["name"]:
                has_stoch = True

        assert has_sma
        assert has_rsi
        assert has_macd
        assert has_bb
        assert has_stoch

    @pytest.mark.asyncio
    async def test_save(self, calc):
        calc.session.execute = AsyncMock()
        calc.session.add = MagicMock()

        indicators = {datetime(2024, 1, 1, tzinfo=timezone.utc): [{"name": "SMA_5", "value_json": "100.0"}]}

        saved = await calc._save("XAUUSD", "H1", indicators)
        assert saved == 1
        calc.session.execute.assert_called()
        calc.session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_latest(self, calc):
        mock_result = MagicMock()
        mock_row = TechnicalIndicator(timestamp=datetime(2024, 1, 1, tzinfo=timezone.utc), value_json="100.0")
        mock_result.scalar_one_or_none.return_value = mock_row
        calc.session.execute = AsyncMock(return_value=mock_result)

        res = await calc.get_latest("XAUUSD", "H1", "SMA_5")
        assert res is not None
        assert res["value"] == 100.0

    @pytest.mark.asyncio
    async def test_get_snapshot(self, calc):
        ts1 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        ts0 = datetime(2024, 1, 1, 11, 0, tzinfo=timezone.utc)

        mock_result_ts = MagicMock()
        mock_result_ts.scalars().all.return_value = [ts1, ts0]

        mock_result_rows_curr = MagicMock()
        row1 = TechnicalIndicator(indicator_name="RSI_14", timestamp=ts1, value_json='{"rsi": 65.0}')
        mock_result_rows_curr.scalars().all.return_value = [row1]

        mock_result_rows_prev = MagicMock()
        row0 = TechnicalIndicator(indicator_name="RSI_14", timestamp=ts0, value_json='{"rsi": 55.0}')
        mock_result_rows_prev.scalars().all.return_value = [row0]

        calc.session.execute = AsyncMock(side_effect=[mock_result_ts, mock_result_rows_curr, mock_result_rows_prev])

        res = await calc.get_snapshot("XAUUSD", "H1")
        assert "RSI_14" in res
        assert res["RSI_14"]["value"] == {"rsi": 65.0}
        assert res["RSI_14"]["prev"] == {"rsi": 55.0}
        assert res["RSI_14"]["delta"] == 10.0
        assert res["RSI_14"]["direction"] == "rising"

    def test_compute_all_includes_obv(self, calc):
        df = pd.DataFrame(
            {
                "timestamp": pd.date_range("2024-01-01", periods=15),
                "open": [float(x) for x in range(10, 25)],
                "high": [float(x) + 2 for x in range(10, 25)],
                "low": [float(x) - 2 for x in range(10, 25)],
                "close": [float(x) + 1 for x in range(10, 25)],
                "volume": [1000.0] * 15,
            }
        ).set_index("timestamp")

        inds = calc._compute_all(df)
        last_ts = max(inds.keys())
        has_obv = any("OBV" in ind["name"] for ind in inds[last_ts])
        assert has_obv

    def test_forex_weekend_resampling_filtered(self, calc):
        # 1-week hourly range including Friday 22:00 through Sunday 21:00
        dates = pd.date_range("2026-08-28 00:00", "2026-08-31 00:00", freq="1h")
        df = pd.DataFrame(
            {"open": 1.1000, "high": 1.1050, "low": 1.0950, "close": 1.1020, "volume": 100.0}, index=dates
        )

        resampled = df.resample("1h").asfreq()
        idx = resampled.index
        is_weekend = (
            (idx.dayofweek == 5) | ((idx.dayofweek == 6) & (idx.hour < 21)) | ((idx.dayofweek == 4) & (idx.hour >= 22))
        )
        resampled_filtered = resampled[~is_weekend]

        # Saturday bars must not exist
        assert not any(ts.dayofweek == 5 for ts in resampled_filtered.index)
        # Friday >= 22:00 must not exist
        assert not any(ts.dayofweek == 4 and ts.hour >= 22 for ts in resampled_filtered.index)
        # Sunday < 21:00 must not exist
        assert not any(ts.dayofweek == 6 and ts.hour < 21 for ts in resampled_filtered.index)

    def test_compute_yang_zhang_volatility(self):
        from monika.domain.indicators.technical import compute_yang_zhang_volatility

        # Insufficient data
        short_df = pd.DataFrame({"open": [1.0] * 5, "high": [1.1] * 5, "low": [0.9] * 5, "close": [1.0] * 5})
        short_res = compute_yang_zhang_volatility(short_df, window=20)
        assert len(short_res) == 5
        assert short_res.isna().all()

        # Sufficient data with variation
        dates = pd.date_range("2024-01-01", periods=30, freq="1h")
        np.random.seed(42)
        close_prices = 100.0 + np.cumsum(np.random.randn(30))
        df = pd.DataFrame(
            {
                "open": close_prices - 0.2,
                "high": close_prices + 0.5,
                "low": close_prices - 0.5,
                "close": close_prices,
            },
            index=dates,
        )
        vol = compute_yang_zhang_volatility(df, window=10)
        assert isinstance(vol, pd.Series)
        assert len(vol) == 30
        assert vol.iloc[:10].isna().all()
        valid_vol = vol.iloc[10:]
        assert (valid_vol >= 0.0).all()
        # After window periods, volatility should be strictly positive
        assert (vol.iloc[11:] > 0.0).any()

    def test_compute_lag1_autocorrelation(self):
        from monika.domain.indicators.technical import compute_lag1_autocorrelation

        # Insufficient data
        short_close = pd.Series([1.0, 2.0, 3.0])
        res_short = compute_lag1_autocorrelation(short_close, window=20)
        assert len(res_short) == 3
        assert res_short.isna().all()

        # Sufficient data
        dates = pd.date_range("2024-01-01", periods=30, freq="1h")
        close = pd.Series(range(30), index=dates, dtype=float)
        ac1 = compute_lag1_autocorrelation(close, window=10)
        assert isinstance(ac1, pd.Series)
        assert len(ac1) == 30

    @pytest.mark.asyncio
    async def test_compute_and_save_with_exact_ma_period(self):
        """Verifikasi bahwa 200 bar cukup untuk menghitung SMA_200 tanpa dibuang."""
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        settings = {
            "trading": {
                "indicators": {
                    "ma_periods": [20, 50, 200],
                    "rsi_period": 14,
                }
            }
        }
        calc = TechnicalIndicatorCalculator(mock_session, settings)

        # 200 bar sintetis
        dates = pd.date_range("2024-01-01", periods=200, freq="1D", tz="UTC")
        df = pd.DataFrame(
            {
                "open": [100.0] * 200,
                "high": [105.0] * 200,
                "low": [95.0] * 200,
                "close": [102.0] * 200,
                "volume": [1000.0] * 200,
            },
            index=dates,
        )

        calc._load_ohlcv = AsyncMock(return_value=df)
        calc._save = AsyncMock(return_value=300)

        saved = await calc.compute_and_save("BTCUSD", "D1")
        assert saved == 300
        # Periode 200 tetap dipertahankan karena 200 <= 200
        assert 200 in calc.ma_periods

    @pytest.mark.asyncio
    async def test_load_ohlcv_d1_deduplication(self):
        """Verifikasi bahwa _load_ohlcv mendeduplikasi beberapa candle pada tanggal yang sama."""
        mock_session = create_mock_async_session()
        calc = TechnicalIndicatorCalculator(mock_session, {})

        # Simulasikan baris dari DB dengan tanggal sama tapi jam berbeda (polusi offset)
        row1 = MagicMock(
            timestamp=datetime(2026, 9, 25, 0, 0, tzinfo=timezone.utc), open=10, high=12, low=8, close=11, volume=100
        )
        row2 = MagicMock(
            timestamp=datetime(2026, 9, 25, 9, 0, tzinfo=timezone.utc), open=10, high=12, low=8, close=11.5, volume=120
        )
        row3 = MagicMock(
            timestamp=datetime(2026, 9, 26, 0, 0, tzinfo=timezone.utc), open=11.5, high=13, low=9, close=12, volume=150
        )

        mock_result = MagicMock()
        # Baris di-query descending dari DB: row3, row2, row1
        mock_result.scalars.return_value.all.return_value = [row3, row2, row1]
        mock_session.execute = AsyncMock(return_value=mock_result)

        df = await calc._load_ohlcv("BTCUSD", "D1")
        assert df is not None
        # Harus terdeduplikasi menjadi 2 bar (1 bar per tanggal unik: 25 Sep & 26 Sep)
        assert len(df) == 2
        assert df.index.tz is not None
        assert str(df.index.tz) == "UTC"

    @pytest.mark.asyncio
    async def test_save_normalizes_tz_naive_and_timestamp(self, calc):
        """Verifikasi bahwa _save menormalisasi Timestamp / naive datetime menjadi timezone-aware UTC datetime."""
        calc.session.execute = AsyncMock()
        calc.session.add = MagicMock()

        naive_ts = pd.Timestamp("2026-05-28 00:00:00")
        naive_dt = datetime(2026, 5, 29, 0, 0)
        indicators = {
            naive_ts: [{"name": "SMA_5", "value_json": "100.0"}],
            naive_dt: [{"name": "SMA_5", "value_json": "101.0"}],
        }

        saved = await calc._save("XAUUSD", "D1", indicators)
        assert saved == 2
        # Verify that executed bulk insert parameters contain normalized UTC timestamps
        bulk_stmt = calc.session.execute.call_args_list[-1][0][0]
        params = bulk_stmt.compile().params
        ts_params = [v for k, v in params.items() if "timestamp" in k]
        assert len(ts_params) == 2
        for ts_val in ts_params:
            assert isinstance(ts_val, datetime)
            assert ts_val.tzinfo is not None
            assert ts_val.tzinfo == timezone.utc

    @pytest.mark.asyncio
    async def test_compute_all_and_save_bounded_to_recent_bars(self, calc):
        """Verifikasi bahwa _compute_all dan _save hanya memproses dan menyimpan maksimal 100 bar terkini."""
        # 300 bar sintetis
        dates = pd.date_range("2024-01-01", periods=300, freq="1h", tz="UTC")
        df = pd.DataFrame(
            {
                "open": [100.0] * 300,
                "high": [105.0] * 300,
                "low": [95.0] * 300,
                "close": [102.0] * 300,
                "volume": [1000.0] * 300,
            },
            index=dates,
        )

        # _compute_all harus membatasi hasil ke 100 bar terakhir
        inds = calc._compute_all(df)
        assert len(inds) == 100
        assert max(inds.keys()) == dates[-1].to_pydatetime()
        assert min(inds.keys()) == dates[-100].to_pydatetime()
        inds_raw = calc._calculator._compute_all(df, include_json=False)
        assert "value" in inds_raw[max(inds_raw.keys())][0] and "value_json" not in inds_raw[max(inds_raw.keys())][0]

        # _save harus membatasi ke maksimal 100 timestamp
        calc.session.execute.reset_mock()
        saved = await calc._save("EURUSD", "H1", inds)
        assert saved > 0
        assert calc.session.execute.call_count >= 2
        calc.session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_indicator_hot_cache_integration(self):
        from monika.application.services.technical_indicator_service import TechnicalIndicatorService
        from datetime import datetime, timezone

        ts1 = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
        ts2 = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
        payload = {
            ts1: [{"name": "RSI_14", "value": 55.2}],
            ts2: [{"name": "RSI_14", "value": 58.7}],
        }
        TechnicalIndicatorService.update_hot_cache("EURUSD", "H1", payload)

        # 1. Hot cache direct retrieval
        latest = TechnicalIndicatorService.get_cached_indicator("EURUSD", "H1", "RSI_14")
        assert latest is not None
        assert latest["timestamp"] == ts2
        assert latest["value"] == 58.7

        # 2. get_latest bypasses database when cache hit
        mock_session = AsyncMock()
        service = TechnicalIndicatorService(session=mock_session)
        res = await service.get_latest("EURUSD", "H1", "RSI_14")
        assert res is not None
        assert res["value"] == 58.7
        mock_session.execute.assert_not_called()

        # 3. Cache trimming
        trimmed = TechnicalIndicatorService.trim_hot_cache(max_items=1)
        assert trimmed >= 1
        history = TechnicalIndicatorService.get_cached_history("EURUSD", "H1", "RSI_14", limit=10)
        assert len(history) <= 1
