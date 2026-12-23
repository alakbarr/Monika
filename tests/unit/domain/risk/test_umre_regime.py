"""Unit tests for Phase 2: 2-Layer Factorized UMRE, Conservative Fail-Closed Prior & Stale-Feed Guard (100% branch cov)."""

from __future__ import annotations

import pytest

from monika.domain.risk.umre_regime import (
    build_umre_snapshot,
    classify_asset_umre,
    classify_macro_stress,
    compute_2layer_regime_weight,
)


def test_classify_macro_stress_all_branches() -> None:
    assert classify_macro_stress(None) == "DEGRADED_DEFENSIVE"
    assert classify_macro_stress(18.0, stale_feed=True) == "DEGRADED_DEFENSIVE"
    assert classify_macro_stress(float("nan"), 0.95) == "DEGRADED_DEFENSIVE"
    assert classify_macro_stress(-1.0, 0.95) == "DEGRADED_DEFENSIVE"
    assert classify_macro_stress(18.0, 0.0) == "DEGRADED_DEFENSIVE"
    assert classify_macro_stress(32.0, 0.95) == "CRISIS"
    assert classify_macro_stress(26.0, 1.08) == "CRISIS"
    assert classify_macro_stress(22.0, 0.95) == "ELEVATED"
    assert classify_macro_stress(17.0, 1.02) == "ELEVATED"
    assert classify_macro_stress(15.0, 0.92) == "CALM"


def test_classify_asset_umre_hysteresis_and_fail_closed() -> None:
    assert classify_asset_umre(adx=None, trend_slope=0.1, vol_ratio=1.0) == "VOL_SHOCK"
    assert classify_asset_umre(adx=25.0, trend_slope=0.1, vol_ratio=1.0, stale_feed=True) == "VOL_SHOCK"
    assert classify_asset_umre(adx=-1.0, trend_slope=0.1, vol_ratio=1.0) == "VOL_SHOCK"
    assert classify_asset_umre(adx=25.0, trend_slope=0.1, vol_ratio=0.0) == "VOL_SHOCK"
    assert classify_asset_umre(adx=30.0, trend_slope=-0.5, vol_ratio=2.40, drawdown_pct=10.0) == "CRISIS_LIQUIDATION"
    assert classify_asset_umre(adx=20.0, trend_slope=0.1, vol_ratio=1.90) == "VOL_SHOCK"
    assert classify_asset_umre(adx=20.0, trend_slope=0.1, vol_ratio=1.70, prev_regime="VOL_SHOCK") == "VOL_SHOCK"
    assert classify_asset_umre(adx=15.0, trend_slope=0.0, vol_ratio=0.65) == "VOL_COMPRESSION"
    assert (
        classify_asset_umre(adx=15.0, trend_slope=0.0, vol_ratio=0.78, prev_regime="VOL_COMPRESSION")
        == "VOL_COMPRESSION"
    )
    assert classify_asset_umre(adx=26.0, trend_slope=0.2, vol_ratio=1.0) == "TREND_BULL"
    assert classify_asset_umre(adx=21.0, trend_slope=-0.2, vol_ratio=1.0, prev_regime="TREND_BEAR") == "TREND_BEAR"
    assert classify_asset_umre(adx=15.0, trend_slope=0.1, vol_ratio=1.0) == "RANGE_NEUTRAL"


