"""
Core Position Sizing Math, Regime Multipliers, and Instrument Spec Resolution.
"""

import asyncio
import dataclasses
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import inspect
import logging
import math
from typing import Any, Callable


def _parse_finite_float(val: object, *, allow_zero: bool = False) -> float | None:
    """Parse finite numeric input (rejecting bool and non-finite values), or None."""
    if isinstance(val, bool) or not isinstance(val, (int, float, Decimal, str)):
        return None
    try:
        f_val = float(val)
    except TypeError, ValueError, OverflowError:
        return None
    if not math.isfinite(f_val):
        return None
    if allow_zero:
        return f_val if f_val >= 0.0 else None
    return f_val if f_val > 0.0 else None


def _clean_finite_or_zero(val: object) -> float:
    """Return finite float value (excluding bool) for rejection diagnostics, else 0.0."""
    parsed = _parse_finite_float(val, allow_zero=True)
    if parsed is not None:
        return parsed
    if not isinstance(val, bool) and isinstance(val, (int, float, Decimal)):
        try:
            f_val = float(val)
            return f_val if math.isfinite(f_val) else 0.0
        except TypeError, ValueError, OverflowError:
            return 0.0
    return 0.0


from monika.core.risk.quant_scorecard import is_ai_discretionary_source
from monika.domain.market.direction import try_normalize_direction
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes
from monika.domain.risk.instruments.instruments import (
    DEFAULT_INSTRUMENTS,
    G10_USD_RATES,
    InstrumentSpec,
    get_instrument_spec,
    make_equity_cfd_spec,
    parse_broker_symbol_info,
)

logger = logging.getLogger("monika.domain.risk.position_sizing")


def sizing_result_to_dict(res: Any) -> dict[str, Any]:
    """Convert SizingResult into the canonical public dictionary contract."""
    return {
        "symbol": res.symbol,
        "direction": res.direction,
        "recommended_lots": res.recommended_lots,
        "raw_lots": res.raw_lots,
        "risk_amount_usd": res.risk_amount_usd,
        "risk_percent": res.risk_percent,
        "sl_pips": res.sl_distance_pips,
        "pip_value": res.pip_value_per_lot,
        "is_valid": res.is_valid,
        "rejection_reasons": res.rejection_reasons,
        "summary": res.summary(),
    }


def resolve_bounded_risk_percent(
    sizer: Any,
    base_pct: float,
    risk_cfg: dict[str, Any],
    symbol: str,
    *,
    signal_mult: float | None = None,
    slot_decay_mult: float | None = None,
    enforce_ceiling: bool = False,
) -> tuple[float, float | None]:
    """Combine signal and slot-decay multipliers without double-compounding upside boosts."""
    eff_pct = float(base_pct)
    sig_m = max(0.0, float(signal_mult)) if signal_mult is not None else 1.0
    slot_m = max(0.0, float(slot_decay_mult)) if slot_decay_mult is not None else 1.0
    downside_factor = (sig_m if sig_m < 1.0 else 1.0) * (slot_m if slot_m < 1.0 else 1.0)
    upward_sig = sig_m if sig_m > 1.0 else 1.0
    upward_slot = slot_m if slot_m > 1.0 else 1.0

    if not enforce_ceiling:
        upside_factor = (
            upward_sig * upward_slot
            if (signal_mult is None or slot_decay_mult is None)
            else max(upward_sig, upward_slot)
        )
        return eff_pct * downside_factor * upside_factor, None

    raw_dyn_max = risk_cfg.get("dynamic_risk_max_pct") if isinstance(risk_cfg, dict) else None
    cfg_base = float(
        (risk_cfg.get("risk_percent_per_trade") if isinstance(risk_cfg, dict) else None)
        or sizer._current_risk_percent()
    )
    max_base_cap = float(raw_dyn_max) if raw_dyn_max is not None else cfg_base
    if isinstance(risk_cfg, dict) and not risk_cfg.get("dynamic_risk_scaling", True):
        max_base_cap = min(max_base_cap, cfg_base)

    from monika.domain.risk.portfolio_optimizer import get_asset_group as get_opt_group

    is_metal = get_opt_group(symbol) == "METALS"
    metals_cfg_mult = (
        max(1.0, float(risk_cfg.get("metals_risk_multiplier", 1.0) or 1.0))
        if (is_metal and isinstance(risk_cfg, dict))
        else 1.0
    )
    if is_metal and upward_slot > 1.0:
        applied_metals = min(upward_slot, metals_cfg_mult)
        upside_factor = min(max(upward_sig, upward_slot), applied_metals)
        ceiling_pct = max_base_cap * applied_metals * downside_factor
    else:
        upside_factor = 1.0
        ceiling_pct = max_base_cap * downside_factor

    return min(eff_pct * downside_factor * upside_factor, ceiling_pct), ceiling_pct


