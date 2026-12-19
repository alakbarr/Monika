# ==============================================================================
# File: core/native/rust_bridge.py
# Description: High-performance C-ABI bridge facade to compiled Rust kernels (monika_core_rs).
# ==============================================================================

from __future__ import annotations

import sys
import types
from typing import TYPE_CHECKING

import monika.core.native._alpha_ffi as _alpha_ffi
import monika.core.native._bundle_ffi as _bundle_ffi
import monika.core.native._calib_corr_ffi as _calib_corr_ffi
import monika.core.native._charts_ffi as _charts_ffi
import monika.core.native._ffi_loader as _ffi_loader
import monika.core.native._indicators_ffi as _indicators_ffi
import monika.core.native._portfolio_ffi as _portfolio_ffi
import monika.core.native._qlib_ffi as _qlib_ffi
import monika.core.native._quant_ffi as _quant_ffi
import monika.core.native._risk_ffi as _risk_ffi
import monika.core.native._security_ffi as _security_ffi
import monika.core.native._smc_advanced_ffi as _smc_advanced_ffi
import monika.core.native._smc_ffi as _smc_ffi
import monika.core.native._stats_ffi as _stats_ffi
import monika.core.native._text_ffi as _text_ffi
from monika.core.native._alpha_ffi import (
    ALPHA1D_FACTOR_INDEX,
    ALPHA1D_FACTOR_NAMES,
    alpha_1d_batch_f64,
    cs_indneutralize_2d_f64,
    cs_rank_2d_f64,
    cs_scale_2d_f64,
    cs_zscore_2d_f64,
)
from monika.core.native._bundle_ffi import (
    BUNDLE_FLAG_EXTENDED,
    BUNDLE_FLAG_OBV,
    BUNDLE_FLAG_YZ_AC1,
    CCanonicalIndicatorConfig,
    compute_canonical_bundle_f64,
)
from monika.core.native._calib_corr_ffi import (
    CWeeklyRobustnessOut,
    align_multi_asset_i64,
    ewma_corr_matrix_f64,
    ewma_corr_pair_f64,
    fit_isotonic_pav_f64,
    fit_platt_scaling_f64,
    pearson_pair_f64,
    weekly_bootstrap_and_mc_f64,
)
from monika.core.native._charts_ffi import (
    CChartCandlePanel,
    CChartHLine,
    CChartMarker,
    CChartOverlayLine,
    CChartZoneRect,
    render_candlestick_png_f64,
    render_equity_png_f64,
    render_multi_tf_png_f64,
)
from monika.core.native._ffi_loader import (
    CPerformanceSummaryMetrics,
    CSimulatedTradeOutcome,
    _get_shared_lib_path,
    _load_library,
    _load_library_unlocked,
    is_rust_accelerator_available,
    logger,
)
from monika.core.native._indicators_ffi import (
    adx_f64,
    atr_f64,
    bollinger_bands_f64,
    decay_linear_f64,
    donchian_f64,
    dtw_distance_f64,
    ema_f64,
    keltner_channels_f64,
    kyle_lambda_ols_f64,
    macd_f64,
    rolling_corr_f64,
    rsi_f64,
    sma_f64,
    stochastic_f64,
    supertrend_f64,
    tick_rule_cvd_f64,
    ts_argmax_f64,
    ts_argmin_f64,
    ts_max_f64,
    ts_mean_f64,
    ts_min_f64,
    ts_op_2d_f64,
    ts_pair_2d_f64,
    ts_rank_f64,
    ts_resi_rsqr_2d_f64,
    ts_std_f64,
    ts_sum_f64,
    vpin_fractional_f64,
    wma_f64,
    yang_zhang_f64,
)
from monika.core.native._portfolio_ffi import (
    correlation_edge_density_f64,
    correlation_rewiring_f64,
    cscv_pbo_from_chunks_f64,
    resample_candles_f64,
    sim_align_timeframes_i64,
    sim_equity_and_drawdown_f64,
    sim_performance_summary_f64,
    solve_risk_parity_f64,
    solve_turnover_aware_f64,
)
from monika.core.native._qlib_ffi import (
    QLIB158_FACTOR_COUNT,
    QLIB158_FACTOR_INDEX,
    QLIB158_FACTOR_NAMES,
    qlib158_batch_f64,
    qlib158_factor_count,
)
from monika.core.native._quant_ffi import (
    CGarch11Result,
    adf_test_f64,
    durbin_watson_f64,
    garch11_fit_f64,
    gpd_fit_mle_f64,
    ljung_box_f64,
    solve_hrp_f64,
    solve_max_sharpe_f64,
)
from monika.core.native._risk_ffi import (
    eval_equity_paths_f64,
    monte_carlo_simulate_f64,
    sim_batch_trade_outcomes_f64,
    sim_trade_outcome_f64,
)
from monika.core.native._smc_advanced_ffi import (
    detect_breaker_blocks_f64,
    detect_equal_levels_f64,
    smc_rasterize_active_masks_i64,
)
from monika.core.native._smc_ffi import (
    detect_structure_breaks_f64,
    find_fvg_f64,
    find_order_blocks_f64,
    find_sr_zones_f64,
    find_swing_pivots_f64,
    find_swings_f64,
    find_wick_fvg_f64,
)
from monika.core.native._stats_ffi import (
    average_ranks_f64,
    kendall_tau_f64,
    ts_skew_2d_f64,
)
from monika.core.native._calib_corr_ffi import (
    CWeeklyRobustnessOut,
    align_multi_asset_i64,
    ewma_corr_matrix_f64,
    ewma_corr_pair_f64,
    fit_isotonic_pav_f64,
    fit_platt_scaling_f64,
    pearson_pair_f64,
    weekly_bootstrap_and_mc_f64,
)
from monika.core.native._security_ffi import (
    CCY_BIT_NAMES,
    cluster_lessons_utf8,
    currency_tags_utf8,
    dedup_titles_utf8,
    keyword_classify_batch_utf8,
    log_redact_needs_scan_utf8,
    score_sections_utf8,
    strip_unicode_emojis_utf8,
    terminal_guard_needs_check_utf8,
)
from monika.core.native._text_ffi import (
    jaccard_matrix_u64,
    scan_text_prefilter,
    strip_html_utf8,
)

