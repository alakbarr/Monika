from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.calculators.macro_regime_grounding import (
    _dedupe_rows_by_day,
    compute_macro_regime_pillars,
)
from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler
from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
from monika.application.validation.data_validator import (
    check_data_coherence,
    is_spread_acceptable,
    validate_data_freshness,
)
from monika.core.validation.market_calendar import is_regional_index_market_closed
from tests.conftest import create_mock_async_session


def test_macro_grounding_dedupes_intraday_and_normalizes_hy_oas_bps_vs_pct():
    d_latest = datetime(2026, 11, 26, 14, 30, tzinfo=timezone.utc)
    d_same_day_naive = datetime(2026, 11, 26, 8, 0)
    d_prev = datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc)

    deduped = _dedupe_rows_by_day(
        [
            {"record_date": d_latest, "value": 377.0},
            {"record_date": d_same_day_naive, "value": 377.0},
            {"record_date": d_prev, "value": 323.0},
        ]
    )
    assert len(deduped) == 2
    assert [r["value"] for r in deduped] == [377.0, 323.0]

    # BPS-scale ICE_BOFA_HY_OAS (+54 bps >= 35 bps) triggers RK_CREDIT_STRESS even with intra-day duplicates
    snap_bps = {
        "metrics": {
            "ICE_BOFA_HY_OAS": [
                {"record_date": datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc), "value": 377.0},
                {"record_date": datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc), "value": 377.0},
                {"record_date": datetime(2026, 11, 26, 6, 0, tzinfo=timezone.utc), "value": 377.0},
                {"record_date": datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc), "value": 323.0},
            ],
            "FED_NET_LIQUIDITY": [
                {"record_date": datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc), "value": 5829.65},
                {"record_date": datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc), "value": 5824.51},
            ],
        }
    }
    res_bps = compute_macro_regime_pillars(snap_bps, asset_class="EQUITIES")
    assert "RK_CREDIT_STRESS" in res_bps["allowed_rk_tags"]

    # Legacy percentage-point HY_OAS (+0.40 >= 0.35) also triggers RK_CREDIT_STRESS
    snap_pct = {
        "metrics": {
            "HY_OAS": [
                {"record_date": datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc), "value": 3.80},
                {"record_date": datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc), "value": 3.40},
            ]
        }
    }
    res_pct = compute_macro_regime_pillars(snap_pct, asset_class="EQUITIES")
    assert "RK_CREDIT_STRESS" in res_pct["allowed_rk_tags"]


def test_regional_index_market_calendar_windows():
    # Non-regional index -> always False
    assert is_regional_index_market_closed("US500", datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)) is False
    # Weekend -> True for regional indices
    assert is_regional_index_market_closed("EU50", datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)) is True
    # EU50/FR40: open 07-21 UTC, closed 21-07 UTC
    assert is_regional_index_market_closed("EU50", datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)) is True
    assert is_regional_index_market_closed("FR40", datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)) is False
    # HK50: open 01-04 & 05-17 UTC, lunch break 04:00 UTC closed, overnight 20:00 UTC closed
    assert is_regional_index_market_closed("HK50", datetime(2026, 11, 30, 2, 0, tzinfo=timezone.utc)) is False
    assert is_regional_index_market_closed("HK50", datetime(2026, 11, 30, 4, 30, tzinfo=timezone.utc)) is True
    assert is_regional_index_market_closed("HK50", datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)) is True


@pytest.mark.asyncio
async def test_data_validator_regional_closed_bounded_cap_and_fail_closed():
    sess = create_mock_async_session()
    # Monday 04:00 UTC -> EU50 closed, Friday 20:00 UTC bar is 56h old (within 64h cap)
    mon_pre_open = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
    fri_close = datetime(2026, 11, 27, 20, 0, tzinfo=timezone.utc)
    stale_bar = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)  # >64h old -> must fail closed!

    from monika.domain.ports.calibration_validation_store_port import MacroFreshnessTimestamps

    mock_repo = AsyncMock()
    mock_repo.get_latest_ohlcv_timestamp.return_value = fri_close
    mock_repo.get_latest_indicator_timestamp.return_value = fri_close
    mock_repo.get_macro_freshness_timestamps.return_value = MacroFreshnessTimestamps(
        latest_news=mon_pre_open,
        latest_calendar=mon_pre_open,
        latest_vix=mon_pre_open,
        latest_yield=mon_pre_open,
        latest_dxy=mon_pre_open,
        latest_cot=mon_pre_open,
        latest_fedwatch=mon_pre_open,
    )

    with patch("monika.core.primitives.clock.now", return_value=mon_pre_open):
        ok_res = await validate_data_freshness(
            sess, symbols=["EU50"], timeframes=["H1", "D1"], as_of=mon_pre_open, store=mock_repo
        )
        assert ok_res["ready"] is True
        assert ok_res["errors"] == []

        coh_ok = await check_data_coherence(sess, "EU50", store=mock_repo)
        assert coh_ok["coherent"] is True

        # Exceeding 64h cap MUST still fail closed even while regional market is closed
        mock_repo.get_latest_ohlcv_timestamp.return_value = stale_bar
        mock_repo.get_latest_indicator_timestamp.return_value = stale_bar
        fail_res = await validate_data_freshness(
            sess, symbols=["EU50"], timeframes=["H1"], as_of=mon_pre_open, store=mock_repo
        )
        assert fail_res["ready"] is False
        assert any("EU50/H1 OHLCV" in e for e in fail_res["errors"])
        assert any("EU50/H1 Indicator" in e for e in fail_res["errors"])

        # Midweek overnight (Tuesday 22:00 UTC) cap is 16h -> 20h old fails closed
        tue_night = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc)
        old_midweek = tue_night - timedelta(hours=20)
        mock_repo.get_latest_ohlcv_timestamp.return_value = old_midweek
        mock_repo.get_latest_indicator_timestamp.return_value = old_midweek
        mid_fail = await validate_data_freshness(
            sess, symbols=["EU50"], timeframes=["H1"], as_of=tue_night, store=mock_repo
        )
        assert mid_fail["ready"] is False

    # Also verify spread sanity fallback via ASSET_FRICTION_PROFILE (non-typical_spreads symbol)
    assert is_spread_acceptable("EU50", 5000.0, 5000.5) is True