def resolve_ai_risk_multiplier(
    settings: Any,
    *,
    risk_cfg: dict[str, Any],
    is_ai_discretionary: bool = False,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> float:
    """Resolve clamped ai_risk_multiplier in hybrid mode for AI discretionary trades."""
    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    raw_mode = (trading_cfg.get("decision_mode") if isinstance(trading_cfg, dict) else None) or (
        settings.get("decision_mode") if isinstance(settings, dict) else None
    )
    if str(raw_mode or "ai").strip().lower() != "hybrid":
        return 1.0

    explicit_slot = source_strategy_id is not None or decision_source is not None
    is_ai = bool(is_ai_discretionary) or (
        explicit_slot and is_ai_discretionary_source(source_strategy_id, decision_source)
    )
    if not is_ai:
        return 1.0

    raw_mult = risk_cfg.get("ai_risk_multiplier", 1.0) if isinstance(risk_cfg, dict) else 1.0
    if raw_mult is None or isinstance(raw_mult, bool):
        return 1.0
    try:
        mult = float(raw_mult)
    except TypeError, ValueError:
        return 1.0
    return max(0.1, min(1.5, mult)) if math.isfinite(mult) else 1.0


def apply_vix_multiplier(
    risk_pct: float, risk_cfg: dict[str, Any], vix_level: float | None, *, default_defensive: bool
) -> float:
    """Apply VIX regime scaling to risk_pct when enabled."""
    if not risk_cfg.get("vix_risk_adjustment", True):
        return risk_pct
    vix_thresholds = risk_cfg.get("vix_thresholds", {}) if isinstance(risk_cfg, dict) else {}
    normal = vix_thresholds.get("normal", 15)
    caution = vix_thresholds.get("caution", 20)
    defensive = vix_thresholds.get("defensive", 25)
    pause_thr = vix_thresholds.get("pause", 30)
    if vix_level is None:
        if not default_defensive:
            return risk_pct
        vix_val = float(defensive)
    else:
        try:
            vix_val = float(vix_level)
        except TypeError, ValueError:
            vix_val = float("nan")
    if not math.isfinite(vix_val):
        return risk_pct * 0.25
    if vix_val < normal:
        return risk_pct
    if vix_val < caution:
        return risk_pct * 0.85
    if vix_val < defensive:
        return risk_pct * 0.70
    if vix_val < pause_thr:
        return risk_pct * 0.50
    return risk_pct * 0.25


async def get_regime_size_multiplier(
    session: Any,
    symbol: str,
    settings: dict[str, Any] | None,
    as_of: datetime | None = None,
    override_mult: float | None = None,
) -> float:
    """Resolve ADX/regime size multiplier via configured domain port."""
    if override_mult is not None:
        return float(override_mult)
    try:
        from monika.domain.ports import get_default_regime_classifier

        classifier_fn: Callable[..., Any] | None = get_default_regime_classifier()
        if classifier_fn is not None and callable(classifier_fn):
            res: Any = classifier_fn(session, symbol, settings, as_of=as_of)
            regime = (await res) if inspect.isawaitable(res) else res
            if isinstance(regime, dict):
                mult = float(regime.get("size_multiplier", 1.0))
                if mult < 1.0:
                    logger.info(
                        f"[{symbol}] Regime-based size reduction: {mult:.2f}x "
                        f"(regime={regime.get('regime')}, quality={float(regime.get('composite_quality', 1.0)):.2f})"
                    )
                return mult
        return 1.0
    except Exception as e:
        logger.debug(f"Regime classification failed for sizing, defaulting to 1.0: {e}")
        return 1.0


async def apply_dynamic_session_risk_multipliers(
    sizer: Any,
    session: Any,
    symbol: str,
    direction: str,
    entry_price: float,
    risk_pct: float,
    base_risk_pct: float,
    risk_ceiling: float | None,
    risk_cfg: dict[str, Any],
    settings_dict: dict[str, Any],
    vix_level: float | None,
    as_of: datetime | None,
    is_paper: bool,
    enforce_ceiling: bool,
) -> tuple[float, bool, float]:
    """Apply VIX, ADX regime, TimesFM 3.0, EVT fat-tail, streak loss, and churn multipliers."""
    streak_applied = False
    streak_scale_mult = 1.0
    risk_pct = apply_vix_multiplier(risk_pct, risk_cfg, vix_level, default_defensive=True)

    regime_multiplier = await sizer._get_regime_size_multiplier(session, symbol, as_of=as_of)
    if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True):
        regime_multiplier = min(regime_multiplier, 1.0)
    risk_pct = risk_pct * regime_multiplier
    if regime_multiplier < 1.0:
        logger.info(f"Regime-based size reduction for {symbol}: {regime_multiplier:.2f}x (ADX-based)")

    try:
        from monika.domain.ports import get_default_risk_data_provider, get_default_timesfm_alpha_calculator

        provider = get_default_risk_data_provider(session=session)
        tfm_fc = (
            await provider.get_latest_timesfm_forecast(
                symbol=symbol, timeframe="H1", max_age_hours=8.0, as_of=as_of, session=session
            )
            if provider
            else None
        )
        if isinstance(tfm_fc, dict) and tfm_fc and not tfm_fc.get("is_fallback", False):
            vol_ratio = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
            if math.isfinite(vol_ratio) and vol_ratio >= 1.40:
                risk_pct *= 0.75
                logger.info(
                    f"[{symbol}] TimesFM high dispersion tail-risk reduction applied: 0.75x (expansion_ratio={vol_ratio:.2f})"
                )
            quantiles = tfm_fc.get("quantiles", {})
            tfm_calc = get_default_timesfm_alpha_calculator()
            if quantiles and tfm_calc is not None:
                skew_alpha = tfm_calc.calculate_skew_from_quantiles(quantiles, current_price=entry_price)
                skew_mult = tfm_calc.get_sizing_multiplier(skew_alpha, direction=direction)
                if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True):
                    skew_mult = min(skew_mult, 1.0)
                if skew_mult != 1.0:
                    risk_pct *= skew_mult
                    logger.info(
                        f"[{symbol}] TimesFM skew multiplier applied: {skew_mult:.2f}x "
                        f"(bias={skew_alpha.get('bias')}, skew={skew_alpha.get('skew_ratio')})"
                    )
    except Exception as tfm_err:
        logger.debug(f"[{symbol}] TimesFM sizing adjustment non-fatal: {tfm_err}")

    try:
        from monika.domain.ports import get_default_evt_tail_calculator, get_default_risk_data_provider

        evt_calc_fn = get_default_evt_tail_calculator()
        risk_provider = get_default_risk_data_provider(session=session)
        if evt_calc_fn is not None and risk_provider is not None:
            bars = await risk_provider.get_recent_price_bars(
                symbol=symbol, timeframe="H1", limit=100, as_of=as_of, session=session
            )
            if bars and len(bars) >= 30:
                import numpy as np

                c_arr = np.array([float(b["close"]) for b in bars], dtype=float)
                evt_res = evt_calc_fn(np.diff(c_arr) / np.maximum(c_arr[:-1], 1e-8))
                evt_mult = float(evt_res.get("risk_sizing_multiplier", 1.0))
                if evt_mult < 1.0:
                    risk_pct *= evt_mult
                    logger.info(
                        f"[{symbol}] EVT fat-tail risk reduction applied: {evt_mult:.2f}x "
                        f"(regime={evt_res.get('tail_risk_regime')}, xi={evt_res.get('shape_xi')})"
                    )
    except Exception as evt_err:
        logger.debug(f"[{symbol}] EVT tail risk adjustment non-fatal: {evt_err}")

    try:
        paper_cfg = settings_dict.get("trading", {}).get("paper_trading", {})
        if not paper_cfg or not isinstance(paper_cfg, dict):
            paper_cfg = (
                settings_dict.get("paper_trading", {}) if isinstance(settings_dict.get("paper_trading"), dict) else {}
            )
        if paper_cfg.get("streak_loss_policy", "warn_and_scale") == "warn_and_scale":
            from monika.domain.ports import get_default_risk_data_provider

            repo = get_default_risk_data_provider(session=session)
            if repo is not None:
                streak_count = await repo.get_loss_streak(is_paper=is_paper, as_of=as_of, session=session)
                if streak_count >= 3:
                    scale_mult = float(paper_cfg.get("streak_risk_scale_factor", 0.5))
                    risk_pct *= scale_mult
                    streak_applied = True
                    streak_scale_mult = scale_mult
                    logger.info(
                        f"[{symbol}] Streak loss risk scaling applied: {scale_mult:.2f}x ({streak_count} consecutive losses)"
                    )
    except Exception as streak_err:
        logger.debug(f"[{symbol}] Streak loss sizing adjustment non-fatal: {streak_err}")

    try:
        from monika.domain.ports import get_default_risk_data_provider

        repo = get_default_risk_data_provider(session=session)
        if repo is not None:
            recent_count = await repo.get_daily_trades_count(
                symbol=symbol, is_paper=is_paper, as_of=as_of, session=session
            )
            if recent_count >= 3:
                churn_mult = max(0.4, 1.0 / (1.0 + 0.15 * float(recent_count - 2)))
                risk_pct *= churn_mult
                logger.info(
                    f"[{symbol}] Turnover churn penalty applied: {churn_mult:.2f}x (recent 24h trades={recent_count})"
                )
    except Exception as turn_err:
        logger.debug(f"[{symbol}] Turnover churn check non-fatal: {turn_err}")

    min_multiplier_floor = float(risk_cfg.get("min_risk_multiplier_floor", 0.20))
    if base_risk_pct > 0 and (risk_pct / base_risk_pct) < min_multiplier_floor:
        clamped_risk = base_risk_pct * min_multiplier_floor
        logger.info(
            f"[{symbol}] Combined risk multiplier ({risk_pct / base_risk_pct:.4f}x) "
            f"clamped to global floor {min_multiplier_floor:.2f}x: {risk_pct:.3f}% -> {clamped_risk:.3f}%"
        )
        risk_pct = clamped_risk

    if risk_ceiling is not None and risk_pct > risk_ceiling:
        risk_pct = risk_ceiling
    return risk_pct, streak_applied, streak_scale_mult


