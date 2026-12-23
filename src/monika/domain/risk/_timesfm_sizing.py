"""Bounded strategy-aware TimesFM 3.0 & Cross-Asset Vol-Shock sizing helper (fail-closed on 0.0 veto)."""

from __future__ import annotations

from datetime import datetime
import logging
import math
from typing import Any

from monika.core.risk.timesfm_routing import resolve_timesfm_timeframe

logger = logging.getLogger("monika.domain.risk.position_sizing")


def _extract_rule_override(tfm_sizing_cfg: dict[str, Any], source_strategy_id: str | None) -> dict[str, Any] | None:
    if not source_strategy_id:
        return None
    raw_profiles = tfm_sizing_cfg.get("strategy_profiles")
    if not isinstance(raw_profiles, dict):
        return None
    entry = raw_profiles.get(source_strategy_id)
    if isinstance(entry, dict):
        return entry
    dump_fn = getattr(entry, "model_dump", None)
    if callable(dump_fn):
        dumped = dump_fn()
        return dumped if isinstance(dumped, dict) else None
    return None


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
    is_backtest_run: bool = False,
) -> tuple[float, float | None]:
    """Apply bounded strategy-aware TimesFM 3.0 sizing & Cross-Asset Vol-Shock throttle."""
    from monika.core.config.risk_defaults import get_timesfm_config
    from monika.domain.ports import get_default_risk_data_provider, get_default_timesfm_alpha_calculator
    from monika.domain.risk.timesfm_math import (
        compute_cross_asset_vol_shock_multiplier,
        compute_track_a_soft_skew_multiplier,
        evaluate_strategy_timesfm_sizing,
        resolve_timesfm_outage_multiplier,
    )

    tfm_cfg = get_timesfm_config(settings_dict)
    raw_sizing = tfm_cfg.get("sizing")
    tfm_sizing_cfg: dict[str, Any] = raw_sizing if isinstance(raw_sizing, dict) else {}
    raw_tfm_settings = settings_dict.get("timesfm") if isinstance(settings_dict, dict) else None
    explicit_outage_policy = raw_tfm_settings.get("outage_policy") if isinstance(raw_tfm_settings, dict) else None
    outage_policy = str(tfm_cfg.get("outage_policy") or "defensive_scale")
    raw_vix = timesfm_meta.get("vix") if isinstance(timesfm_meta, dict) else None
    vix_val = float(raw_vix) if isinstance(raw_vix, (int, float)) and not isinstance(raw_vix, bool) else None
    if isinstance(timesfm_meta, dict) and timesfm_meta.get("outage"):
        om = resolve_timesfm_outage_multiplier(outage_policy, strategy_id=source_strategy_id, vix=vix_val)
        return (0.0, risk_ceiling) if om <= 0.0 else (risk_pct * om, risk_ceiling)
    if deterministic_quant and not tfm_sizing_cfg.get("enabled", False):
        return risk_pct, risk_ceiling

    allow_boost = bool(tfm_sizing_cfg.get("allow_bounded_boost", False))
    hard_cap_pct = float(tfm_sizing_cfg.get("hard_single_trade_cap_pct", 3.50))
    min_mult = float(tfm_sizing_cfg.get("min_multiplier", 0.65))
    max_mult = float(tfm_sizing_cfg.get("max_multiplier", 1.25))
    rule_override = _extract_rule_override(tfm_sizing_cfg, source_strategy_id)

    try:
        if isinstance(timesfm_meta, dict) and timesfm_meta.get("risk_multiplier") is not None:
            raw_m = float(timesfm_meta["risk_multiplier"])
            if not math.isfinite(raw_m) or raw_m <= 0.0:
                logger.info(
                    "[%s] TimesFM fail-closed veto propagated (strategy=%s, risk_multiplier=%r -> 0.0)",
                    symbol,
                    source_strategy_id,
                    raw_m,
                )
                return 0.0, risk_ceiling
            if source_strategy_id == "equity_intraday_gap_fade":
                eff_m = max(0.80, min(1.25, raw_m))
            else:
                eff_m = max(min_mult, min(max_mult, raw_m))
            if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True) and not allow_boost:
                eff_m = min(eff_m, 1.0)
            risk_pct *= eff_m
            if risk_ceiling is not None and allow_boost and eff_m > 1.0:
                risk_ceiling = min(hard_cap_pct, risk_ceiling * eff_m)
            logger.info(f"[{symbol}] TimesFM 3-frame smooth sizing applied: {eff_m:.2f}x")
        elif isinstance(timesfm_meta, dict) and isinstance(timesfm_meta.get("3frame"), dict):
            strat_res = evaluate_strategy_timesfm_sizing(
                strategy_id=source_strategy_id,
                frame_metrics=timesfm_meta["3frame"],
                rule_override=rule_override,
            )
            if strat_res is not None:
                eff_m, reason = strat_res
                if not math.isfinite(eff_m) or eff_m <= 0.0:
                    logger.info("[%s] TimesFM strategy 3-frame veto (%s): %s", symbol, source_strategy_id, reason)
                    return 0.0, risk_ceiling
                if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True) and not allow_boost:
                    eff_m = min(eff_m, 1.0)
                risk_pct *= eff_m
                if risk_ceiling is not None and allow_boost and eff_m > 1.0:
                    risk_ceiling = min(hard_cap_pct, risk_ceiling * eff_m)
                logger.info("[%s] TimesFM strategy 3-frame sizing: %.2fx (%s)", symbol, eff_m, reason)
        elif source_strategy_id == "london_gold_breakout" and rule_override is None:
            logger.debug("[%s] TimesFM sizing neutral 1.00x for london_gold_breakout", symbol)
        else:
            provider = get_default_risk_data_provider(session=session)
            tf_lookup = resolve_timesfm_timeframe(source_strategy_id)
            tfm_fc = (
                await provider.get_latest_timesfm_forecast(
                    symbol=symbol, timeframe=tf_lookup, max_age_hours=18.0, as_of=as_of, session=session
                )
                if provider
                else None
            )
            if isinstance(tfm_fc, dict) and tfm_fc and tfm_fc.get("is_fallback", False):
                om = resolve_timesfm_outage_multiplier(outage_policy, strategy_id=source_strategy_id, vix=vix_val)
                return (0.0, risk_ceiling) if om <= 0.0 else (risk_pct * om, risk_ceiling)
            if (
                not is_backtest_run
                and (tfm_fc is None or not tfm_fc)
                and (explicit_outage_policy is not None or source_strategy_id == "equity_gap_fade_bear_short")
            ):
                om = resolve_timesfm_outage_multiplier(outage_policy, strategy_id=source_strategy_id, vix=vix_val)
                return (0.0, risk_ceiling) if om <= 0.0 else (risk_pct * om, risk_ceiling)
            if isinstance(tfm_fc, dict) and tfm_fc and not tfm_fc.get("is_fallback", False):
                sota_meta = tfm_fc.get("sota_meta") if isinstance(tfm_fc.get("sota_meta"), dict) else None
                vol_ratio = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
                strat_res = evaluate_strategy_timesfm_sizing(
                    strategy_id=source_strategy_id,
                    sota_meta=sota_meta,
                    fallback_vol_ratio=vol_ratio,
                    rule_override=rule_override,
                )
                if strat_res is not None:
                    eff_m, reason = strat_res
                    if not math.isfinite(eff_m) or eff_m <= 0.0:
                        logger.info("[%s] TimesFM strategy forecast veto (%s): %s", symbol, source_strategy_id, reason)
                        return 0.0, risk_ceiling
                    if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True) and not allow_boost:
                        eff_m = min(eff_m, 1.0)
                    risk_pct *= eff_m
                    if risk_ceiling is not None and allow_boost and eff_m > 1.0:
                        risk_ceiling = min(hard_cap_pct, risk_ceiling * eff_m)
                    logger.info("[%s] TimesFM strategy sizing: %.2fx (%s)", symbol, eff_m, reason)
                else:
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
                    elif quantiles and tfm_calc is None and source_strategy_id not in defensive_set:
                        soft_m = compute_track_a_soft_skew_multiplier(quantiles, entry_price, direction=direction)
                        if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True) and not allow_boost:
                            soft_m = min(soft_m, 1.0)
                        if soft_m != 1.0:
                            risk_pct *= soft_m
                            if risk_ceiling is not None and allow_boost and soft_m > 1.0:
                                risk_ceiling = min(hard_cap_pct, risk_ceiling * soft_m)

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
        if as_of is not None:
            logger.debug(f"[{symbol}] TimesFM sizing adjustment skipped in PIT replay (non-fatal): {tfm_err}")
        else:
            logger.warning(f"[{symbol}] TimesFM sizing adjustment failed (non-fatal): {tfm_err}")

    if risk_ceiling is not None and risk_pct > risk_ceiling:
        risk_pct = risk_ceiling
    return risk_pct, risk_ceiling


__all__ = ["apply_timesfm_sizing_multiplier"]