@pytest.mark.asyncio
async def test_market_data_scheduler_schmitt_h1_to_d1_fallback_and_both_nan():
    sched = MarketDataScheduler(settings={"trading": {"asset_universe": ["EURUSD", "XAUUSD"]}})
    now_utc = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
    sess = create_mock_async_session()

    # Build 20 bars for EURUSD & XAUUSD
    rows_20 = []
    for i in range(20):
        ts = now_utc - timedelta(days=20 - i)
        rows_20.append(("EURUSD", ts, 1.10 + i * 0.001))
        rows_20.append(("XAUUSD", ts, 2600.0 + i * 2.0))

    mock_store = AsyncMock()
    mock_store.fetch_recent_closes_for_regime.return_value = rows_20

    # Case A: H1 returns NaN density -> falls through to D1 (finite density)
    fake_detector = MagicMock()
    fake_detector.compute_edge_density.side_effect = [float("nan"), 0.42]
    fake_detector.update.return_value = MagicMock(value="NORMAL")
    fake_detector.last_density = 0.42

    with (
        patch("monika.application.bootstrap.resolve_port", return_value=mock_store),
        patch("monika.domain.indicators.regime_detector.get_schmitt_regime_detector", return_value=fake_detector),
    ):
        info = await sched._refresh_schmitt_regime(sess, ["EURUSD", "XAUUSD"], now_utc)
    assert info is not None
    assert info["timeframe"] == "D1"
    assert info["density"] == 0.42

    # Case B: Both H1 and D1 return NaN -> falls back to fail-closed fallback_candidate update
    fake_detector_nan = MagicMock()
    fake_detector_nan.compute_edge_density.return_value = float("nan")
    fake_detector_nan.update.return_value = MagicMock(value="HIGH_VOL")
    fake_detector_nan.last_density = 0.0

    with (
        patch("monika.application.bootstrap.resolve_port", return_value=mock_store),
        patch("monika.domain.indicators.regime_detector.get_schmitt_regime_detector", return_value=fake_detector_nan),
    ):
        info_fb = await sched._refresh_schmitt_regime(sess, ["EURUSD", "XAUUSD"], now_utc)
    assert info_fb is not None
    assert info_fb["state"] == "HIGH_VOL"
    fake_detector_nan.update.assert_called_once()

    # Case C: H1 sparse-column edge case (1 always-on symbol + 3 disjoint session symbols -> filtered_df.shape[1] < 2)
    rows_sparse = []
    for i in range(24):
        ts = now_utc - timedelta(hours=24 - i)
        rows_sparse.append(("BTCUSD", ts, 90000.0 + i * 10.0))
        partner = ("EU50", "HK50", "FR40")[i // 8]
        rows_sparse.append((partner, ts, 5000.0 + i * 2.0))
    mock_store.fetch_recent_closes_for_regime.return_value = rows_sparse
    fake_detector_c = MagicMock()
    fake_detector_c.compute_edge_density.return_value = 0.25
    fake_detector_c.update.return_value = MagicMock(value="DIVERSIFIED")
    fake_detector_c.last_density = 0.25
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=mock_store),
        patch("monika.domain.indicators.regime_detector.get_schmitt_regime_detector", return_value=fake_detector_c),
    ):
        info_c = await sched._refresh_schmitt_regime(sess, ["BTCUSD", "EU50", "HK50", "FR40"], now_utc)
    assert info_c is not None and info_c["assets"] == 4