def calculate_core_sizing(
    sizer: Any,
    result_cls: Any,
    *,
    symbol: str,
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float | None,
    account_equity: float,
    risk_pct: float,
    spec: InstrumentSpec,
    is_cent: bool = False,
    streak_applied: bool = False,
    streak_scale_mult: float = 1.0,
    live_used_margin: float = 0.0,
    mt5_margin_usd: float | None = None,
    is_backtest_run: bool = False,
    emit_log: bool = True,
    **kwargs: Any,
) -> Any:
    """Single canonical Decimal + fail-closed sizing engine shared by sync & async paths."""
    risk_cfg = sizer._risk_cfg()
    rejections: list[str] = []

    eq_clean = _clean_finite_or_zero(account_equity)
    rp_clean = _clean_finite_or_zero(risk_pct)
    ep_clean = _clean_finite_or_zero(entry_price)
    sl_clean = _clean_finite_or_zero(stop_loss)
    tp_clean = _parse_finite_float(take_profit) if take_profit is not None else None

    risk_pct_val = _parse_finite_float(risk_pct)
    if risk_pct_val is None:
        msg = "risk_pct must be strictly positive (> 0); non-positive risk / negative expectancy allocated"
        return sizer._invalid(symbol, direction, ep_clean, sl_clean, tp_clean, eq_clean, rp_clean, [msg])

    equity_val = _parse_finite_float(account_equity)
    if equity_val is None:
        msg = "account_equity must be positive and finite"
        return sizer._invalid(symbol, direction, ep_clean, sl_clean, tp_clean, eq_clean, risk_pct_val, [msg])

    entry_val = _parse_finite_float(entry_price)
    sl_val = _parse_finite_float(stop_loss)
    tp_val: float | None = None
    if take_profit is not None:
        tp_val = _parse_finite_float(take_profit)
        if tp_val is None:
            msg = "entry_price, stop_loss, or take_profit is zero, negative, or non-finite"
            return sizer._invalid(symbol, direction, ep_clean, sl_clean, None, equity_val, risk_pct_val, [msg])
    if entry_val is None or sl_val is None:
        msg = "entry_price, stop_loss, or take_profit is zero, negative, or non-finite"
        return sizer._invalid(symbol, direction, ep_clean, sl_clean, tp_val, equity_val, risk_pct_val, [msg])

    live_margin_val = _parse_finite_float(live_used_margin, allow_zero=True)
    if live_margin_val is None:
        msg = f"Invalid live_used_margin={live_used_margin!r} (must be finite >= 0, fail-closed)"
        return sizer._invalid(symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, [msg])

    mt5_margin_val: float | None = None
    if mt5_margin_usd is not None:
        mt5_margin_val = _parse_finite_float(mt5_margin_usd, allow_zero=True)
        if mt5_margin_val is None:
            msg = f"Invalid mt5_margin_usd={mt5_margin_usd!r} (must be finite >= 0, fail-closed)"
            return sizer._invalid(symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, [msg])

    min_rr_val = _parse_finite_float(getattr(sizer, "min_rr", 1.5), allow_zero=True)
    if min_rr_val is None:
        msg = f"Invalid min_rr configuration {getattr(sizer, 'min_rr', None)!r} (fail-closed)"
        return sizer._invalid(symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, [msg])

    if spec is None:
        return sizer._invalid(
            symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, ["Missing instrument spec"]
        )

    digits_raw = getattr(spec, "digits", None)
    pip_size_val = _parse_finite_float(getattr(spec, "pip_size", None))
    pip_val = _parse_finite_float(getattr(spec, "pip_value_per_lot", None))
    lot_step_val = _parse_finite_float(getattr(spec, "lot_step", None))
    min_lot_val = _parse_finite_float(getattr(spec, "min_lot", None))
    max_lot_val = _parse_finite_float(getattr(spec, "max_lot", None))
    contract_size_val = _parse_finite_float(getattr(spec, "contract_size", None), allow_zero=True)
    stops_level_val = _parse_finite_float(getattr(spec, "stops_level_pips", None), allow_zero=True)
    if (
        isinstance(digits_raw, bool)
        or not isinstance(digits_raw, int)
        or digits_raw < 0
        or digits_raw > 12
        or pip_size_val is None
        or pip_val is None
        or lot_step_val is None
        or min_lot_val is None
        or max_lot_val is None
        or max_lot_val < min_lot_val
        or contract_size_val is None
        or stops_level_val is None
    ):
        msg = f"Invalid instrument specification for {symbol} (non-finite/non-positive/bool field, fail-closed)"
        return sizer._invalid(symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, [msg])

    norm_dir = try_normalize_direction(direction)
    if norm_dir is None:
        msg = f"Invalid trade direction {direction!r} (fail-closed)"
        return sizer._invalid(symbol, str(direction or ""), entry_val, sl_val, tp_val, equity_val, risk_pct_val, [msg])
    direction = norm_dir

    if direction == "buy" and sl_val >= entry_val:
        rejections.append("For BUY: stop_loss must be below entry_price")
    elif direction == "sell" and sl_val <= entry_val:
        rejections.append("For SELL: stop_loss must be above entry_price")

    if tp_val is not None:
        if direction == "buy" and tp_val <= entry_val:
            rejections.append("For BUY: take_profit must be above entry_price")
        elif direction == "sell" and tp_val >= entry_val:
            rejections.append("For SELL: take_profit must be below entry_price")

    vol_parity_cfg = risk_cfg.get("volatility_parity", {}) if isinstance(risk_cfg, dict) else {}
    raw_atr = kwargs.get("avg_atr") if "avg_atr" in kwargs else kwargs.get("atr")
    avg_atr: float | None = None
    if raw_atr is not None:
        atr_f = _parse_finite_float(raw_atr)
        if atr_f is None:
            rejections.append(f"Invalid ATR value {raw_atr!r} (must be finite > 0)")
        else:
            avg_atr = atr_f

    try:
        d_entry, d_sl = Decimal(str(entry_val)), Decimal(str(sl_val))
        d_pip_size, d_digits = Decimal(str(pip_size_val)), Decimal(10) ** -digits_raw
        d_sl_distance_price = abs(d_entry - d_sl).quantize(d_digits, rounding=ROUND_HALF_UP)
        sl_distance_price = float(d_sl_distance_price)
        d_sl_distance_pips = d_sl_distance_price / d_pip_size
        sl_distance_pips = float(d_sl_distance_pips)
        d_risk_amount_usd = Decimal(str(equity_val)) * (Decimal(str(risk_pct_val)) / Decimal("100.0"))
        risk_amount_usd = float(d_risk_amount_usd)
        d_pip_val = Decimal(str(pip_val))
        d_denom = d_sl_distance_pips * d_pip_val
        d_raw_lots = (d_risk_amount_usd / d_denom) if d_denom > 0 else Decimal("0")
        raw_lots = float(d_raw_lots)
    except (InvalidOperation, ValueError, ZeroDivisionError, OverflowError) as exc:
        msg = f"Decimal sizing arithmetic failed for {symbol} ({exc}; fail-closed)"
        return sizer._invalid(symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, [msg])

    if not all(math.isfinite(v) for v in (sl_distance_price, sl_distance_pips, risk_amount_usd, raw_lots)):
        msg = f"Non-finite intermediate sizing value for {symbol} (fail-closed)"
        return sizer._invalid(symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, [msg])

    if sl_distance_price < pip_size_val:
        rejections.append(f"SL distance ({sl_distance_price}) is smaller than 1 pip ({pip_size_val})")

    if stops_level_val > 0 and sl_distance_pips < stops_level_val:
        rejections.append(
            f"SL distance ({sl_distance_pips} pips) is smaller than broker minimum stops level ({stops_level_val} pips)"
        )

    if sl_distance_pips <= 0 or d_denom <= 0:
        rejections.append("Cannot calculate lot size: pip_value or SL distance is zero")
        raw_lots = 0.0
        d_raw_lots = Decimal("0")

    recommended_lots = sizer._round_lots(raw_lots, lot_step_val)
    raw_max_risk_cap = sizer._resolve_max_risk_cap(risk_cfg)
    if (
        isinstance(raw_max_risk_cap, bool)
        or not isinstance(raw_max_risk_cap, (int, float))
        or math.isnan(float(raw_max_risk_cap))
        or float(raw_max_risk_cap) <= 0.0
    ):
        rejections.append(f"Invalid max_risk_amount_usd configuration {raw_max_risk_cap!r} (fail-closed)")
        max_risk_cap = 0.0
    else:
        max_risk_cap = float(raw_max_risk_cap)

    use_cent_divisor = is_cent and getattr(spec, "_source", "default") != "mt5_live"
    d_cent_divisor = Decimal("100") if use_cent_divisor else Decimal("1")

    if raw_lots > 0.0 and recommended_lots < min_lot_val:
        try:
            d_min_lot = Decimal(str(min_lot_val))
            d_min_lot_risk_usd = (d_min_lot * d_sl_distance_pips * d_pip_val) / d_cent_divisor
            min_lot_risk_usd = float(d_min_lot_risk_usd)
        except InvalidOperation, ValueError, ZeroDivisionError, OverflowError:
            min_lot_risk_usd = float("inf")
            d_min_lot_risk_usd = Decimal("Infinity")
        within_budget = (
            math.isfinite(min_lot_risk_usd)
            and d_min_lot_risk_usd <= d_risk_amount_usd
            and min_lot_risk_usd <= max_risk_cap
            and (use_cent_divisor or d_raw_lots >= Decimal(str(min_lot_val)))
        )
        if within_budget:
            recommended_lots = min_lot_val
            logger.debug(
                f"Lot size bumped from {raw_lots:.4f} to broker minimum {min_lot_val} "
                f"(risk ${min_lot_risk_usd:.2f} <= budget ${risk_amount_usd:.2f})"
            )
        else:
            rejections.append(
                f"Calculated lot size ({raw_lots:.4f}) is below broker minimum ({min_lot_val}), "
                f"and broker minimum lot risk (${min_lot_risk_usd:.2f}) exceeds risk budget (${risk_amount_usd:.2f})"
            )
            recommended_lots = 0.0
    elif raw_lots <= 0.0:
        recommended_lots = 0.0
        rejections.append("Calculated lot size is zero or non-positive")

    if streak_applied and raw_lots < min_lot_val:
        rejections.append(
            f"Loss streak scaling reduced lot size ({raw_lots:.4f}) below broker minimum lot ({min_lot_val}); "
            "trade rejected to preserve capital"
        )
        recommended_lots = 0.0
    elif len(rejections) == 0 and math.isfinite(recommended_lots) and recommended_lots >= min_lot_val:
        pass
    else:
        if len(rejections) == 0:
            rejections.append(f"Calculated lot size ({recommended_lots}) is below broker minimum ({min_lot_val})")
        recommended_lots = 0.0

    if (
        not kwargs.get("deterministic_quant", False)
        and isinstance(vol_parity_cfg, dict)
        and vol_parity_cfg.get("enabled", False)
        and entry_val > 0
        and (sl_distance_price > 0 or avg_atr is not None)
    ):
        value_per_unit = pip_val / pip_size_val
        effective_dist = sl_distance_price if sl_distance_price > 0 else (avg_atr or 0.0)
        denom_vp = effective_dist * value_per_unit
        if not math.isfinite(denom_vp) or denom_vp <= 0.0:
            rejections.append("Volatility-parity denominator is non-finite or non-positive (fail-closed)")
            recommended_lots = 0.0
        else:
            desired_lot = float(d_risk_amount_usd) / denom_vp
            if not math.isfinite(desired_lot) or desired_lot <= 0.0:
                rejections.append("Volatility-parity lot is non-finite or non-positive (fail-closed)")
                recommended_lots = 0.0
            elif desired_lot < min_lot_val:
                rejections.append(
                    f"Volatility-parity lot ({desired_lot:.4f}) < broker min_lot ({min_lot_val}); skipped to prevent oversizing"
                )
                recommended_lots = 0.0
            else:
                recommended_lots = sizer._round_lots(desired_lot, lot_step_val)

    max_lot_cfg = risk_cfg.get("max_lot_per_symbol")
    if max_lot_cfg is None:
        max_lot_cfg = risk_cfg.get("max_lot_size")
    if max_lot_cfg is not None:
        max_lot_cfg_val = _parse_finite_float(max_lot_cfg)
        if max_lot_cfg_val is None:
            rejections.append(f"Invalid max_lot configuration {max_lot_cfg!r} (fail-closed)")
            recommended_lots = 0.0
        else:
            recommended_lots = min(max_lot_cfg_val, recommended_lots)
    recommended_lots = min(max_lot_val, recommended_lots)
    recommended_lots = sizer._round_lots(recommended_lots, lot_step_val)

    if not math.isfinite(recommended_lots) or recommended_lots < min_lot_val:
        if len(rejections) == 0:
            rejections.append(f"Capped lot size ({recommended_lots}) is below broker minimum ({min_lot_val})")
        recommended_lots = 0.0

    try:
        d_actual_risk = (Decimal(str(recommended_lots)) * d_sl_distance_pips * d_pip_val) / d_cent_divisor
        actual_risk_usd = float(d_actual_risk)
    except InvalidOperation, ValueError, ZeroDivisionError, OverflowError:
        actual_risk_usd = float("inf")
    if not math.isfinite(actual_risk_usd) or actual_risk_usd > max_risk_cap:
        rejections.append(f"Actual risk (${actual_risk_usd:.2f}) exceeds configured risk limit of ${max_risk_cap:.2f}")

    if contract_size_val > 0 and entry_val > 0 and recommended_lots > 0:
        is_eq = is_equity_cfd_symbol(symbol)
        clean_alpha = strip_broker_affixes(symbol)
        is_forex = (not is_eq) and len(clean_alpha) == 6 and clean_alpha.isalpha()
        if is_forex and clean_alpha.startswith("USD"):
            notional_per_lot = contract_size_val
        elif is_forex and not clean_alpha.endswith("USD"):
            base_curr = clean_alpha[:3]
            base_to_usd = G10_USD_RATES.get(base_curr, 1.0)
            if base_curr in ("CAD", "CHF", "JPY"):
                base_to_usd = 1.0 / base_to_usd if base_to_usd > 0 else 1.0
            notional_per_lot = contract_size_val * base_to_usd
        else:
            notional_per_lot = contract_size_val * entry_val
        notional = recommended_lots * notional_per_lot
        max_notional = equity_val * 20

        if (
            not math.isfinite(notional_per_lot)
            or notional_per_lot <= 0.0
            or not math.isfinite(notional)
            or notional <= 0.0
            or not math.isfinite(max_notional)
            or max_notional <= 0.0
        ):
            rejections.append("Notional exposure calculation is non-finite or non-positive (fail-closed)")
            recommended_lots = 0.0
        elif notional > max_notional:
            capped_lots = sizer._round_lots(max_notional / notional_per_lot, lot_step_val)
            if not math.isfinite(capped_lots) or capped_lots < min_lot_val:
                rejections.append(f"Notional cap reduced lot size below minimum ({min_lot_val})")
                recommended_lots = 0.0
            elif capped_lots < recommended_lots:
                logger.info(
                    f"[{symbol}] Lot size capped from {recommended_lots} to {capped_lots} "
                    f"(notional exposure limit: {max_notional:.0f} USD)"
                )
                recommended_lots = capped_lots
                notional = recommended_lots * notional_per_lot
            else:
                rejections.append("Notional exposure exceeds maximum leverage cap (fail-closed)")
                recommended_lots = 0.0

        raw_min_margin_pct = risk_cfg.get("min_margin_level_pct", 200.0) if isinstance(risk_cfg, dict) else 200.0
        if raw_min_margin_pct is None:
            min_margin_level_pct: float | None = 200.0
        else:
            min_margin_level_pct = _parse_finite_float(raw_min_margin_pct, allow_zero=True)
        if min_margin_level_pct is None:
            rejections.append(f"Invalid min_margin_level_pct configuration {raw_min_margin_pct!r} (fail-closed)")
            recommended_lots = 0.0
        else:
            est_pos_margin = (
                mt5_margin_val
                if mt5_margin_val is not None
                else (notional * (0.20 if is_eq else 0.01) if (math.isfinite(notional) and notional > 0) else None)
            )
            if est_pos_margin is not None and not math.isfinite(est_pos_margin):
                rejections.append("Estimated position margin is non-finite (fail-closed)")
                recommended_lots = 0.0
            elif est_pos_margin and est_pos_margin > 0 and min_margin_level_pct > 0:
                max_total_margin = equity_val / (min_margin_level_pct / 100.0)
                remaining_margin_budget = max_total_margin - live_margin_val
                if not math.isfinite(max_total_margin) or not math.isfinite(remaining_margin_budget):
                    rejections.append("Margin headroom calculation is non-finite (fail-closed)")
                    recommended_lots = 0.0
                elif est_pos_margin > remaining_margin_budget:
                    if remaining_margin_budget <= 0 or recommended_lots <= 0:
                        rejections.append(
                            f"Insufficient free margin headroom to maintain >= {min_margin_level_pct:.0f}% margin level"
                        )
                    else:
                        scaled_lots = sizer._round_lots(
                            recommended_lots * (remaining_margin_budget / est_pos_margin), lot_step_val
                        )
                        if not math.isfinite(scaled_lots) or scaled_lots < min_lot_val:
                            rejections.append(
                                f"Margin buffer guard (>={min_margin_level_pct:.0f}%) reduced lot below min_lot ({min_lot_val})"
                            )
                        else:
                            logger.info(
                                f"[{symbol}] Margin buffer scaled lots {recommended_lots} -> {scaled_lots} "
                                f"(projected margin={live_margin_val + est_pos_margin:.2f}, budget={max_total_margin:.2f})"
                            )
                            recommended_lots = scaled_lots

    rr_ratio: float | None = None
    if tp_val is not None:
        if sl_distance_price <= 0 or not math.isfinite(sl_distance_price):
            rejections.append("Cannot evaluate R:R ratio: non-positive or non-finite SL distance (fail-closed)")
        else:
            rr_ratio = abs(tp_val - entry_val) / sl_distance_price
            if not math.isfinite(rr_ratio) or rr_ratio <= 0.0:
                rr_ratio = None
                rejections.append("Computed R:R ratio is non-finite or non-positive (fail-closed)")
            elif (rr_ratio + 1e-4) < min_rr_val:
                rejections.append(f"R:R ratio {rr_ratio:.2f} is below minimum {min_rr_val:.1f}. Move TP or tighten SL.")

    if len(rejections) == 0 and (not math.isfinite(recommended_lots) or recommended_lots < min_lot_val):
        rejections.append("Final lot size is non-finite or below broker minimum (fail-closed)")

    is_valid = len(rejections) == 0
    if not is_valid:
        recommended_lots = 0.0

    meta = {"streak_scaled": streak_applied, "streak_scale_mult": streak_scale_mult} if streak_applied else {}
    src_tag = getattr(spec, "_source", "default")
    p1 = (symbol, direction, entry_val, sl_val, tp_val, equity_val, risk_pct_val, risk_amount_usd)
    p2 = (sl_distance_price, sl_distance_pips, pip_val, raw_lots, recommended_lots, rr_ratio)
    result = result_cls(*p1, *p2, is_valid, rejections, instrument_spec_source=src_tag, metadata=meta)
    if emit_log:
        log_level = logging.DEBUG if is_backtest_run else (logging.INFO if is_valid else logging.WARNING)
        logger.log(log_level, f"PositionSizing: {result.summary()}")
    return result


