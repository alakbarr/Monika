from tests.conftest import create_mock_async_session
import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from monika.application.validation.data_validator import (
    validate_data_freshness,
    check_data_coherence,
    is_crypto_symbol,
    is_forex_market_closed,
)
from datetime import datetime, timezone, timedelta


class TestDataValidator:
    @pytest.mark.asyncio
    async def test_validate_fresh_h4_within_8h(self):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        now = datetime(2026, 8, 25, 0, 0, 43, tzinfo=timezone.utc)  # Tuesday

        with patch("monika.core.primitives.clock.now", return_value=now):
            # OHLCV 5.0h old (from 19:00 previous day)
            # 1st call = OHLCV, 2nd call = Indicator, 3rd call = News
            def side_effect(*args, **kwargs):
                mock_result = MagicMock()
                mock_result.scalar_one_or_none.return_value = now - timedelta(hours=5.0)
                return mock_result

            mock_session.execute.side_effect = side_effect

            res = await validate_data_freshness(mock_session, ["XAUUSD"], ["H4"])
            assert res["ready"] is True
            assert len(res["errors"]) == 0

    @pytest.mark.asyncio
    async def test_validate_stale_h4_over_8h(self):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        now = datetime(2026, 8, 25, 0, 0, 43, tzinfo=timezone.utc)  # Tuesday

        with patch("monika.core.primitives.clock.now", return_value=now):

            def side_effect(*args, **kwargs):
                mock_result = MagicMock()
                mock_result.scalar_one_or_none.return_value = now - timedelta(hours=10)  # > 8.0h
                return mock_result

            mock_session.execute.side_effect = side_effect

            res = await validate_data_freshness(mock_session, ["EURUSD"], ["H4"])
            assert res["ready"] is False
            assert len(res["errors"]) > 0
            assert any("stale" in e for e in res["errors"])

    @pytest.mark.asyncio
    async def test_validate_weekend_forex_vs_crypto(self):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        # Saturday noon UTC
        weekend_now = datetime(2026, 8, 22, 12, 0, 0, tzinfo=timezone.utc)

        with patch("monika.core.primitives.clock.now", return_value=weekend_now):
            # Friday close data (16 hours old on Saturday noon)
            def side_effect(*args, **kwargs):
                mock_result = MagicMock()
                mock_result.scalar_one_or_none.return_value = weekend_now - timedelta(hours=16)
                return mock_result

            mock_session.execute.side_effect = side_effect

            # Forex on weekend: expected/valid (not an error)
            res_forex = await validate_data_freshness(mock_session, ["EURUSD"], ["H4"])
            assert res_forex["ready"] is True
            assert len(res_forex["errors"]) == 0

            # Crypto on weekend: 16h is stale because crypto trades 24/7
            res_crypto = await validate_data_freshness(mock_session, ["BTCUSD"], ["H4"])
            assert res_crypto["ready"] is False
            assert len(res_crypto["errors"]) > 0

    @pytest.mark.asyncio
    async def test_validate_missing(self):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        now = datetime(2026, 8, 25, 0, 0, 43, tzinfo=timezone.utc)

        with patch("monika.core.primitives.clock.now", return_value=now):

            def side_effect(*args, **kwargs):
                mock_result = MagicMock()
                mock_result.scalar_one_or_none.return_value = None
                return mock_result

            mock_session.execute.side_effect = side_effect

            res = await validate_data_freshness(mock_session, ["BTCUSD"], ["H1"])
            assert res["ready"] is False
            assert len(res["errors"]) == 3  # OHLCV, Indicator, News missing

    def test_crypto_symbol_helper(self):
        assert is_crypto_symbol("BTCUSD") is True
        assert is_crypto_symbol("ETHUSD") is True
        assert is_crypto_symbol("EURUSD") is False
        assert is_crypto_symbol("XAUUSD") is False

    def test_forex_market_closed_helper(self):
        # Saturday = closed
        assert is_forex_market_closed(datetime(2026, 8, 22, 12, 0, tzinfo=timezone.utc)) is True
        # Tuesday = open
        assert is_forex_market_closed(datetime(2026, 8, 25, 12, 0, tzinfo=timezone.utc)) is False

    @pytest.mark.asyncio
    async def test_check_data_coherence_d1_fresh_at_18_5h(self):
        mock_session = create_mock_async_session()
        now = datetime(2026, 8, 25, 18, 30, 0, tzinfo=timezone.utc)  # Tuesday evening

        # H4 OHLCV (2h old), H4 Ind (2h old), D1 OHLCV (18.5h old), D1 Ind (18.5h old)
        timestamps = [
            now - timedelta(hours=2.0),  # H4 OHLCV
            now - timedelta(hours=2.0),  # H4 Ind
            now - timedelta(hours=18.5),  # D1 OHLCV (18.5h old -> valid under 32h limit!)
            now - timedelta(hours=18.5),  # D1 Ind
        ]

        def side_effect(*args, **kwargs):
            mock_result = MagicMock()
            mock_result.scalar_one_or_none.return_value = timestamps.pop(0) if timestamps else None
            return mock_result

        mock_session.execute.side_effect = side_effect

        with patch("monika.core.primitives.clock.now", return_value=now):
            res = await check_data_coherence(mock_session, "XBRUSD")
            assert res["coherent"] is True
            assert len(res["issues"]) == 0

    @pytest.mark.asyncio
    async def test_check_data_coherence_d1_fresh_at_35_9h(self):
        """Verify D1 data is valid at 35.9h (e.g. Friday 18:52 WIB / 11:52 UTC from Thursday open)."""
        mock_session = create_mock_async_session()
        now = datetime(2026, 9, 25, 11, 52, 18, tzinfo=timezone.utc)  # Friday

        # H4 fresh (2h), D1 fresh under 48h (35.9h)
        timestamps = [
            now - timedelta(hours=2.0),  # H4 OHLCV
            now - timedelta(hours=2.0),  # H4 Ind
            now - timedelta(hours=35.9),  # D1 OHLCV (35.9h -> valid under 48h!)
            now - timedelta(hours=35.9),  # D1 Ind
        ]

        def side_effect(*args, **kwargs):
            mock_result = MagicMock()
            mock_result.scalar_one_or_none.return_value = timestamps.pop(0) if timestamps else None
            return mock_result

        mock_session.execute.side_effect = side_effect

        with patch("monika.core.primitives.clock.now", return_value=now):
            res = await check_data_coherence(mock_session, "XAUUSD")
            assert res["coherent"] is True
            assert len(res["issues"]) == 0

    @pytest.mark.asyncio
    async def test_check_data_coherence_d1_stale_over_48h(self):
        mock_session = create_mock_async_session()
        now = datetime(2026, 8, 25, 18, 30, 0, tzinfo=timezone.utc)  # Tuesday evening

        # H4 fresh (2h), D1 stale (52h > 48h)
        timestamps = [
            now - timedelta(hours=2.0),  # H4 OHLCV
            now - timedelta(hours=2.0),  # H4 Ind
            now - timedelta(hours=52.0),  # D1 OHLCV (stale!)
            now - timedelta(hours=52.0),  # D1 Ind
        ]

        def side_effect(*args, **kwargs):
            mock_result = MagicMock()
            mock_result.scalar_one_or_none.return_value = timestamps.pop(0) if timestamps else None
            return mock_result

        mock_session.execute.side_effect = side_effect

        with patch("monika.core.primitives.clock.now", return_value=now):
            res = await check_data_coherence(mock_session, "XBRUSD")
            assert res["coherent"] is False
            assert any("D1: OHLCV is 52.0h old" in i for i in res["issues"])

    @pytest.mark.asyncio
    async def test_check_data_coherence_indicator_desync(self):
        mock_session = create_mock_async_session()
        now = datetime(2026, 8, 25, 12, 0, 0, tzinfo=timezone.utc)

        # H4 OHLCV (1h old), H4 Ind (6h old -> 5h diff > 4.5h allowed desync)
        timestamps = [
            now - timedelta(hours=1.0),  # H4 OHLCV
            now - timedelta(hours=6.0),  # H4 Ind (desync!)
            now - timedelta(hours=12.0),  # D1 OHLCV
            now - timedelta(hours=12.0),  # D1 Ind
        ]

        def side_effect(*args, **kwargs):
            mock_result = MagicMock()
            mock_result.scalar_one_or_none.return_value = timestamps.pop(0) if timestamps else None
            return mock_result

        mock_session.execute.side_effect = side_effect

        with patch("monika.core.primitives.clock.now", return_value=now):
            res = await check_data_coherence(mock_session, "EURUSD")
            assert res["coherent"] is False
            assert any("differs from OHLCV" in i for i in res["issues"])

    @pytest.mark.asyncio
    async def test_validate_macro_freshness_monday_morning_and_afternoon(self):
        """Verify Friday close macro data (VIX, DXY, Yields) is valid on Monday morning & afternoon."""
        mock_session = create_mock_async_session()
        # Monday 07:00 WIB (00:00 UTC) -> Friday midnight UTC is 3.0 days old
        monday_morning = datetime(2026, 8, 31, 0, 3, 52, tzinfo=timezone.utc)
        friday_dt = datetime(2026, 8, 28, 0, 0, 0, tzinfo=timezone.utc)

        # 1: OHLCV, 2: Ind, 3: News, 4: Calendar, 5: VIX, 6: Yield, 7: DXY, 8: COT, 9: FedWatch
        execute_side_effects = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=monday_morning - timedelta(hours=1))),  # OHLCV
            MagicMock(scalar_one_or_none=MagicMock(return_value=monday_morning - timedelta(hours=1))),  # Ind
            MagicMock(scalar_one_or_none=MagicMock(return_value=monday_morning - timedelta(hours=1))),  # News
            MagicMock(scalar_one_or_none=MagicMock(return_value=monday_morning - timedelta(hours=2))),  # Calendar
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_dt)),  # VIX (3.0d old)
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_dt)),  # Yield (3.0d old)
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_dt)),  # DXY (3.0d old)
            MagicMock(scalar_one_or_none=MagicMock(return_value=monday_morning - timedelta(days=3))),  # COT
            MagicMock(scalar_one_or_none=MagicMock(return_value=monday_morning - timedelta(days=1))),  # FedWatch
        ]
        mock_session.execute.side_effect = execute_side_effects

        with patch("monika.core.primitives.clock.now", return_value=monday_morning):
            res = await validate_data_freshness(mock_session, ["EURUSD"], ["H1"])
            assert res["ready"] is True
            assert len(res["warnings"]) == 0
            assert len(res["errors"]) == 0

    @pytest.mark.asyncio
    async def test_validate_macro_freshness_wednesday_stale_detection(self):
        """Verify Friday close macro data is flagged as stale on Wednesday (> 4.5 days old)."""
        mock_session = create_mock_async_session()
        wednesday = datetime(2026, 9, 2, 12, 0, 0, tzinfo=timezone.utc)
        friday_dt = datetime(2026, 8, 28, 0, 0, 0, tzinfo=timezone.utc)  # 5.5 days old

        execute_side_effects = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=wednesday - timedelta(hours=1))),  # OHLCV
            MagicMock(scalar_one_or_none=MagicMock(return_value=wednesday - timedelta(hours=1))),  # Ind
            MagicMock(scalar_one_or_none=MagicMock(return_value=wednesday - timedelta(hours=1))),  # News
            MagicMock(scalar_one_or_none=MagicMock(return_value=wednesday - timedelta(hours=2))),  # Calendar
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_dt)),  # Stale VIX
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_dt)),  # Stale Yield
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_dt)),  # Stale DXY
            MagicMock(scalar_one_or_none=MagicMock(return_value=wednesday - timedelta(days=3))),  # COT
            MagicMock(scalar_one_or_none=MagicMock(return_value=wednesday - timedelta(days=1))),  # FedWatch
        ]
        mock_session.execute.side_effect = execute_side_effects

        with patch("monika.core.primitives.clock.now", return_value=wednesday):
            res = await validate_data_freshness(mock_session, ["EURUSD"], ["H1"])
            warnings_str = " ".join(res["warnings"])
            assert "VIX data is 5.5 days old (stale)" in warnings_str
            assert "Treasury yield data is 5.5 days old (stale)" in warnings_str
            assert "DXY data is 5.5 days old (stale)" in warnings_str

    @pytest.mark.asyncio
    async def test_validate_w1_candle_freshness_friday(self):
        """Verify 128.9h old W1 bar on Friday is valid under 192.0h threshold."""
        mock_session = create_mock_async_session()
        # Friday 12:54 UTC
        friday_now = datetime(2026, 10, 9, 12, 54, 0, tzinfo=timezone.utc)
        # Monday 00:00 UTC (128.9h old W1 open)
        w1_bar_open = friday_now - timedelta(hours=128.9)

        execute_side_effects = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=w1_bar_open)),  # XAUUSD W1 OHLCV
            MagicMock(scalar_one_or_none=MagicMock(return_value=w1_bar_open)),  # XAUUSD W1 Indicator
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_now - timedelta(hours=1))),  # News
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_now - timedelta(hours=2))),  # Calendar
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_now - timedelta(hours=12))),  # VIX
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_now - timedelta(days=1))),  # Yield
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_now - timedelta(days=1))),  # DXY
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_now - timedelta(days=3))),  # COT
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_now - timedelta(days=1))),  # FedWatch
        ]
        mock_session.execute.side_effect = execute_side_effects

        with patch("monika.core.primitives.clock.now", return_value=friday_now):
            res = await validate_data_freshness(mock_session, ["XAUUSD"], ["W1"])
            assert res["ready"] is True
            assert len(res["errors"]) == 0

    @pytest.mark.asyncio
    async def test_validate_reopen_window_sunday_night_freshness(self):
        """Verify Friday close H4 (52.6h) and D1 (70.6h) are valid during Sunday market reopen window (22:35 UTC)."""
        mock_session = create_mock_async_session()
        # Sunday 22:35 UTC
        sunday_reopen = datetime(2026, 11, 8, 22, 35, 30, tzinfo=timezone.utc)
        # Friday 18:00 UTC (H4 bar) and Friday 00:00 UTC (D1 bar)
        friday_h4_close = datetime(2026, 11, 6, 18, 0, 0, tzinfo=timezone.utc)
        friday_d1_close = datetime(2026, 11, 6, 0, 0, 0, tzinfo=timezone.utc)

        execute_side_effects = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_h4_close)),  # AUDUSD H4 OHLCV (52.6h old)
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_d1_close)),  # AUDUSD D1 OHLCV (70.6h old)
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_h4_close)),  # AUDUSD H4 Indicator (52.6h old)
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_d1_close)),  # AUDUSD D1 Indicator (70.6h old)
            MagicMock(scalar_one_or_none=MagicMock(return_value=sunday_reopen - timedelta(hours=1))),  # News
            MagicMock(scalar_one_or_none=MagicMock(return_value=sunday_reopen + timedelta(days=2))),  # Calendar
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_d1_close.date())),  # VIX
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_d1_close.date())),  # Yield
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_d1_close.date())),  # DXY
            MagicMock(scalar_one_or_none=MagicMock(return_value=friday_d1_close.date())),  # COT
            MagicMock(scalar_one_or_none=MagicMock(return_value=sunday_reopen - timedelta(hours=2))),  # FedWatch
        ]
        mock_session.execute.side_effect = execute_side_effects

        with patch("monika.core.primitives.clock.now", return_value=sunday_reopen):
            res = await validate_data_freshness(mock_session, ["AUDUSD"], ["H4", "D1"])
            assert res["ready"] is True
            assert len(res["errors"]) == 0
