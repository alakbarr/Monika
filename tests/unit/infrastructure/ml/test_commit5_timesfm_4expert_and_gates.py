"""Unit tests for Commit 5: 4-expert Jensen+EWMA pool, metals_vol_gate, dynamic TF, and dead-key cleanup."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.scheduler._trailing_stop_exit_helpers import eval_equity_sma5_d1
from monika.core.config._schemas_timesfm import TimesFMConfig, TimesFMStrategySizingRuleConfig
from monika.core.config.migrations import _cleanup_legacy_keys
from monika.domain.risk.timesfm_math import evaluate_strategy_timesfm_sizing
from monika.infrastructure.database.domain_models.system import SystemConfig
from monika.infrastructure.ml.timesfm.calibration import (
    _compute_jensen_var_steps,
    _expand_hedge_weights,
    _project_capped_simplex,
    build_sota_pool_with_meta,
    load_calibration_state,
    update_split_tail_and_hedge_state,
)
from monika.infrastructure.ml.timesfm.sota_pipeline import (
    _compute_unit_matched_expert_losses,
    compute_sota_pool_via_sidecar,
)


def test_project_capped_simplex_and_expand_hedge_weights() -> None:
    proj = _project_capped_simplex([0.90, 0.04, 0.03, 0.03], lo=0.05, hi=0.70, target_sum=1.0)
    assert proj == pytest.approx([0.70, 0.106667, 0.096667, 0.096667], abs=1e-5)
    assert sum(proj) == pytest.approx(1.0, abs=1e-9)
    assert _project_capped_simplex([]) == []
    assert _project_capped_simplex([0.5, float("nan"), 0.5, 0.0], target_sum=1.0) == [0.25, 0.25, 0.25, 0.25]

    assert _expand_hedge_weights(None) == [0.25, 0.25, 0.15, 0.35]
    assert _expand_hedge_weights([0.5, 0.5]) == [0.25, 0.25, 0.15, 0.35]
    assert _expand_hedge_weights([0.0, 0.0, 0.0]) == [0.25, 0.25, 0.15, 0.35]
    assert _expand_hedge_weights([0.4, float("inf"), 0.2]) == [0.25, 0.25, 0.15, 0.35]
    exp3 = _expand_hedge_weights([0.45, 0.25, 0.30])
    assert exp3 == pytest.approx([0.2925, 0.1625, 0.1950, 0.35], abs=1e-6)
    assert _expand_hedge_weights([0.1, 0.2, 0.3, 0.4, 0.9]) == [0.1, 0.2, 0.3, 0.4]


def test_jensen_var_steps_and_4expert_pool_edge_cases() -> None:
    assert _compute_jensen_var_steps({"q50": [-5.0, -5.0]}, 0).size == 0
    assert _compute_jensen_var_steps({}, 4).size == 0

    no_tail = _compute_jensen_var_steps({"q50": [-5.0, -5.0]}, 2)
    bad_tail = _compute_jensen_var_steps({"q10": [-5.2, float("nan")], "q50": [-5.0, -5.0], "q90": [-4.8, -4.5]}, 2)
    with_tail = _compute_jensen_var_steps({"q10": [-5.5, -5.5], "q50": [-5.0, -5.0], "q90": [-4.5, -4.5]}, 2)
    assert np.allclose(no_tail, bad_tail)
    assert np.all(with_tail > no_tail)

    lr_ctx = np.linspace(-0.01, 0.01, 32)
    yz_ctx = np.full(32, -5.0)
    q_keys = [f"q{d}" for d in range(10, 100, 10)]
    q_lr = {k: [0.001 * (i - 4)] * 4 for i, k in enumerate(q_keys)}
    q_yz = {"q10": [-5.4] * 4, "q50": [-5.0] * 4, "q90": [-4.6] * 4}
    out, meta = build_sota_pool_with_meta(
        current_price=100.0,
        log_returns_ctx=lr_ctx,
        log_yz_ctx=yz_ctx,
        q_logret=q_lr,
        q_yz=q_yz,
        q_yz_cross=None,
        horizon_steps=4,
        hedge_weights=[0.45, 0.25, 0.30],
    )
    assert len(out["q50"]) == 4
    assert meta["experts_ret_q50"]["ewma"] == 0.0
    assert len(meta["experts_ret_deciles"]["ewma"]) == 9
    assert meta["experts_ret_deciles"]["yz_cross"] is None
    assert meta["horizon_matched_vol_ratio"] > 1.0

    _, meta_empty_ctx = build_sota_pool_with_meta(
        current_price=100.0,
        log_returns_ctx=np.array([0.01, -0.01]),
        log_yz_ctx=np.empty(0, dtype=np.float64),
        q_logret=q_lr,
        q_yz=q_yz,
        q_yz_cross={"q10": [-5.3] * 4, "q50": [-4.9] * 4, "q90": [-4.5] * 4},
        horizon_steps=2,
    )
    assert meta_empty_ctx["horizon_matched_vol_ratio"] == 1.0
    assert meta_empty_ctx["experts_ret_deciles"]["yz_cross"] is not None


def test_hedge_update_4slot_padding_and_single_active_freeze() -> None:
    st_legacy = update_split_tail_and_hedge_state(
        {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.45, 0.25, 0.30]},
        actual_ret=0.0,
        q_ret_deciles=[-0.02, -0.015, -0.01, -0.005, 0.0, 0.005, 0.01, 0.015, 0.02],
        expert_losses_bps=[12.0, 5.0],
    )
    assert st_legacy["hedge_w"][2] == pytest.approx(0.195, abs=1e-4)
    assert st_legacy["hedge_w"][3] == pytest.approx(0.35, abs=1e-4)
    assert sum(st_legacy["hedge_w"]) == pytest.approx(1.0, abs=1e-3)

    st_one = update_split_tail_and_hedge_state(
        {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.25, 0.25, 0.15, 0.35]},
        actual_ret=0.0,
        q_ret_deciles=[],
        expert_losses_bps=[10.0, None, float("nan"), None],
    )
    assert st_one["hedge_w"] == [0.25, 0.25, 0.15, 0.35]

    st_four = update_split_tail_and_hedge_state(
        {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.25, 0.25, 0.15, 0.35]},
        actual_ret=0.0,
        q_ret_deciles=[],
        expert_losses_bps=[20.0, 10.0, 8.0, 1.0],
    )
    assert st_four["hedge_w"][3] > 0.35
    assert sum(st_four["hedge_w"]) == pytest.approx(1.0, abs=1e-3)


@pytest.mark.asyncio
async def test_load_calibration_state_expands_legacy_3_weights(db_session: AsyncSession) -> None:
    await SystemConfig.upsert(
        db_session,
        key="tfm_cal:XAUUSD:H1",
        value=json.dumps({"s_lo": 1.05, "s_hi": 0.98, "hedge_w": [0.45, 0.25, 0.30]}),
        description="legacy 3-weight test",
    )
    loaded = await load_calibration_state(db_session, "XAUUSD", "H1")
    assert loaded["hedge_w"] == [0.2925, 0.1625, 0.195, 0.35]


@pytest.mark.asyncio
async def test_sota_pipeline_4slot_losses_and_cyclical_covariates() -> None:
    dec = [-0.02 + 0.005 * i for i in range(9)]
    losses_full = _compute_unit_matched_expert_losses(
        {"experts_ret_deciles": {"logret": dec, "yz": dec, "yz_cross": dec, "ewma": dec}},
        0.0,
    )
    assert losses_full is not None and len(losses_full) == 4 and all(x is not None for x in losses_full)
    losses_partial = _compute_unit_matched_expert_losses(
        {"experts_ret_deciles": {"logret": dec, "yz": dec}},
        0.0,
    )
    assert losses_partial is not None and losses_partial[2] is None and losses_partial[3] is None

    captured_items: list[list[dict[str, object]]] = []

    async def _fake_batch_predict(
        _url: str, _timeout: float, items: list[dict[str, object]]
    ) -> list[dict[str, object]]:
        captured_items.append(items)
        q = {f"q{d}": [0.001 * (i - 4)] * 4 for i, d in enumerate(range(10, 100, 10))}
        return [q for _ in items]

    engine = SimpleNamespace(
        context_length=64,
        sidecar_url="http://127.0.0.1:0",
        sidecar_timeout=5.0,
        cross_asset_vol_covariates=False,
        conformal_cfg={"use_student_t6": True},
        representation="sota_hedge_pool",
    )
    idx_h1 = pd.date_range("2026-01-05 00:00", periods=40, freq="1h", tz="UTC")
    df_h1 = pd.DataFrame(
        {
            "open": np.linspace(100.0, 105.0, 40),
            "high": np.linspace(101.0, 106.0, 40),
            "low": np.linspace(99.0, 104.0, 40),
            "close": np.linspace(100.5, 105.5, 40),
        },
        index=idx_h1,
    )
    await compute_sota_pool_via_sidecar(
        engine,
        AsyncMock(),
        "XAUUSD",
        df_h1,
        "H1",
        4,
        batch_predict_fn=_fake_batch_predict,
        as_of=datetime(2026, 1, 6, 16, 0, tzinfo=timezone.utc),
    )
    assert captured_items[0][0]["use_symmetric_averaging"] is True
    yz_req = captured_items[0][1]
    assert yz_req["use_znorm"] is True
    assert yz_req["padding_mode"] == "edge"
    pf_cov = yz_req["past_future_covariates"]
    assert isinstance(pf_cov, list) and len(pf_cov) == 2

    df_d1 = df_h1.copy()
    df_d1.index = pd.date_range("2026-01-01", periods=40, freq="1D")
    await compute_sota_pool_via_sidecar(
        engine,
        AsyncMock(),
        "XAUUSD",
        df_d1,
        "D1",
        4,
        batch_predict_fn=_fake_batch_predict,
        as_of=datetime(2026, 2, 10, 0, 0, tzinfo=timezone.utc),
    )
    assert "past_future_covariates" not in captured_items[1][1]

    df_naive_h1 = df_h1.copy()
    df_naive_h1.index = pd.date_range("2026-01-05 00:00", periods=40, freq="1h")
    await compute_sota_pool_via_sidecar(
        engine,
        AsyncMock(),
        "XAUUSD",
        df_naive_h1,
        "H1",
        4,
        batch_predict_fn=_fake_batch_predict,
        as_of=datetime(2026, 1, 6, 16, 0, tzinfo=timezone.utc),
    )
    assert "past_future_covariates" in captured_items[2][1]


def test_timesfm_math_neutral_strategies_and_metals_vol_gate() -> None:
    for sid in ("equity_gap_fade_bear_short", "fx_yield_carry_jpy", "crypto_asymmetric_trend"):
        res = evaluate_strategy_timesfm_sizing(strategy_id=sid, sota_meta={})
        assert res == (1.0, f"{sid}_neutral")

    gold_n = evaluate_strategy_timesfm_sizing(strategy_id="london_gold_breakout", sota_meta={})
    assert gold_n == (1.0, "london_gold_neutral")

    for bad_vr in (float("nan"), 0.0, -1.0):
        res_bad = evaluate_strategy_timesfm_sizing(
            strategy_id="metals_donchian_trend",
            sota_meta={"horizon_matched_vol_ratio": bad_vr},
        )
        assert res_bad is not None and res_bad[0] == 0.0

    blowoff = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend",
        sota_meta={"horizon_matched_vol_ratio": 2.50},
    )
    assert blowoff == (0.50, "metals_blowoff_throttle(vr=2.500)")

    miscov = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend",
        sota_meta={"horizon_matched_vol_ratio": 1.20, "miscoverage_riskoff": True},
    )
    assert miscov == (0.85, "metals_miscoverage_riskoff(vr=1.200)")

    soft_tilt = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend",
        sota_meta={"horizon_matched_vol_ratio": 0.80},
    )
    assert soft_tilt is not None and 0.80 <= soft_tilt[0] < 1.0

    ramp = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend",
        sota_meta={"horizon_matched_vol_ratio": 1.30},
    )
    assert ramp == (1.0278, "metals_vol_expand_boost(vr=1.300)")

    neutral = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend",
        sota_meta={"horizon_matched_vol_ratio": 0.95},
    )
    assert neutral == (1.0, "metals_vol_neutral(vr=0.950)")


def test_dead_timesfm_keys_removed_and_migrated() -> None:
    raw = {
        "trading": {
            "timesfm": {
                "cross_asset_vol_covariates": True,
                "macro_covariate_sources": ["DXY"],
                "council_representatives_sync": True,
                "conformal": {"enabled": True, "asymmetric_split_tail": True},
                "mean_reversion_gate": {
                    "enabled": True,
                    "on_demand_batch": True,
                    "use_3frame_market_neutral": True,
                    "include_live_open_quote": True,
                },
                "sizing": {"enabled": True, "smooth_sigmoid": True},
            }
        },
        "timesfm": {
            "cross_asset_vol_covariates": True,
            "macro_covariate_sources": ["DXY"],
            "council_representatives_sync": True,
            "conformal": {"enabled": True, "asymmetric_split_tail": True},
            "mean_reversion_gate": {
                "enabled": True,
                "on_demand_batch": True,
                "use_3frame_market_neutral": True,
                "include_live_open_quote": True,
            },
            "sizing": {"enabled": True, "smooth_sigmoid": True},
        },
    }
    _cleanup_legacy_keys(raw)
    for root in (raw["trading"]["timesfm"], raw["timesfm"]):
        assert root["cross_asset_vol_covariates"] is True
        assert "macro_covariate_sources" not in root
        assert "council_representatives_sync" not in root
        assert "asymmetric_split_tail" not in root["conformal"]
        assert "on_demand_batch" not in root["mean_reversion_gate"]
        assert "use_3frame_market_neutral" not in root["mean_reversion_gate"]
        assert "include_live_open_quote" not in root["mean_reversion_gate"]
        assert "smooth_sigmoid" not in root["sizing"]

    validated = TimesFMConfig.model_validate(raw["trading"]["timesfm"])
    assert validated.cross_asset_vol_covariates is True
    rule_default = TimesFMStrategySizingRuleConfig()
    assert math.isclose(rule_default.max_mult, 1.15)
    assert math.isclose(rule_default.blowoff_vr_max, 2.40)


@pytest.mark.asyncio
async def test_eval_equity_sma5_d1_applicable_strategies_guard() -> None:
    store = SimpleNamespace(
        list_recent_ohlcv_bars=AsyncMock(return_value=[]),
        get_timesfm_volatility_forecast=AsyncMock(return_value=None),
    )
    manager = SimpleNamespace(
        settings={
            "trading": {
                "timesfm": {
                    "dynamic_exit": {
                        "enabled": True,
                        "applicable_strategies": ["connors_rsi2_equity"],
                    }
                }
            }
        }
    )
    pos_other = SimpleNamespace(
        symbol="AAPL",
        direction="buy",
        entry_price=100.0,
        stop_loss=95.0,
        opened_at=datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc),
        source_strategy_id="equity_gap_fade_bear_short",
    )
    res_skip = await eval_equity_sma5_d1(
        manager,
        AsyncMock(),
        store,
        pos_other,
        ["AAPL"],
        {"strategy_id": "equity_gap_fade_bear_short"},
        110.0,
        100.0,
        95.0,
        1.0,
        datetime(2026, 1, 6, 20, 0, tzinfo=timezone.utc),
    )
    assert res_skip == (True, None, "", None)
    store.get_timesfm_volatility_forecast.assert_not_awaited()
