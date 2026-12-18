"""Tests for adaptive incremental OHLCV sync, deeper RingBuffer reseeding, and mid-chunk rollback."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.prefetch.news_digest.verification_escalation import (
    _NewsClassificationEscalationComponent,
)
from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
from monika.domain.market.candle_ring_buffer import CandleRingBuffer, RingBufferHub
from tests.conftest import create_mock_async_session


def test_candle_ring_buffer_atomic_deeper_reseed() -> None:
    buf = CandleRingBuffer(capacity=100)
    t_end = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)

    def _mk_bars(n: int) -> list[dict[str, Any]]:
        out = []
        for i in range(n - 1, -1, -1):
            ts = int(t_end.timestamp()) - i * 3600
            out.append(
                {
                    "canonical_timestamp": ts,
                    "open": 2650.0,
                    "high": 2652.0,
                    "low": 2648.0,
                    "close": 2651.0,
                    "volume": 100.0,
                }
            )
        return out

    # Partial 1-bar pre-seed (e.g. from single-bar update before cold start)
    buf.append_bulk(_mk_bars(1))
    assert len(buf) == 1

    # Without allow_deeper_reseed, historical bars are skipped
    buf.append_bulk(_mk_bars(10), allow_deeper_reseed=False)
    assert len(buf) == 1

    # With allow_deeper_reseed=True, buffer is atomically rebuilt with full history
    buf.append_bulk(_mk_bars(10), allow_deeper_reseed=True)
    assert len(buf) == 10

    # Deeper bars that don't extend older than oldest_buf_ts do NOT clear buffer
    buf.append_bulk(_mk_bars(10), allow_deeper_reseed=True)
    assert len(buf) == 10
    newer_12 = [
        {
            "canonical_timestamp": int(t_end.timestamp()) + i * 3600,
            "open": 2650.0,
            "high": 2652.0,
            "low": 2648.0,
            "close": 2651.0,
            "volume": 100.0,
        }
        for i in range(1, 13)
    ]
    buf.append_bulk(newer_12, allow_deeper_reseed=True)
    assert len(buf) == 22


@pytest.mark.asyncio
async def test_adaptive_ohlcv_sync_gap_healing_and_midchunk_rollback(caplog: pytest.LogCaptureFixture) -> None:
    RingBufferHub.get_instance().clear_all()
    try:
        base_now = datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)
        hub = RingBufferHub.get_instance()

        # 1. Legacy mode (incremental_ohlcv_sync=False) requests 300 for all pairs
        sched_off = MarketDataScheduler(
            settings={
                "trading": {
                    "asset_universe": ["XAUUSD"],
                    "mt5": {"timeframes": ["M15", "W1"], "incremental_ohlcv_sync": False},
                }
            }
        )
        c_off, map_off = sched_off._compute_adaptive_counts(["XAUUSD"], base_now)
        assert c_off == 300 and map_off is None

        # 2. Adaptive mode: cold start requests 300 for M15/H1/H4/D1 and 150 for W1
        cfg = {
            "trading": {
                "asset_universe": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "XAUGBP"],
                "mt5": {"timeframes": ["M15", "W1"], "incremental_ohlcv_sync": True, "w1_cold_start_bars": 150},
            }
        }
        seen_calls: list[dict[str, Any]] = []

        async def _fake_fetch(
            _sess: Any,
            *,
            symbols: list[str],
            timeframes: list[str],
            count: int,
            counts_by_pair: dict[tuple[str, str], int],
        ) -> dict[str, int]:
            seen_calls.append({"symbols": list(symbols), "count": count, "counts": dict(counts_by_pair)})
            if "XAUGBP" in symbols:
                raise TimeoutError()
            out: dict[str, int] = {}
            for s in symbols:
                for tf in timeframes:
                    step = 900 if tf == "M15" else 604800
                    ts = (int(base_now.timestamp()) // step) * step
                    hub.get_buffer(s, tf).append_bulk(
                        [
                            {
                                "canonical_timestamp": ts,
                                "open": 1.1,
                                "high": 1.2,
                                "low": 1.0,
                                "close": 1.15,
                                "volume": 10.0,
                            }
                        ],
                        allow_deeper_reseed=True,
                    )
                    out[f"{s}/{tf}"] = 1
            return out

        mock_mt5 = MagicMock()
        mock_mt5.ensure_connected = AsyncMock(return_value=True)
        mock_mt5.fetch_and_save_all = _fake_fetch
        mock_mt5.get_current_price = AsyncMock(return_value=None)

        sched = MarketDataScheduler(settings=cfg, mt5_client=mock_mt5)
        mock_sess = create_mock_async_session()
        mock_sess.rollback = AsyncMock()

        with (
            patch("monika.application.scheduler.market_data_scheduler.get_session") as mock_gs,
            patch("monika.application.scheduler.market_data_scheduler.is_forex_market_closed", return_value=False),
            patch("monika.application.scheduler.market_data_scheduler.TechnicalIndicatorCalculator") as mock_ti,
            patch("monika.application.scheduler.market_data_scheduler.MarketStructureAnalyzer") as mock_ms,
            caplog.at_level(logging.WARNING, logger="TradingAgent.MarketDataScheduler"),
        ):
            mock_gs.return_value.__aenter__.return_value = mock_sess
            mock_ti.return_value = AsyncMock(compute_all_symbols=AsyncMock(return_value={}))
            mock_ms.return_value = AsyncMock(analyze_all=AsyncMock(return_value={}))

            res1 = await sched.sync_now()

        assert res1["status"] == "success"
        # Chunk 1 succeeded (300 for M15, 150 for W1)
        assert seen_calls[0]["counts"][("EURUSD", "M15")] == 300
        assert seen_calls[0]["counts"][("EURUSD", "W1")] == 150
        # Chunk 2 timed out -> rolled back cleanly and did NOT mark XAUGBP warmed!
        mock_sess.rollback.assert_awaited_once()
        assert ("XAUGBP", "M15") not in sched._warmed_pairs
        assert ("EURUSD", "M15") in sched._warmed_pairs
        assert ("EURUSD", "W1") in sched._warmed_pairs

        # 3. Steady-state 3 minutes later: warmed pairs drop to 5 bars, un-warmed XAUGBP still requests 300/150
        t_steady = base_now + timedelta(minutes=3)
        c_c1, map_c1 = sched._compute_adaptive_counts(["EURUSD"], t_steady)
        assert c_c1 == 5 and map_c1 == {("EURUSD", "M15"): 5, ("EURUSD", "W1"): 5}

        # 4. 8-hour outage heals 32 missed M15 bars (+ 4 overlap = 36)
        t_outage = base_now + timedelta(hours=8)
        c_out, map_out = sched._compute_adaptive_counts(["EURUSD"], t_outage)
        assert map_out is not None and map_out[("EURUSD", "M15")] >= 36

        # 5. Legacy fetch_and_save_all without counts_by_pair + cleanup exception branch + inspect.signature ValueError branch
        def _legacy_fetch(_s: Any, *, symbols: list[str], timeframes: list[str], count: int) -> Any:
            async def _coro() -> dict[str, int]:
                raise RuntimeError("boom")

            return _coro()

        mock_mt5_legacy = SimpleNamespace(
            ensure_connected=AsyncMock(return_value=True),
            fetch_and_save_all=_legacy_fetch,
        )
        sched_leg = MarketDataScheduler(
            settings={"trading": {"asset_universe": ["EURUSD"], "mt5": {"timeframes": ["M15"]}}},
            mt5_client=mock_mt5_legacy,
        )
        bad_sess = SimpleNamespace(rollback=lambda: (_ for _ in ()).throw(RuntimeError("rb fail")))
        with (
            patch("monika.application.scheduler.market_data_scheduler.is_forex_market_closed", return_value=False),
            patch("monika.application.scheduler.market_data_scheduler.TechnicalIndicatorCalculator") as mock_ti2,
            patch("monika.application.scheduler.market_data_scheduler.MarketStructureAnalyzer") as mock_ms2,
            patch(
                "monika.application.scheduler.market_data_scheduler.inspect.signature", side_effect=ValueError("no sig")
            ),
        ):
            mock_ti2.return_value = AsyncMock(compute_all_symbols=AsyncMock(return_value={}))
            mock_ms2.return_value = AsyncMock(analyze_all=AsyncMock(return_value={}))
            res_leg = await sched_leg.sync_now(session=bad_sess)
            assert res_leg["status"] == "success"
            sync_rb = MagicMock(return_value=None)
            res_sync = await sched_leg.sync_now(session=SimpleNamespace(rollback=sync_rb))
            assert res_sync["status"] == "success"
            sync_rb.assert_called_once()
            res_norb = await sched_leg.sync_now(session=SimpleNamespace())
            assert res_norb["status"] == "success"
    finally:
        RingBufferHub.get_instance().clear_all()


@pytest.mark.asyncio
async def test_verification_escalation_formats_blank_timeout_error(caplog: pytest.LogCaptureFixture) -> None:
    class _Host(_NewsClassificationEscalationComponent):
        def __init__(self) -> None:
            self.settings: dict[str, Any] = {}
            self._classification_escalation = SimpleNamespace(classify_json=AsyncMock(side_effect=TimeoutError()))

        def _resolve_news_call_timeout(self) -> float:
            return 5.0

    host = _Host()
    news_item = SimpleNamespace(id=1, title="Test", summary="Summary", fetched_at=datetime.now(timezone.utc))
    with caplog.at_level(logging.WARNING, logger="TradingAgent.NewsDigest"):
        res = await host._escalate_low_confidence_items(None, [({}, news_item)], datetime.now(timezone.utc))
    assert res == {}
    assert any("TimeoutError" in r.message for r in caplog.records)


def test_mark_chunk_warmed_excludes_failed_keys_even_when_ring_buffer_has_bar() -> None:
    RingBufferHub.get_instance().clear_all()
    try:
        hub = RingBufferHub.get_instance()
        hub.get_buffer("XAUGBP", "W1").append_or_update(
            timestamp=1700000000.0, open_=1.1, high=1.2, low=1.0, close=1.15, volume=10.0
        )
        hub.get_buffer("EURUSD", "W1").append_or_update(
            timestamp=1700000000.0, open_=1.1, high=1.2, low=1.0, close=1.15, volume=10.0
        )
        mock_mt5 = SimpleNamespace(_last_fetch_failed_keys={"XAUGBP/W1"})
        sched = MarketDataScheduler(
            settings={"trading": {"asset_universe": ["XAUGBP", "EURUSD"]}},
            mt5_client=mock_mt5,
        )
        sched.timeframes = ["W1"]
        sched._mark_chunk_warmed(["XAUGBP", "EURUSD"], {"XAUGBP/W1": 0, "EURUSD/W1": 5})
        assert ("EURUSD", "W1") in sched._warmed_pairs
        assert ("XAUGBP", "W1") not in sched._warmed_pairs

        # Backoff on repeated missing OHLCV across all timeframes + recovery when data arrives
        t0 = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        assert sched._is_symbol_backed_off("SOLUSD", t0) is False
        mock_mt5._last_fetch_failed_keys = {"SOLUSD/W1"}
        sched._update_symbol_ohlcv_backoff(["SOLUSD"], {"SOLUSD/W1": 0}, t0)
        assert sched._is_symbol_backed_off("SOLUSD", t0 + timedelta(minutes=1)) is True
        assert sched._is_symbol_backed_off("SOLUSD", t0 + timedelta(minutes=5)) is False
        # Escalation streak 2 (15m) & streak 3 (60m), then reset on success
        sched._update_symbol_ohlcv_backoff(["SOLUSD"], {"SOLUSD/W1": 0}, t0 + timedelta(minutes=5))
        sched._update_symbol_ohlcv_backoff(["SOLUSD"], {"SOLUSD/W1": 0}, t0 + timedelta(minutes=25))
        assert sched._is_symbol_backed_off("SOLUSD", t0 + timedelta(minutes=60)) is True
        mock_mt5._last_fetch_failed_keys = set()
        sched._update_symbol_ohlcv_backoff(["SOLUSD"], {"SOLUSD/W1": 5}, t0 + timedelta(minutes=90))
        assert sched._is_symbol_backed_off("SOLUSD", t0 + timedelta(minutes=91)) is False
    finally:
        RingBufferHub.get_instance().clear_all()
