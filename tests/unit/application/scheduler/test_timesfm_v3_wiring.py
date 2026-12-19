"""Unit tests verifying TimesFM v3 wiring across trailing stops, dashboard, harness, sandbox, and verifier."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.prefetch.council_macro_context import format_council_macro_context_text
from monika.application.backtest.isolated_harness_session import ZeroLookaheadSliceSession
from monika.application.scheduler._trailing_stop_exit_helpers import eval_equity_sma5_d1
from monika.application.scheduler._trailing_stop_helpers import adjust_trail_for_timesfm
from monika.infrastructure.adapters.sandbox_storage_adapter import InfrastructureSandboxStorageAdapter
from monika.infrastructure.database.repositories.service_market_store_repository import _fetch_timesfm_cone


@pytest.mark.asyncio
async def test_adjust_trail_non_bypass_and_multi_tf() -> None:
    mgr = MagicMock(settings={"trading": {"timesfm": {"volatility_trailing_adjustment": True}}})
    store = MagicMock()
    store.get_timesfm_volatility_forecast = AsyncMock(
        return_value={"is_fallback": False, "volatility_expansion_ratio": 1.45}
    )
    pos_s1 = MagicMock(
        symbol="#AAPL",
        source_strategy_id="connors_rsi2_equity",
        trailing_override_json='{"mode": "equity_sma5_d1", "max_hold_trading_days": 8}',
    )
    mult = await adjust_trail_for_timesfm(mgr, None, pos_s1, store, 2.0)
    assert mult == 2.5
    assert store.get_timesfm_volatility_forecast.await_args.kwargs["timeframe"] == "D1"

    pos_s4 = MagicMock(symbol="BTCUSD", source_strategy_id="crypto_donchian_h4", trailing_override_json=None)
    store.get_timesfm_volatility_forecast = AsyncMock(
        return_value={"is_fallback": False, "volatility_expansion_ratio": 0.70}
    )
    assert await adjust_trail_for_timesfm(mgr, None, pos_s4, store, 2.0) == 1.6
    assert store.get_timesfm_volatility_forecast.await_args.kwargs["timeframe"] == "H4"

    # Explicit disable & fixed horizon still skip
    pos_dis = MagicMock(
        symbol="XAUUSD", source_strategy_id="x", trailing_override_json='{"disable_timesfm_trail": true}'
    )
    assert await adjust_trail_for_timesfm(mgr, None, pos_dis, store, 2.0) == 2.0
    pos_fh = MagicMock(
        symbol="XAUUSD", source_strategy_id="x", trailing_override_json='{"mode": "macro_council_fixed_horizon"}'
    )
    assert await adjust_trail_for_timesfm(mgr, None, pos_fh, store, 2.0) == 2.0
    # Malformed override JSON gracefully falls through to H1 lookup
    pos_bad = MagicMock(symbol="XAUUSD", source_strategy_id="x", trailing_override_json="{bad")
    assert await adjust_trail_for_timesfm(mgr, None, pos_bad, store, 2.0) == 1.6


@pytest.mark.asyncio
async def test_eval_equity_sma5_d1_timesfm_dyn_exit_partial50_be() -> None:
    now_utc = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc)
    pos = MagicMock(
        symbol="#AAPL",
        direction="buy",
        mt5_ticket=999,
        volume=2.0,
        opened_at=now_utc - timedelta(days=1),
        analysis_id=None,
        trailing_override_json='{"mode": "equity_sma5_d1", "max_hold_trading_days": 8, "entry_atr": 2.0}',
    )
    mgr = MagicMock(
        settings={
            "trading": {
                "timesfm": {
                    "dynamic_exit": {
                        "enabled": True,
                        "profit_arm_r": 0.25,
                        "low_vol_ratio_threshold": 0.90,
                        "low_excursion_ratio_threshold": 0.90,
                        "partial_close_fraction": 0.50,
                    }
                }
            }
        },
        execution_service=MagicMock(close_position_by_ticket=AsyncMock(return_value={"success": True})),
    )
    store = MagicMock()
    bars = [MagicMock(timestamp=now_utc - timedelta(days=6 - i), close=120.0) for i in range(5)]
    store.list_recent_ohlcv_bars = AsyncMock(return_value=bars)
    store.get_timesfm_volatility_forecast = AsyncMock(
        return_value={
            "is_fallback": False,
            "volatility_expansion_ratio": 0.78,
            "quantiles": {"q10": [98.0], "q50": [101.0], "q90": [103.0]},
        }
    )
    override_cfg = {"mode": "equity_sma5_d1", "max_hold_trading_days": 8, "entry_atr": 2.0, "initial_sl": 95.0}
    handled, new_sl, reason, early = await eval_equity_sma5_d1(
        mgr, None, store, pos, ["#AAPL"], override_cfg, 102.0, 100.0, 95.0, 2.0, now_utc
    )
    assert handled is True and early is None
    assert new_sl == pytest.approx(100.1, abs=1e-4)
    assert "timesfm_dyn_exit_partial50_be" in reason
    assert override_cfg["partial_tp1_executed"] is True
    mgr.execution_service.close_position_by_ticket.assert_awaited_once()


@pytest.mark.asyncio
async def test_dashboard_cone_fallback_harness_sandbox_and_council_format() -> None:
    fake_fc = {
        "generated_at": "2026-12-19T12:00:00+00:00",
        "quantiles": {"q10": [1.0], "q50": [2.0], "q90": [3.0]},
        "reachability_envelope": [],
        "horizon_steps": 24,
        "drift": 0.0,
        "is_fallback": False,
    }
    fake_eng = MagicMock(get_latest_forecast=AsyncMock(side_effect=[fake_fc]))
    with (
        patch("monika.core.config.settings.load_all_config", return_value={}),
        patch("monika.infrastructure.ml.timesfm_engine.TimesFMEngine", return_value=fake_eng),
    ):
        cone = await _fetch_timesfm_cone(None, "XAUUSD", "M15")
    assert cone is not None and cone["horizon_steps"] == 24

    from types import SimpleNamespace

    # Harness real_timesfm_forecasts & allow_mock_timesfm=False
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    c_cache = {("EURUSD", "H1"): [SimpleNamespace(timestamp=now, open=1.1, high=1.11, low=1.09, close=1.1)]}
    sess_none = ZeroLookaheadSliceSession(c_cache, now, symbol="EURUSD", allow_mock_timesfm=False)
    res_none = await sess_none.execute("SELECT * FROM timesfm_forecasts")
    assert res_none.scalars().all() == []
    real_obj = {"symbol": "EURUSD", "is_fallback": False}
    sess_real = ZeroLookaheadSliceSession(c_cache, now, symbol="EURUSD", real_timesfm_forecasts={"EURUSD": real_obj})
    res_real = await sess_real.execute("SELECT * FROM timesfm_forecasts")
    assert res_real.scalars().all() == [real_obj]

    # Sandbox adapter real sidecar HTTP path
    adapter = InfrastructureSandboxStorageAdapter()
    q_http = {f"q{k * 10}": [100.0 + k] * 2 for k in range(1, 10)}
    with (
        patch.object(adapter, "is_neural_forecast_sidecar_healthy", return_value=True),
        patch("monika.infrastructure.ml.timesfm.sidecar.predict_via_sidecar_http", AsyncMock(return_value=q_http)),
    ):
        fc_res = await adapter.compute_neural_forecast("XAUUSD", "H1", [100.0 + i for i in range(12)], horizon=2)
    assert fc_res.available is True and fc_res.point_forecast == (105.0, 105.0)

    # Council vol-shock text formatting
    txt = format_council_macro_context_text(
        {
            "timesfm_pillar_matrix": {
                "US500": {"expected_range": 45.0, "quantile_skew": -0.05, "volatility_expansion_ratio": 1.35}
            },
            "timesfm_vol_shock": {"active": True, "median_vr": 1.25, "max_vr": 1.45, "multiplier": 0.75},
        }
    )
    assert "VOL_SHOCK_INDEX: ACTIVE" in txt
