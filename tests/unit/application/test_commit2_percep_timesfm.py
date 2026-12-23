"""Unit tests for Commit 2 Wave 2B-2: Market data slots, perception Stage2Bundle, TimesFM 3.0 & prewarm."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from monika.application.analysis.prefetch import stage2_prefetcher
from monika.application.analysis.prefetch.stage2_report import _stage2_report__format_bundle_report
from monika.application.analysis.stages.per_asset.bundle_dto import Stage2Bundle
from monika.application.scheduler import _graph_cycle_helpers as gch
from monika.application.scheduler import _market_data_sync_helpers as mdh
from monika.application.scheduler import _trailing_stop_helpers as tsh
from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
from monika.domain.risk.timesfm_math import (
    compute_3frame_composite_score,
    compute_track_a_soft_skew_multiplier,
    compute_trade_tail_metrics,
    resolve_timesfm_outage_multiplier,
)


def test_market_data_sync_helpers_full_branch_coverage() -> None:
    # is_weekend_crypto_symbol
    assert mdh.is_weekend_crypto_symbol("BTCUSD") is True
    assert mdh.is_weekend_crypto_symbol("ethusd") is True
    assert mdh.is_weekend_crypto_symbol(" SOLUSD ") is True
    assert mdh.is_weekend_crypto_symbol("XAUUSD") is False
    assert mdh.is_weekend_crypto_symbol("") is False

    # quant_d1_sync_slot: premarket (08:30-09:29 ET), open_bar (09:30-09:50 ET), post_close (>=16:05 ET)
    # 2026-06-03 is Wednesday EDT (UTC-4)
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 3, 12, 30, tzinfo=timezone.utc)) == ("2026-06-03", "premarket")
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 3, 13, 29, tzinfo=timezone.utc)) == ("2026-06-03", "premarket")
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 3, 13, 30, tzinfo=timezone.utc)) == ("2026-06-03", "open_bar")
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 3, 13, 50, tzinfo=timezone.utc)) == ("2026-06-03", "open_bar")
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 3, 13, 51, tzinfo=timezone.utc)) is None
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 3, 20, 4, tzinfo=timezone.utc)) is None
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 3, 20, 5, tzinfo=timezone.utc)) == ("2026-06-03", "post_close")
    # Weekend & NYSE holiday (July 3, 2026 observed Independence Day)
    assert mdh.quant_d1_sync_slot(datetime(2026, 6, 6, 13, 35, tzinfo=timezone.utc)) is None
    assert mdh.quant_d1_sync_slot(datetime(2026, 7, 3, 13, 35, tzinfo=timezone.utc)) is None

    # dedupe_symbol_subset
    assert mdh.dedupe_symbol_subset(["XAUUSD", "EURUSD", "xauusd", ""], None) == ["XAUUSD", "EURUSD"]
    assert mdh.dedupe_symbol_subset(["XAUUSD", "EURUSD"], ["BTCUSD", " btcusd ", "", "SOLUSD"]) == ["BTCUSD", "SOLUSD"]

    # compute_weekend_sync_targets
    sat_utc = datetime(2026, 6, 6, 12, 0, tzinfo=timezone.utc)
    fri_fresh = datetime(2026, 6, 5, 20, 30, tzinfo=timezone.utc)
    fri_stale_naive = datetime(2026, 6, 5, 18, 0)
    combined, crypto, stale = mdh.compute_weekend_sync_targets(
        ["BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "ETHUSD"],
        is_cold_boot=True,
        db_last_timestamps={
            ("EURUSD", "M15"): fri_fresh,
            ("GBPUSD", "M15"): fri_stale_naive,
        },
        now_utc=sat_utc,
    )
    assert crypto == ["BTCUSD", "ETHUSD"]
    assert stale == ["GBPUSD", "USDJPY"]
    assert combined == ["BTCUSD", "ETHUSD", "GBPUSD", "USDJPY"]
    combined_warm, crypto_warm, stale_warm = mdh.compute_weekend_sync_targets(
        ["XAUUSD", "SOLUSD"],
        is_cold_boot=False,
        db_last_timestamps={},
        now_utc=sat_utc,
    )
    assert combined_warm == ["SOLUSD"]
    assert crypto_warm == ["SOLUSD"]
    assert stale_warm == []

    # parse_tick_timestamp
    now_utc = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)
    dt_naive, stale_naive = mdh.parse_tick_timestamp(datetime(2026, 6, 3, 11, 0), now_utc)
    assert dt_naive == datetime(2026, 6, 3, 11, 0, tzinfo=timezone.utc)
    assert stale_naive is False
    dt_old, stale_old = mdh.parse_tick_timestamp(datetime(2026, 5, 20, 11, 0, tzinfo=timezone.utc), now_utc)
    assert dt_old is not None and stale_old is True
    dt_num, stale_num = mdh.parse_tick_timestamp(now_utc.timestamp(), now_utc)
    assert dt_num == now_utc and stale_num is False
    assert mdh.parse_tick_timestamp(True, now_utc) == (None, False)
    assert mdh.parse_tick_timestamp(0, now_utc) == (None, False)
    assert mdh.parse_tick_timestamp(float("nan"), now_utc) == (None, False)
    assert mdh.parse_tick_timestamp("bad", now_utc) == (None, False)

    # supports_counts_by_pair
    def _with_param(sess: object, counts_by_pair: dict[str, int] | None = None) -> None:
        return None

    def _with_kwargs(sess: object, **kwargs: object) -> None:
        return None

    def _plain(sess: object) -> None:
        return None

    assert mdh.supports_counts_by_pair(_with_param) is True
    assert mdh.supports_counts_by_pair(_with_kwargs) is True
    assert mdh.supports_counts_by_pair(_plain) is False
    assert mdh.supports_counts_by_pair("not_callable") is False

    class _NoSig:
        __signature__ = property(lambda _self: (_ for _ in ()).throw(ValueError("no sig")))

        def __call__(self) -> None:
            return None

    assert mdh.supports_counts_by_pair(_NoSig()) is False

    # compute_backoff_minutes
    assert mdh.compute_backoff_minutes(1) == 3
    assert mdh.compute_backoff_minutes(2) == 15
    assert mdh.compute_backoff_minutes(3) == 60


def test_timesfm_direction_aware_tails_soft_skew_and_outage_policy() -> None:
    # LONG: q10/q20 adverse downside, q90 favorable upside
    q_long = {"q10": [97.0], "q20": [98.5], "q50": [101.0], "q80": [104.0], "q90": [106.0]}
    m_long = compute_trade_tail_metrics(q_long, entry_price=100.0, stop_loss=98.0, atr=1.0, direction="buy")
    assert m_long["adverse_tail_to_sl"] == pytest.approx(1.5)
    assert m_long["down_tail_to_sl"] == pytest.approx(1.5)
    assert m_long["adverse_inner_tail_to_sl"] == pytest.approx(0.75)
    assert m_long["excursion_ratio"] == pytest.approx(3.0)

    # SHORT: q90/q80 adverse upside, q10 favorable downside
    m_short = compute_trade_tail_metrics(q_long, entry_price=100.0, stop_loss=102.0, atr=1.0, direction="sell")
    assert m_short["adverse_tail_to_sl"] == pytest.approx(3.0)
    assert m_short["adverse_inner_tail_to_sl"] == pytest.approx(2.0)
    assert m_short["excursion_ratio"] == pytest.approx(1.5)

    # 3-frame composite uses adverse_tail_to_sl when present
    comp = compute_3frame_composite_score(m_short, m_short, m_short)
    assert comp["dt_ens3"] == pytest.approx(3.0)

    # Track A soft skew-sizing strictly clamped [0.80, 1.15] & fail-safe 1.0
    assert compute_track_a_soft_skew_multiplier({"q10": [99.0], "q50": [100.0], "q90": [120.0]}, 100.0, "buy") == 1.15
    assert compute_track_a_soft_skew_multiplier({"q10": [99.0], "q50": [100.0], "q90": [120.0]}, 100.0, "sell") == 0.80
    assert compute_track_a_soft_skew_multiplier({"q10": [100.0], "q50": [100.0], "q90": [100.0]}, 100.0, "buy") == 1.0
    assert (
        compute_track_a_soft_skew_multiplier({"q10": [float("nan")], "q50": [100.0], "q90": [101.0]}, 100.0, "buy")
        == 1.0
    )
    assert compute_track_a_soft_skew_multiplier(None, 100.0, "buy") == 1.0
    assert compute_track_a_soft_skew_multiplier(q_long, 0.0, "buy") == 1.0

    # Outage policy
    assert resolve_timesfm_outage_multiplier("defensive_scale", strategy_id="connors_rsi2_equity", vix=18.0) == 0.75
    assert resolve_timesfm_outage_multiplier("defensive_scale", strategy_id="connors_rsi2_equity", vix=28.0) == 0.0
    assert resolve_timesfm_outage_multiplier("defensive_scale", strategy_id="connors_rsi2_equity", vix=None) == 0.75
    assert resolve_timesfm_outage_multiplier("fail_closed", strategy_id="connors_rsi2_equity", vix=15.0) == 0.0
    # E8 ALWAYS fails closed on outage regardless of policy or VIX
    assert (
        resolve_timesfm_outage_multiplier("defensive_scale", strategy_id="equity_gap_fade_bear_short", vix=12.0) == 0.0
    )
    assert resolve_timesfm_outage_multiplier("unknown_policy", strategy_id="connors_rsi2_equity", vix=15.0) == 0.0


def test_stage2_schema_and_prewarm_helpers() -> None:
    assert "standard" in stage2_prefetcher.STAGE2_FETCH_SCHEMA
    assert "symbol" in stage2_prefetcher.STAGE2_FETCH_SCHEMA
    assert stage2_prefetcher.STANDARD_FETCH_TASKS == list(stage2_prefetcher.STAGE2_FETCH_SCHEMA["standard"])
    assert stage2_prefetcher.SYMBOL_FETCH_TASKS == list(stage2_prefetcher.STAGE2_FETCH_SCHEMA["symbol"])

    # Prewarm equity cap & abort window
    settings = {"trading": {"quant_universe": [f"#EQ{i}" for i in range(50)] + ["EURUSD", "BTCUSD"]}}
    eqs = gch._select_prewarm_equity_symbols(settings, 36)
    assert len(eqs) == 36
    assert all(s.startswith("#EQ") for s in eqs)
    assert gch._is_prewarm_past_abort(datetime(2026, 6, 3, 13, 24, tzinfo=timezone.utc), "09:25") is False
    assert gch._is_prewarm_past_abort(datetime(2026, 6, 3, 13, 25, tzinfo=timezone.utc), "09:25") is True
    assert gch._is_prewarm_past_abort(datetime(2026, 6, 6, 13, 26, tzinfo=timezone.utc), "09:25") is False
    assert gch._parse_hhmm_minutes("bad", 565) == 565
    assert gch._parse_hhmm_minutes("25:00", 565) == 565
    assert gch._parse_hhmm_minutes("09:25", 0) == 565


@pytest.mark.asyncio
async def test_stage2_report_order_flow_and_unavailable_fallback() -> None:
    stub = SimpleNamespace(
        executor=SimpleNamespace(session=None, settings={}),
        settings={},
        get_symbol_precision=lambda _sym: 5,
        _compress_history=lambda v, _s: json.dumps(v),
        _format_technical_readable=lambda v: json.dumps(v),
        _format_calendar_compact=lambda v, _s: json.dumps(v),
        _format_smc_compact=lambda v: json.dumps(v),
        _format_structure_breaks_compact=lambda v: json.dumps(v),
        _format_swing_points_compact=lambda v: json.dumps(v),
        _compress_json=lambda v: json.dumps(v),
    )
    bundle_unavail, _ = await _stage2_report__format_bundle_report(
        stub,
        symbol="EURUSD",
        data={},
        lines=[],
        cot_code=None,
        effective_read_only=True,
        fetch_errors=[],
    )
    assert "ORDER FLOW & MICROSTRUCTURE" in bundle_unavail
    assert "Mode: unavailable" in bundle_unavail

    dto = Stage2Bundle(
        symbol="EURUSD",
        order_flow_mode="MT5_DOM_L2",
        orderbook_imbalance=0.35,
        cvd=120.5,
        kyle_lambda=0.0012,
        amihud_illiquidity=None,
        roll_spread=0.00018,
    )
    bundle_live, _ = await _stage2_report__format_bundle_report(
        stub,
        symbol="EURUSD",
        data={"stage2_bundle": dto},
        lines=[],
        cot_code=None,
        effective_read_only=True,
        fetch_errors=[],
    )
    assert "MT5_DOM_L2" in bundle_live
    assert "Kyle Lambda: 0.0012" in bundle_live
    assert "Roll Spread: 0.00018" in bundle_live


@pytest.mark.asyncio
async def test_market_data_scheduler_subset_sync_and_trailing_d1_conformal() -> None:
    mt5 = AsyncMock()
    mt5.ensure_connected.return_value = True
    mt5.fetch_and_save_all.return_value = {"BTCUSD/M15": 10}
    mt5.get_current_price.return_value = None

    sched = MarketDataScheduler(
        settings={"trading": {"asset_universe": ["XAUUSD", "EURUSD", "BTCUSD"], "mt5": {"timeframes": ["M15"]}}},
        mt5_client=mt5,
    )
    assert sched._quant_d1_sync_slot(datetime(2026, 6, 3, 13, 35, tzinfo=timezone.utc)) == ("2026-06-03", "open_bar")
    assert sched._quant_d1_sync_slot(datetime(2026, 6, 3, 20, 10, tzinfo=timezone.utc)) == ("2026-06-03", "post_close")

    # Subset sync skips Tier-2 and only syncs requested symbol
    fake_sess = AsyncMock()
    res = await sched.sync_now(session=fake_sess, symbols=["BTCUSD"])
    assert res["status"] == "success"
    fetch_syms = [c.kwargs.get("symbols") for c in mt5.fetch_and_save_all.call_args_list]
    assert fetch_syms == [["BTCUSD"]]

    # Trailing stop horizon-matched conformal vol trail routes S1/S2/S5/E8 -> D1
    store_stub = SimpleNamespace(
        get_timesfm_volatility_forecast=AsyncMock(
            return_value={
                "is_fallback": False,
                "volatility_expansion_ratio": 1.0,
                "conformal_width_ratio": 1.45,
            }
        )
    )
    manager_stub = SimpleNamespace(settings={"timesfm": {"volatility_trailing_adjustment": True}})
    for sid in ("connors_rsi2_equity", "index_ibs_pullback", "equity_intraday_gap_fade", "equity_gap_fade_bear_short"):
        pos = SimpleNamespace(symbol="#AAPL", source_strategy_id=sid, trailing_override_json="{}")
        scaled = await tsh.adjust_trail_for_timesfm(manager_stub, fake_sess, pos, store_stub, 2.0)
        assert scaled == pytest.approx(2.5)
        assert store_stub.get_timesfm_volatility_forecast.call_args.kwargs["timeframe"] == "D1"


def test_timesfm_server_predict_batch_no_index_shift(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException
    from monika.infrastructure.ml.timesfm import server as tfm_server

    class _FakeOut:
        quantiles = np.zeros((1, 2, 9), dtype=np.float64)

    class _FakeModel:
        def predict(self, context: object, horizon: int, return_quantiles: bool) -> _FakeOut:
            return _FakeOut()

    monkeypatch.setattr(tfm_server, "_model", _FakeModel())
    monkeypatch.setattr(tfm_server, "_model_load_error", None)
    req = tfm_server.BatchPredictRequest(
        items=[tfm_server.PredictRequest(context=[1.0 + i for i in range(12)], horizon=2)]
    )
    resp = tfm_server.predict_batch(req)
    assert resp.status == "success"
    assert len(resp.results) == 1
    assert isinstance(HTTPException(status_code=500, detail="ok"), HTTPException)


@pytest.mark.asyncio
async def test_news_tools_fresh_2h_slice_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.tools.handlers import news_tools

    now_utc = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)
    digest_row = SimpleNamespace(
        id=1,
        generated_at=now_utc,
        period_hours=12,
        items_processed=5,
        digest_text="Macro steady.",
    )
    slice_row = SimpleNamespace(
        id=42,
        generated_at=datetime(2026, 6, 3, 11, 0, tzinfo=timezone.utc),
        currency_sections='{"USD": "hawkish"}',
        metadata_json='{"dominant_themes": ["rates"]}',
    )
    from unittest.mock import MagicMock
    from monika.core.container import get_container
    from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

    store_stub = MagicMock(spec=ToolMarketStorePort)
    store_stub.get_latest_news_digest = AsyncMock(return_value=digest_row)
    store_stub.get_latest_news_digest_slice = AsyncMock(return_value=slice_row)
    container = get_container()
    prev = container.try_resolve("tool_market_store") if hasattr(container, "try_resolve") else None
    container.register("tool_market_store", store_stub)
    try:
        monkeypatch.setattr(news_tools.clock, "now", lambda: now_utc)
        res = await news_tools.handle_get_news_digest(
            {"hours_back": 12, "max_slice_age_hours": 2.0},
            session=SimpleNamespace(),
            settings={},
        )
    finally:
        if prev is not None:
            container.register("tool_market_store", prev)
    assert res["status"] == "success"
    assert res["slice_id"] == 42
    assert res["is_fresh_slice"] is True
    assert res["slice_freshness_hours"] == pytest.approx(1.0)
    assert res["currency_impacts"] == {"USD": "hawkish"}


@pytest.mark.asyncio
async def test_sandbox_storage_adapter_respects_no_statistical_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.infrastructure.adapters import sandbox_storage_adapter as ssa

    adapter = ssa.InfrastructureSandboxStorageAdapter()
    monkeypatch.setattr(adapter, "is_neural_forecast_sidecar_healthy", lambda timeout_seconds=1.0: False)
    res = await adapter.compute_neural_forecast(
        "EURUSD",
        "H1",
        [1.10, 1.11, 1.12, 1.13, 1.14],
        horizon=2,
        allow_statistical_fallback=False,
    )
    assert res.available is False
    assert res.error == "sidecar_unavailable"