async def resolve_instrument_spec_dynamic(
    mt5_client: Any,
    session: Any,
    symbol: str,
    as_of: datetime | None = None,
) -> InstrumentSpec | None:
    """Resolve instrument spec dynamically from live MT5 or DB-adjusted defaults."""
    if mt5_client is not None:
        try:
            async with asyncio.timeout(5.0):
                info = await mt5_client.get_symbol_info(symbol)
            if info is not None:
                digits = info.get("digits", 5)
                point = info.get("point", 0.00001)
                pip_size = point * (10 if digits in (5, 3) else 1)
                stops_pts = info.get("stops_level", 0)
                stops_pips = (stops_pts * point) / pip_size if stops_pts > 0 and pip_size > 0 else 0.0
                is_eq = is_equity_cfd_symbol(symbol)
                tick_size = float(info.get("tick_size") or info.get("trade_tick_size") or 0.00001) or 0.00001
                contract_size = float(
                    info.get("contract_size") or info.get("trade_contract_size") or (100.0 if is_eq else 100000.0)
                )
                raw_tv = info.get("tick_value") if info.get("tick_value") is not None else info.get("trade_tick_value")
                tick_value = float(raw_tv) if raw_tv is not None else 0.0
                if tick_value <= 0.0:
                    tick_value = contract_size * tick_size if is_eq else 1.0
                pip_val = tick_value * (1.0 / tick_size) * pip_size
                vmin = float(info.get("volume_min", 0.01) or 0.01)
                vmax = float(info.get("volume_max", 500.0 if is_eq else 100.0) or 100.0)
                vstep = float(info.get("volume_step", 0.01) or 0.01)
                spec = InstrumentSpec(symbol, pip_size, pip_val, contract_size, vmin, vmax, vstep, digits, stops_pips)
                spec._source = "mt5_live"
                return spec
        except Exception as e:
            logger.debug(f"MT5 symbol info unavailable for {symbol}: {e}")

    if is_equity_cfd_symbol(symbol):
        return make_equity_cfd_spec(symbol)

    clean_affix = strip_broker_affixes(symbol)
    if symbol in DEFAULT_INSTRUMENTS or clean_affix in DEFAULT_INSTRUMENTS:
        key = symbol if symbol in DEFAULT_INSTRUMENTS else clean_affix
        spec = dataclasses.replace(DEFAULT_INSTRUMENTS[key], symbol=symbol)
        if symbol in ("USDJPY", "USDCAD", "USDCHF"):
            try:
                from monika.domain.ports import get_default_risk_data_provider

                repo = get_default_risk_data_provider(session=session)
                if repo is not None:
                    bars = await repo.get_recent_price_bars(
                        symbol=symbol, timeframe="H4", limit=1, as_of=as_of, session=session
                    )
                    if bars and bars[-1].get("close", 0) > 0:
                        dynamic_pip_value = (spec.contract_size * spec.pip_size) / float(bars[-1]["close"])
                        spec = dataclasses.replace(spec, pip_value_usd=round(dynamic_pip_value, 4))
            except Exception as dyn_err:
                logger.debug(f"[{symbol}] Failed to dynamically update pip value from DB: {dyn_err}")
        spec._source = "default"
        return spec

    fallback_spec = get_instrument_spec(symbol, mt5_client=mt5_client)
    if fallback_spec:
        return fallback_spec
    logger.error(f"Unknown symbol {symbol} — no MT5 or default instrument specification available.")
    return None


def resolve_instrument_spec_sync(mt5_client: Any, symbol: str) -> InstrumentSpec | None:
    """Resolve instrument specification synchronously from broker client or default SSOT."""
    if mt5_client is not None:
        try:
            info: Any = None
            if hasattr(mt5_client, "symbol_info") and callable(mt5_client.symbol_info):
                info = mt5_client.symbol_info(symbol)
            elif hasattr(mt5_client, "get_symbol_info_sync") and callable(mt5_client.get_symbol_info_sync):
                info = mt5_client.get_symbol_info_sync(symbol)
            elif hasattr(mt5_client, "get_instrument_spec") and callable(mt5_client.get_instrument_spec):
                info = mt5_client.get_instrument_spec(symbol)
            parsed = parse_broker_symbol_info(symbol, info)
            if parsed is not None:
                return parsed
        except Exception as e:
            logger.debug(f"Broker symbol info unavailable for {symbol}: {e}")

    spec = get_instrument_spec(symbol, mt5_client=None)
    if spec is not None:
        spec._source = "default"
        return spec
    logger.error(f"Unknown symbol {symbol} — no MT5 or default instrument specification available.")
    return None