@pytest.mark.asyncio
async def test_market_data_scheduler_tier2_cold_start_catchup_branches():
    now_utc = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)  # Outside NYSE open/close slot
    base_cfg = {
        "trading": {
            "asset_universe": ["EURUSD"],
            "quant_universe": ["AAPL", "NVDA"],
        }
    }

    async def _run_sync(sample_rows, *, raise_probe: bool = False):
        sched = MarketDataScheduler(settings=base_cfg)
        sess = create_mock_async_session()

        mock_store = AsyncMock()
        if raise_probe:
            mock_store.fetch_recent_closes_for_regime.side_effect = RuntimeError("probe fail")
        else:
            mock_store.fetch_recent_closes_for_regime.return_value = sample_rows

        mock_mt5 = AsyncMock()
        mock_mt5.ensure_connected.return_value = True
        mock_mt5.fetch_and_save_all.return_value = {"AAPL": 5}
        mock_mt5.get_current_price.return_value = None
        sched._mt5 = mock_mt5

        class _FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now_utc

        with (
            patch("monika.application.scheduler.market_data_scheduler.datetime", _FixedDatetime),
            patch("monika.application.bootstrap.resolve_port", return_value=mock_store),
            patch("monika.application.scheduler.market_data_scheduler.TechnicalIndicatorCalculator") as mock_calc_cls,
            patch("monika.application.scheduler.market_data_scheduler.MarketStructureAnalyzer") as mock_ms_cls,
        ):
            mock_calc_cls.return_value.compute_all_symbols = AsyncMock(return_value={"AAPL": 1})
            mock_ms_cls.return_value.analyze_all = AsyncMock(return_value={"EURUSD": {"swings": 1}})
            summary = await sched.sync_now(session=sess)
        return sched, summary

    # 1. Empty sample rows -> triggers cold-start Tier-2 catch-up
    sched_empty, sum_empty = await _run_sync([])
    assert sched_empty._last_quant_d1_sync_slot == (now_utc.date().isoformat(), "cold_start_catchup")
    assert "tier2_quant" in sum_empty

    # 2. Stale (>96h old, naive datetime) -> triggers cold-start Tier-2 catch-up
    stale_naive = (now_utc - timedelta(hours=120)).replace(tzinfo=None)
    sched_stale, sum_stale = await _run_sync([("AAPL", stale_naive, 220.0)])
    assert sched_stale._last_quant_d1_sync_slot == (now_utc.date().isoformat(), "cold_start_catchup")
    assert "tier2_quant" in sum_stale

    # 3. Fresh (<=96h old) -> skips Tier-2 catch-up
    fresh_aware = now_utc - timedelta(hours=12)
    sched_fresh, sum_fresh = await _run_sync([("AAPL", fresh_aware, 220.0)])
    assert sched_fresh._last_quant_d1_sync_slot is None
    assert "tier2_quant" not in sum_fresh

    # 4. Probe exception -> logged and skipped gracefully
    sched_err, sum_err = await _run_sync([], raise_probe=True)
    assert sched_err._last_quant_d1_sync_slot is None
    assert "tier2_quant" not in sum_err


@pytest.mark.asyncio
async def test_macro_data_scheduler_eia_downtime_catchup_outside_wed_thu():
    # Monday UTC (weekday == 0) is outside Wed/Thu (2, 3), so is_stale() is consulted
    mon_dt = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
    sched = MacroDataScheduler(settings={"data_sources": {"fred": {"api_key": "k"}}})

    eia_fetcher = AsyncMock()
    eia_fetcher.is_stale = AsyncMock(return_value=True)
    eia_fetcher.fetch = AsyncMock(return_value={"status": "ok", "barrels": 425.0})

    def _create_fetcher(name: str, session, settings=None):
        if name == "eia_oil":
            return eia_fetcher
        stub = AsyncMock()
        stub.fetch = AsyncMock(return_value={})
        stub.fetch_all = AsyncMock(return_value={})
        stub.fetch_all_yields = AsyncMock(return_value={})
        stub.fetch_and_store_liquidity = AsyncMock(return_value={})
        stub.fetch_and_store_credit_and_money_market = AsyncMock(return_value=[])
        stub.fetch_and_store_treasury_auction = AsyncMock(return_value={})
        stub.ingest_and_persist = AsyncMock(return_value={"events_count": 5, "sentiment_bias": "NEUTRAL"})
        stub.evaluate_and_route = AsyncMock(return_value=0)
        return stub

    fake_ingestion = MagicMock()
    fake_ingestion.create_macro_fetcher.side_effect = _create_fetcher

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__.return_value = create_mock_async_session()
    mock_ctx.__aexit__.return_value = False

    with (
        patch(
            "monika.application.scheduler.macro_data_scheduler.datetime",
            MagicMock(now=MagicMock(return_value=mon_dt)),
        ),
        patch("monika.application.scheduler.macro_data_scheduler.get_session", return_value=mock_ctx),
        patch("monika.application.bootstrap.resolve_port", return_value=fake_ingestion),
    ):
        res = await sched.refresh_macro_data()

    eia_fetcher.is_stale.assert_awaited_once_with(max_age_days=7.0)
    assert res["eia_oil"] == {"status": "ok", "barrels": 425.0}
    assert res["prediction_market"]["events_count"] == 5