if TYPE_CHECKING:
    from monika.core.native._charts_ffi import (
        CChartCandlePanel,
        CChartHLine,
        CChartMarker,
        CChartOverlayLine,
        CChartZoneRect,
        render_candlestick_png_f64,
        render_equity_png_f64,
        render_multi_tf_png_f64,
    )
from monika.core.native._ffi_loader import (
    _LIB_INITIALIZED as _LIB_INITIALIZED,
    _LIB_INSTANCE as _LIB_INSTANCE,
    _LIB_LOAD_LOCK as _LIB_LOAD_LOCK,
)

_LOADER_STATE_ATTRS: frozenset[str] = frozenset({"_LIB_INITIALIZED", "_LIB_INSTANCE", "_LIB_LOAD_LOCK"})
_SUBMODULES = (
    _ffi_loader,
    _alpha_ffi,
    _bundle_ffi,
    _calib_corr_ffi,
    _charts_ffi,
    _indicators_ffi,
    _security_ffi,
    _smc_ffi,
    _smc_advanced_ffi,
    _risk_ffi,
    _portfolio_ffi,
    _stats_ffi,
    _qlib_ffi,
    _quant_ffi,
    _text_ffi,
)

__all__ = [
    "ALPHA1D_FACTOR_INDEX",
    "ALPHA1D_FACTOR_NAMES",
    "BUNDLE_FLAG_EXTENDED",
    "BUNDLE_FLAG_OBV",
    "BUNDLE_FLAG_YZ_AC1",
    "CCanonicalIndicatorConfig",
    "CChartCandlePanel",
    "CChartHLine",
    "CChartMarker",
    "CChartOverlayLine",
    "CChartZoneRect",
    "CCY_BIT_NAMES",
    "CGarch11Result",
    "CPerformanceSummaryMetrics",
    "CSimulatedTradeOutcome",
    "CWeeklyRobustnessOut",
    "QLIB158_FACTOR_COUNT",
    "QLIB158_FACTOR_INDEX",
    "QLIB158_FACTOR_NAMES",
    "_get_shared_lib_path",
    "_load_library",
    "_load_library_unlocked",
    "adx_f64",
    "adf_test_f64",
    "align_multi_asset_i64",
    "alpha_1d_batch_f64",
    "atr_f64",
    "average_ranks_f64",
    "bollinger_bands_f64",
    "cluster_lessons_utf8",
    "compute_canonical_bundle_f64",
    "correlation_edge_density_f64",
    "correlation_rewiring_f64",
    "cs_indneutralize_2d_f64",
    "cs_rank_2d_f64",
    "cs_scale_2d_f64",
    "cs_zscore_2d_f64",
    "cscv_pbo_from_chunks_f64",
    "currency_tags_utf8",
    "decay_linear_f64",
    "dedup_titles_utf8",
    "detect_breaker_blocks_f64",
    "detect_equal_levels_f64",
    "detect_structure_breaks_f64",
    "donchian_f64",
    "dtw_distance_f64",
    "durbin_watson_f64",
    "ema_f64",
    "ewma_corr_matrix_f64",
    "ewma_corr_pair_f64",
    "fit_isotonic_pav_f64",
    "fit_platt_scaling_f64",
    "eval_equity_paths_f64",
    "find_fvg_f64",
    "find_order_blocks_f64",
    "find_sr_zones_f64",
    "find_swing_pivots_f64",
    "find_swings_f64",
    "find_wick_fvg_f64",
    "garch11_fit_f64",
    "gpd_fit_mle_f64",
    "is_rust_accelerator_available",
    "keltner_channels_f64",
    "kendall_tau_f64",
    "kyle_lambda_ols_f64",
    "ljung_box_f64",
    "logger",
    "macd_f64",
    "monte_carlo_simulate_f64",
    "pearson_pair_f64",
    "qlib158_batch_f64",
    "qlib158_factor_count",
    "render_candlestick_png_f64",
    "render_equity_png_f64",
    "render_multi_tf_png_f64",
    "resample_candles_f64",
    "rolling_corr_f64",
    "rsi_f64",
    "sim_align_timeframes_i64",
    "sim_batch_trade_outcomes_f64",
    "sim_equity_and_drawdown_f64",
    "sim_performance_summary_f64",
    "sim_trade_outcome_f64",
    "sma_f64",
    "smc_rasterize_active_masks_i64",
    "solve_hrp_f64",
    "solve_max_sharpe_f64",
    "solve_risk_parity_f64",
    "solve_turnover_aware_f64",
    "stochastic_f64",
    "supertrend_f64",
    "tick_rule_cvd_f64",
    "ts_argmax_f64",
    "ts_argmin_f64",
    "ts_max_f64",
    "ts_mean_f64",
    "ts_min_f64",
    "ts_op_2d_f64",
    "ts_pair_2d_f64",
    "ts_rank_f64",
    "jaccard_matrix_u64",
    "keyword_classify_batch_utf8",
    "log_redact_needs_scan_utf8",
    "scan_text_prefilter",
    "score_sections_utf8",
    "strip_html_utf8",
    "strip_unicode_emojis_utf8",
    "terminal_guard_needs_check_utf8",
    "ts_resi_rsqr_2d_f64",
    "ts_skew_2d_f64",
    "ts_std_f64",
    "ts_sum_f64",
    "vpin_fractional_f64",
    "weekly_bootstrap_and_mc_f64",
    "wma_f64",
    "yang_zhang_f64",
]


class _RustBridgeFacadeModule(types.ModuleType):
    """Module proxy syncing loader state and monkeypatches between facade and FFI submodules."""

    def __getattr__(self, name: str) -> object:
        return getattr(_ffi_loader, name)

    def __setattr__(self, name: str, value: object) -> None:
        if name in _LOADER_STATE_ATTRS:
            setattr(_ffi_loader, name, value)
            return
        super().__setattr__(name, value)
        for submodule in _SUBMODULES:
            if hasattr(submodule, name):
                setattr(submodule, name, value)

    def __delattr__(self, name: str) -> None:
        if name in _LOADER_STATE_ATTRS:
            if hasattr(_ffi_loader, name):
                delattr(_ffi_loader, name)
            return
        for submodule in _SUBMODULES:
            if hasattr(submodule, name):
                delattr(submodule, name)
        super().__delattr__(name)


sys.modules[__name__].__class__ = _RustBridgeFacadeModule
