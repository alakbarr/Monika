from tests.conftest import create_mock_async_session
import pytest
import datetime
from unittest.mock import AsyncMock, MagicMock
from monika.application.protocol.enhanced_cds import (
    compute_spatial_cds,
    compute_task_cds,
    compute_temporal_cds,
    get_cds_thresholds,
    get_signal_threshold,
)


@pytest.mark.asyncio
async def test_compute_spatial_cds_aligned_strong_bullish():
    """Test that strong_bullish with upward price move is correctly normalized and yields 0.0 CDS."""
    session = create_mock_async_session()

    # 20 H4 bars with upward move: first_close=1.2000, last_close=1.2100 (+0.83% move)
    bars = []
    for i in range(20):
        bar = MagicMock()
        bar.close = 1.2000 + (i * 0.0005)
        bar.timestamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=(20 - i) * 4)
        bars.append(bar)

    mock_result = MagicMock()
    # reversed in implementation: bars ordered by timestamp desc, so first returned is latest
    mock_result.scalars.return_value.all.return_value = list(reversed(bars))
    session.execute.return_value = mock_result

    brief_currency_bias = {"GBP": "strong_bullish", "USD": "neutral"}
    cds = await compute_spatial_cds(session, "GBPUSD", brief_currency_bias)

    # Since GBP is strong_bullish (normalized to bullish) and price moved up (bullish), CDS must be 0.0
    assert cds == 0.0


@pytest.mark.asyncio
async def test_compute_spatial_cds_divergent_strong_bullish():
    """Test that strong_bullish with downward price move yields divergence (> 0.0 CDS)."""
    session = create_mock_async_session()

    # 20 H4 bars with downward move: first_close=1.2100, last_close=1.2000 (-0.83% move)
    bars = []
    for i in range(20):
        bar = MagicMock()
        bar.close = 1.2100 - (i * 0.0005)
        bar.timestamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=(20 - i) * 4)
        bars.append(bar)

    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = list(reversed(bars))
    session.execute.return_value = mock_result

    brief_currency_bias = {"GBP": "strong_bullish", "USD": "neutral"}
    cds = await compute_spatial_cds(session, "GBPUSD", brief_currency_bias)

    # Since GBP is strong_bullish (bullish) but price moved down (bearish), CDS must be > 0.0
    assert cds > 0.0


@pytest.mark.asyncio
async def test_compute_task_cds():
    session = create_mock_async_session()

    # Test with < 3 analyses
    mock_res_empty = MagicMock()
    mock_res_empty.scalars.return_value.all.return_value = []
    session.execute.return_value = mock_res_empty
    task_cds = await compute_task_cds(session, "GBPUSD", "buy")
    assert task_cds == 0.0

    # Test with 3 consecutive waits (decaying penalty starts at 0.25)
    mock_analyses_3 = [
        MagicMock(decision="wait"),
        MagicMock(decision="wait"),
        MagicMock(decision="wait"),
    ]
    mock_res_3 = MagicMock()
    mock_res_3.scalars.return_value.all.return_value = mock_analyses_3
    session.execute.return_value = mock_res_3
    task_cds_3 = await compute_task_cds(session, "GBPUSD", "buy")
    assert task_cds_3 == 0.25

    # Test with 5 consecutive waits (decaying: 0.25 - 2*0.05 = 0.15)
    mock_analyses_5 = [
        MagicMock(decision="wait"),
        MagicMock(decision="wait"),
        MagicMock(decision="wait"),
        MagicMock(decision="wait"),
        MagicMock(decision="wait"),
    ]
    mock_res_5 = MagicMock()
    mock_res_5.scalars.return_value.all.return_value = mock_analyses_5
    session.execute.return_value = mock_res_5
    task_cds_5 = await compute_task_cds(session, "GBPUSD", "buy")
    assert round(task_cds_5, 2) == 0.15


def test_get_cds_thresholds():
    thresholds = get_cds_thresholds()
    assert thresholds["warning"] == 0.35
    assert thresholds["sync_trigger"] == 0.50
    assert thresholds["block_buysell"] == 0.65
    assert thresholds["abort_all"] == 0.75


def test_get_signal_threshold():
    assert get_signal_threshold("GBPUSD") == 0.005
    assert get_signal_threshold("BTCUSD") == 0.015
    assert get_signal_threshold("XAUUSD") == 0.008


@pytest.mark.asyncio
async def test_compute_task_cds_pre_analysis_none():
    session = create_mock_async_session()
    # In pre-analysis stage before decision is formed, current_decision is None
    task_cds = await compute_task_cds(session, "XAUUSD", current_decision=None)
    assert task_cds == 0.0


@pytest.mark.asyncio
async def test_compute_spatial_cds_oil_mapping():
    session = create_mock_async_session()
    # 20 H4 bars with downward move: first=80.0, last=75.0 (-6.25% move)
    bars = []
    for i in range(20):
        bar = MagicMock()
        bar.close = 80.0 - (i * 0.25)
        bar.timestamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=(20 - i) * 4)
        bars.append(bar)

    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = list(reversed(bars))
    session.execute.return_value = mock_result

    # Brief output has 'OIL': 'bullish' (not 'XTI')
    brief_currency_bias = {"OIL": "bullish", "USD": "neutral"}
    cds = await compute_spatial_cds(session, "XTIUSD", brief_currency_bias)

    # Should detect divergence between OIL:bullish and price downward move
    assert cds > 0.0


@pytest.mark.asyncio
async def test_compute_temporal_cds_eod_vix_alignment():
    session = create_mock_async_session()
    from monika.core.primitives import clock

    now = datetime.datetime(2026, 11, 10, 19, 0, 0, tzinfo=datetime.timezone.utc)
    cutoff = clock.get_eod_cutoff(now)

    # OHLCV and Indicators are from 1.5 hours ago
    h4_ts = now - datetime.timedelta(hours=1.5)
    ind_ts = now - datetime.timedelta(hours=1.5)
    # Brief is 2 hours ago
    brief_ts = now - datetime.timedelta(hours=2.0)
    # VIX is from Monday EOD (which matches cutoff.date())
    vix_dt = datetime.datetime(cutoff.year, cutoff.month, cutoff.day, 0, 0, 0, tzinfo=datetime.timezone.utc)

    # Mock DB executions
    def mock_exec(stmt):
        mock_r = MagicMock()
        # Return proper timestamp depending on query target
        stmt_str = str(stmt)
        if "vix_data" in stmt_str:
            mock_r.scalar_one_or_none.return_value = vix_dt
        elif "fundamental_brief" in stmt_str:
            mock_r.scalar_one_or_none.return_value = brief_ts
        elif "technical_indicators" in stmt_str:
            mock_r.scalar_one_or_none.return_value = ind_ts
        else:
            mock_r.scalar_one_or_none.return_value = h4_ts
        return mock_r

    session.execute = AsyncMock(side_effect=mock_exec)

    # Run temporal CDS on Tuesday with is_weekend=False and explicit now
    temporal_cds = await compute_temporal_cds(session, "XAUUSD", is_weekend=False, now=now)
    # With EOD alignment, VIX lag is 0.0 and brief is in current 12h cycle -> temporal CDS must be 0.0
    assert temporal_cds == 0.0
