# ==============================================================================
# File: tests/execution/test_mt5_chunked_fetch.py
# ==============================================================================

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
import numpy as np
import pytest

from monika.infrastructure.brokers.mt5.client import (
    MT5Client,
    MT5PreemptedError,
    MT5QueueExpiredError,
)


def _make_dummy_rates(start_ts: int, count: int):
    dtype = [
        ("time", "<i8"),
        ("open", "<f8"),
        ("high", "<f8"),
        ("low", "<f8"),
        ("close", "<f8"),
        ("tick_volume", "<i8"),
        ("spread", "<i4"),
        ("real_volume", "<i8"),
    ]
    arr = np.zeros(count, dtype=dtype)
    for i in range(count):
        arr[i] = (start_ts + i * 3600, 1.0800 + i * 0.0001, 1.0850, 1.0790, 1.0820, 100, 10, 0)
    return arr


@pytest.mark.asyncio
async def test_get_ohlcv_small_count_single_call():
    client = MT5Client()
    client._broker_utc_offset_seconds = 0
    client.is_connected = AsyncMock(return_value=True)
    dummy = _make_dummy_rates(1700000000, 100)

    try:
        with (
            patch("MetaTrader5.symbol_info", create=True, return_value=MagicMock(visible=True)),
            patch("MetaTrader5.symbol_select", create=True, return_value=True),
            patch("MetaTrader5.symbol_info_tick", create=True, return_value=MagicMock(time=1700000000)),
            patch("MetaTrader5.shutdown", create=True, return_value=None),
            patch("MetaTrader5.copy_rates_from_pos", create=True, return_value=dummy) as mock_copy,
        ):
            df = await client.get_ohlcv("EURUSD", "H1", count=100, chunk_size=300)

        assert df is not None
        assert len(df) == 100
        assert mock_copy.call_count == 1
        assert "close" in df.columns
        assert "volume" in df.columns
    finally:
        with patch("MetaTrader5.shutdown", create=True, return_value=None):
            await client.disconnect()


@pytest.mark.asyncio
async def test_get_ohlcv_large_count_chunked():
    client = MT5Client()
    client._broker_utc_offset_seconds = 0
    client.is_connected = AsyncMock(return_value=True)

    dummy1 = _make_dummy_rates(1700000000, 300)
    dummy2 = _make_dummy_rates(1700000000 + 300 * 3600, 200)

    try:
        with (
            patch("MetaTrader5.symbol_info", create=True, return_value=MagicMock(visible=True)),
            patch("MetaTrader5.symbol_select", create=True, return_value=True),
            patch("MetaTrader5.symbol_info_tick", create=True, return_value=MagicMock(time=1700000000)),
            patch("MetaTrader5.shutdown", create=True, return_value=None),
            patch("MetaTrader5.copy_rates_from_pos", create=True, side_effect=[dummy1, dummy2]) as mock_copy,
        ):
            df = await client.get_ohlcv("EURUSD", "H1", count=500, chunk_size=300)

        assert df is not None
        assert len(df) == 500
        assert mock_copy.call_count == 2
        assert df.iloc[0]["close"] is not None
    finally:
        with patch("MetaTrader5.shutdown", create=True, return_value=None):
            await client.disconnect()


@pytest.mark.asyncio
async def test_copy_rates_range_chunked():
    client = MT5Client()
    client._broker_utc_offset_seconds = 0
    client.is_connected = AsyncMock(return_value=True)

    d_from = datetime(2026, 1, 1, tzinfo=timezone.utc)
    d_to = datetime(2026, 1, 20, tzinfo=timezone.utc)  # 19 days -> 3 chunks (7 + 7 + 5)

    dummy1 = _make_dummy_rates(1700000000, 50)
    dummy2 = _make_dummy_rates(1700000000 + 50 * 3600, 50)
    dummy3 = _make_dummy_rates(1700000000 + 100 * 3600, 30)

    try:
        with (
            patch("MetaTrader5.symbol_info", create=True, return_value=MagicMock(visible=True)),
            patch("MetaTrader5.symbol_select", create=True, return_value=True),
            patch("MetaTrader5.copy_rates_range", create=True, side_effect=[dummy1, dummy2, dummy3]) as mock_range,
        ):
            df = await client.copy_rates_range("EURUSD", "H1", d_from, d_to, chunk_days=7)

        assert df is not None
        assert len(df) == 130
        assert mock_range.call_count == 3
    finally:
        await client.disconnect()


@pytest.mark.asyncio
async def test_get_ohlcv_retries_preempt_and_w1_timeout_and_tracks_failed_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = MT5Client()
    client._broker_utc_offset_seconds = 0
    client.is_connected = AsyncMock(return_value=True)
    dummy_w1 = _make_dummy_rates(1700000000, 52)
    seen_counts: list[int] = []
    outcomes: list[object] = [MT5PreemptedError("crit preempt"), TimeoutError("slow W1"), dummy_w1]

    async def _fake_run(_fn: object, _sym: str, _tf: int, _start: int, cnt: int, **_kw: object) -> object:
        seen_counts.append(cnt)
        nxt = outcomes.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    monkeypatch.setattr(client, "_run", _fake_run)
    try:
        df_w1 = await client.get_ohlcv("XAUGBP", "W1", count=100, chunk_size=300, timeout=18.0)
        assert df_w1 is not None and len(df_w1) == 52
        assert seen_counts == [100, 100, 52]

        # MT5QueueExpiredError propagates without retry
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=MT5QueueExpiredError("expired")))
        with pytest.raises(MT5QueueExpiredError):
            await client.get_ohlcv("EURUSD", "H1", count=50)

        # fetch_and_save_all populates _last_fetch_failed_keys on None and Exception
        monkeypatch.setattr(client, "get_ohlcv", AsyncMock(side_effect=[RuntimeError("timeout"), None]))
        sess = MagicMock(rollback=AsyncMock())
        res = await client.fetch_and_save_all(sess, ["XAUGBP", "EURUSD"], ["W1"], count=100)
        assert res == {"XAUGBP/W1": 0, "EURUSD/W1": 0}
        assert client._last_fetch_failed_keys == {"XAUGBP/W1", "EURUSD/W1"}
    finally:
        await client.disconnect()
