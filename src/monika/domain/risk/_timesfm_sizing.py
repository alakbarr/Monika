"""Bounded TimesFM 3.0 & Cross-Asset Vol-Shock sizing helper (extracted from _sizing_core.py)."""

from __future__ import annotations

from datetime import datetime
import logging
import math
from typing import Any

logger = logging.getLogger("monika.domain.risk.position_sizing")


async def apply_timesfm_sizing_multiplier(
    session: Any,
    symbol: str,
    direction: str,
    entry_price: float,
    risk_pct: float,
    risk_ceiling: float | None,
    risk_cfg: dict[str, Any],
    settings_dict: dict[str, Any],
    as_of: datetime | None,
    enforce_ceiling: bool,
    *,
    source_strategy_id: str | None = None,
    timesfm_meta: dict[str, Any] | None = None,
    deterministic_quant: bool = False,
) -> tuple[float, float | None]:
    """Apply bounded TimesFM 3.0 sizing & Cross-Asset Vol-Shock throttle on both AI & quant paths."""
    from monika.core.config.risk_defaults import get_timesfm_config
    from monika.domain.ports import get_default_risk_data_provider, get_default_timesfm_alpha_calculator
    from monika.domain.risk.timesfm_math import compute_cross_asset_vol_shock_multiplier

    tfm_cfg = get_timesfm_config(settings_dict)
    raw_sizing = tfm_cfg.get("sizing")
    tfm_sizing_cfg: dict[str, Any] = raw_sizing if isinstance(raw_sizing, dict) else {}
    if deterministic_quant and not tfm_sizing_cfg.get("enabled", False):
        return risk_pct, risk_ceiling

    allow_boost = bool(tfm_sizing_cfg.get("allow_bounded_boost", False))
    hard_cap_pct = float(tfm_sizing_cfg.get("hard_single_trade_cap_pct", 3.50))
    min_mult = float(tfm_sizing_cfg.get("min_multiplier", 0.65))
    max_mult = float(tfm_sizing_cfg.get("max_multiplier", 1.20))

    try:
        if isinstance(timesfm_meta, dict) and timesfm_meta.get("risk_multiplier") is not None:
            raw_m = float(timesfm_meta["risk_multiplier"])
            if math.isfinite(raw_m) and raw_m > 0.0:
                eff_m = max(min_mult, min(max_mult, raw_m))
                if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True) and not allow_boost:
                    eff_m = min(eff_m, 1.0)
                risk_pct *= eff_m
                if risk_ceiling is not None and allow_boost and eff_m > 1.0:
                    risk_ceiling = min(hard_cap_pct, risk_ceiling * eff_m)
                logger.info(f"[{symbol}] TimesFM 3-frame smooth sizing applied: {eff_m:.2f}x")
        else:
            provider = get_default_risk_data_provider(session=session)
            tf_lookup = (
                "D1"
                if source_strategy_id in ("connors_rsi2_equity", "index_ibs_pullback", "equity_intraday_gap_fade")
                else ("H4" if source_strategy_id in ("metals_donchian_trend", "crypto_donchian_h4") else "H1")
            )
            tfm_fc = (
                await provider.get_latest_timesfm_forecast(
                    symbol=symbol, timeframe=tf_lookup, max_age_hours=18.0, as_of=as_of, session=session
                )
                if provider
                else None
            )
            if isinstance(tfm_fc, dict) and tfm_fc and not tfm_fc.get("is_fallback", False):
                vol_ratio = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
                ext_thr = float(tfm_sizing_cfg.get("extreme_vol_ratio_threshold", 1.40))
                ext_mult = float(tfm_sizing_cfg.get("extreme_vol_multiplier", 0.75))
                if math.isfinite(vol_ratio) and vol_ratio >= ext_thr:
                    risk_pct *= ext_mult
                    logger.info(
                        f"[{symbol}] TimesFM high dispersion tail-risk reduction applied: {ext_mult:.2f}x (expansion_ratio={vol_ratio:.2f})"
                    )
                defensive_set = set(tfm_sizing_cfg.get("defensive_only_strategies") or ())
                quantiles = tfm_fc.get("quantiles", {})
                tfm_calc = get_default_timesfm_alpha_calculator()
                if quantiles and tfm_calc is not None and source_strategy_id not in defensive_set:
                    skew_alpha = tfm_calc.calculate_skew_from_quantiles(quantiles, current_price=entry_price)
                    skew_mult = tfm_calc.get_sizing_multiplier(skew_alpha, direction=direction)
                    if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True) and not allow_boost:
                        skew_mult = min(skew_mult, 1.0)
                    if skew_mult != 1.0:
                        risk_pct *= skew_mult
                        if risk_ceiling is not None and allow_boost and skew_mult > 1.0:
                            risk_ceiling = min(hard_cap_pct, risk_ceiling * skew_mult)
                        logger.info(
                            f"[{symbol}] TimesFM skew multiplier applied: {skew_mult:.2f}x "
                            f"(bias={skew_alpha.get('bias')}, skew={skew_alpha.get('skew_ratio')})"
                        )

        shock_cfg = tfm_cfg.get("vol_shock") if isinstance(tfm_cfg.get("vol_shock"), dict) else None
        if shock_cfg and shock_cfg.get("enabled", False):
            provider = get_default_risk_data_provider(session=session)
            if provider is not None:
                bench_syms = shock_cfg.get("benchmark_symbols") or ("US500", "US100", "XAUUSD", "BTCUSD")
                bench_vrs: dict[str, float] = {}
                for b_sym in bench_syms:
                    b_fc = await provider.get_latest_timesfm_forecast(
                        symbol=str(b_sym), timeframe="H1", max_age_hours=12.0, as_of=as_of, session=session
                    )
                    if isinstance(b_fc, dict) and not b_fc.get("is_fallback", False):
                        b_vr = b_fc.get("volatility_expansion_ratio")
                        if isinstance(b_vr, (int, float)) and math.isfinite(float(b_vr)):
                            bench_vrs[str(b_sym)] = float(b_vr)
                shock_mult, shock_info = compute_cross_asset_vol_shock_multiplier(bench_vrs, shock_cfg)
                if shock_mult < 1.0:
                    risk_pct *= shock_mult
                    logger.info(
                        f"[{symbol}] TimesFM cross-asset vol-shock throttle applied: {shock_mult:.2f}x ({shock_info})"
                    )
    except Exception as tfm_err:
        logger.debug(f"[{symbol}] TimesFM sizing adjustment non-fatal: {tfm_err}")

    if risk_ceiling is not None and risk_pct > risk_ceiling:
        risk_pct = risk_ceiling
    return risk_pct, risk_ceiling


__all__ = ["apply_timesfm_sizing_multiplier"]