def test_build_umre_snapshot_and_2layer_weights() -> None:
    snap_ok = build_umre_snapshot(adx=28.0, trend_slope=0.3, vol_ratio=1.05, vix=16.0)
    assert snap_ok.asset_regime == "TREND_BULL" and snap_ok.macro_stress == "CALM" and snap_ok.degraded is False

    snap_bad = build_umre_snapshot(adx=None, trend_slope=None, vol_ratio=None, vix=None, stale_feed=True)
    assert snap_bad.degraded is True and snap_bad.macro_stress == "DEGRADED_DEFENSIVE" and snap_bad.vol_ratio == 0.0

    # Degraded defensive blocks non-crisis, allows 0.50 for crisis hedge
    assert (
        compute_2layer_regime_weight(
            asset_regime="TREND_BULL", macro_stress="DEGRADED_DEFENSIVE", cell_n=20, cell_raw_weight=1.2
        )[0]
        == 0.0
    )
    assert (
        compute_2layer_regime_weight(
            asset_regime="TREND_BEAR",
            macro_stress="DEGRADED_DEFENSIVE",
            cell_n=20,
            cell_raw_weight=1.2,
            crisis_hedge=True,
        )[0]
        == 0.50
    )

    # Invalid TimesFM vol_ratio fail-closed
    assert (
        compute_2layer_regime_weight(
            asset_regime="TREND_BULL",
            macro_stress="CALM",
            cell_n=10,
            cell_raw_weight=1.0,
            timesfm_vol_ratio=float("nan"),
        )[0]
        == 0.0
    )
    assert (
        compute_2layer_regime_weight(
            asset_regime="TREND_BEAR",
            macro_stress="CALM",
            cell_n=10,
            cell_raw_weight=1.0,
            crisis_hedge=True,
            timesfm_vol_ratio=0.0,
        )[0]
        == 0.50
    )

    # Untested VOL_SHOCK toxic fail-closed for non-crisis
    w_tox, r_tox = compute_2layer_regime_weight(
        asset_regime="VOL_SHOCK", macro_stress="ELEVATED", cell_n=2, cell_raw_weight=1.3
    )
    assert w_tox == 0.0 and "untested_toxic" in r_tox

    # n=0 conservative prior (0.55 normal vs 0.90 crisis_hedge in BEAR)
    w_n0, _ = compute_2layer_regime_weight(
        asset_regime="TREND_BULL", macro_stress="CALM", cell_n=0, cell_raw_weight=1.3
    )
    assert w_n0 == pytest.approx(0.55)
    w_ch0, _ = compute_2layer_regime_weight(
        asset_regime="TREND_BEAR",
        macro_stress="CRISIS",
        cell_n=0,
        cell_raw_weight=1.0,
        crisis_hedge=True,
        timesfm_vol_ratio=2.2,
    )
    assert w_ch0 == pytest.approx(0.90 * 1.25 * 1.15, abs=1e-3)

    # Sparse cell (1..4) & mature cell (>=5) + ELEVATED/CRISIS + TimesFM 1.35..2.00 HALF_SIZE & >=2.00 VETO
    w_sp, _ = compute_2layer_regime_weight(
        asset_regime="RANGE_NEUTRAL", macro_stress="ELEVATED", cell_n=3, cell_raw_weight=1.0, timesfm_vol_ratio=1.50
    )
    assert 0.0 < w_sp < 0.50
    w_mat, _ = compute_2layer_regime_weight(
        asset_regime="TREND_BULL",
        macro_stress="CRISIS",
        cell_n=20,
        cell_raw_weight=1.2,
        global_weight=1.0,
        timesfm_vol_ratio=1.0,
    )
    assert w_mat == pytest.approx(((20 * 1.2 + 10 * 1.0) / 30.0) * 0.50, abs=1e-3)
    w_veto, r_veto = compute_2layer_regime_weight(
        asset_regime="TREND_BULL", macro_stress="CALM", cell_n=20, cell_raw_weight=1.2, timesfm_vol_ratio=2.50
    )
    assert w_veto == 0.0 and "timesfm_vol_shock_veto" in r_veto
    w_ch_mid, _ = compute_2layer_regime_weight(
        asset_regime="TREND_BEAR",
        macro_stress="ELEVATED",
        cell_n=10,
        cell_raw_weight=1.0,
        crisis_hedge=True,
        timesfm_vol_ratio=1.50,
    )
    assert w_ch_mid == pytest.approx(1.0 * 1.10 * 1.05, abs=1e-3)
