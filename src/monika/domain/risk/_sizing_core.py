"""
Core Position Sizing Math, Regime Multipliers, and Instrument Spec Resolution.
"""

import asyncio
import dataclasses
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
import inspect
import logging
import math
from typing import Any, Callable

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

    if not math.isfinite(risk_pct) or risk_pct <= 0:
        eq_clean = account_equity if math.isfinite(account_equity) else 0.0
        rp_clean = risk_pct if math.isfinite(risk_pct) else 0.0
        msg = "risk_pct must be strictly positive (> 0); non-positive risk / negative expectancy allocated"
        return sizer._invalid(symbol, direction, entry_price, stop_loss, take_profit, eq_clean, rp_clean, [msg])

    if not account_equity or not math.isfinite(account_equity) or account_equity <= 0:
        eq_clean = account_equity if math.isfinite(account_equity) else 0.0
        msg = "account_equity must be positive and finite"
        return sizer._invalid(symbol, direction, entry_price, stop_loss, take_profit, eq_clean, risk_pct, [msg])

    if (
        not math.isfinite(entry_price)
        or not math.isfinite(stop_loss)
        or entry_price <= 0
        or stop_loss <= 0
        or (take_profit is not None and not math.isfinite(take_profit))
    ):
        ep_clean = entry_price if math.isfinite(entry_price) else 0.0
        sl_clean = stop_loss if math.isfinite(stop_loss) else 0.0
        tp_clean = take_profit if (take_profit is not None and math.isfinite(take_profit)) else None
        msg = "entry_price, stop_loss, or take_profit is zero, negative, or non-finite"
        return sizer._invalid(symbol, direction, ep_clean, sl_clean, tp_clean, account_equity, risk_pct, [msg])

    norm_dir = try_normalize_direction(direction)
    if norm_dir is None:
        msg = f"Invalid trade direction {direction!r} (fail-closed)"
        return sizer._invalid(
            symbol, str(direction or ""), entry_price, stop_loss, take_profit, account_equity, risk_pct, [msg]
        )
    direction = norm_dir

    if direction == "buy" and stop_loss >= entry_price:
        rejections.append("For BUY: stop_loss must be below entry_price")
    elif direction == "sell" and stop_loss <= entry_price:
        rejections.append("For SELL: stop_loss must be above entry_price")

    if take_profit is not None and take_profit > 0:
        if direction == "buy" and take_profit <= entry_price:
            rejections.append("For BUY: take_profit must be above entry_price")
        elif direction == "sell" and take_profit >= entry_price:
            rejections.append("For SELL: take_profit must be below entry_price")
    elif take_profit is not None and take_profit < 0:
        rejections.append("take_profit cannot be negative")

    vol_parity_cfg = risk_cfg.get("volatility_parity", {}) if isinstance(risk_cfg, dict) else {}
    raw_atr = kwargs.get("avg_atr") if "avg_atr" in kwargs else kwargs.get("atr")
    avg_atr: float | None = None
    if raw_atr is not None:
        try:
            atr_f = float(raw_atr)
        except TypeError, ValueError:
            atr_f = float("nan")
        if not math.isfinite(atr_f) or atr_f <= 0:
            rejections.append(f"Invalid ATR value {raw_atr!r} (must be finite > 0)")
        else:
            avg_atr = atr_f

    d_entry, d_sl = Decimal(str(entry_price)), Decimal(str(stop_loss))
    d_pip_size, d_digits = Decimal(str(spec.pip_size)), Decimal(10) ** -spec.digits
    d_sl_distance_price = abs(d_entry - d_sl).quantize(d_digits, rounding=ROUND_HALF_UP)
    sl_distance_price = float(d_sl_distance_price)
    if sl_distance_price < spec.pip_size:
        rejections.append(f"SL distance ({sl_distance_price}) is smaller than 1 pip ({spec.pip_size})")

    d_sl_distance_pips = d_sl_distance_price / d_pip_size if d_pip_size > 0 else Decimal("0")
    sl_distance_pips = float(d_sl_distance_pips)
    if spec.stops_level_pips > 0 and sl_distance_pips < spec.stops_level_pips:
        rejections.append(
            f"SL distance ({sl_distance_pips} pips) is smaller than broker minimum stops level ({spec.stops_level_pips} pips)"
        )

    d_risk_amount_usd = Decimal(str(account_equity)) * (Decimal(str(risk_pct)) / Decimal("100.0"))
    risk_amount_usd = float(d_risk_amount_usd)

    d_denom = d_sl_distance_pips * Decimal(str(spec.pip_value_per_lot))
    if spec.pip_value_per_lot <= 0 or sl_distance_pips <= 0 or d_denom <= 0:
        rejections.append("Cannot calculate lot size: pip_value or SL distance is zero")
        raw_lots = 0.0
    else:
        raw_lots = float(d_risk_amount_usd / d_denom)

    recommended_lots = sizer._round_lots(raw_lots, spec.lot_step)
    max_risk_cap = sizer._resolve_max_risk_cap(risk_cfg)
    cent_risk_divisor = 100.0 if (is_cent and getattr(spec, "_source", "default") != "mt5_live") else 1.0

    if raw_lots > 0.0 and recommended_lots < spec.min_lot:
        min_lot_risk_usd = (spec.min_lot * sl_distance_pips * spec.pip_value_per_lot) / cent_risk_divisor
        if min_lot_risk_usd <= risk_amount_usd and min_lot_risk_usd <= max_risk_cap:
            recommended_lots = spec.min_lot
            logger.debug(
                f"Lot size bumped from {raw_lots:.4f} to broker minimum {spec.min_lot} "
                f"(risk ${min_lot_risk_usd:.2f} <= budget ${risk_amount_usd:.2f})"
            )
        else:
            rejections.append(
                f"Calculated lot size ({raw_lots:.4f}) is below broker minimum ({spec.min_lot}), "
                f"and broker minimum lot risk (${min_lot_risk_usd:.2f}) exceeds risk budget (${risk_amount_usd:.2f})"
            )
            recommended_lots = 0.0
    elif raw_lots <= 0.0:
        recommended_lots = 0.0
        rejections.append("Calculated lot size is zero or non-positive")

    if streak_applied and raw_lots < spec.min_lot:
        rejections.append(
            f"Loss streak scaling reduced lot size ({raw_lots:.4f}) below broker minimum lot ({spec.min_lot}); "
            "trade rejected to preserve capital"
        )
        recommended_lots = 0.0
    elif len(rejections) == 0 and recommended_lots > 0.0:
        recommended_lots = max(spec.min_lot, recommended_lots)
    else:
        recommended_lots = 0.0

    if (
        not kwargs.get("deterministic_quant", False)
        and isinstance(vol_parity_cfg, dict)
        and vol_parity_cfg.get("enabled", False)
        and entry_price > 0
        and (sl_distance_price > 0 or avg_atr is not None)
    ):
        if spec.pip_size > 0 and spec.pip_value_per_lot > 0:
            value_per_unit = spec.pip_value_per_lot / spec.pip_size
            effective_dist = sl_distance_price if sl_distance_price > 0 else (avg_atr or 0.0)
            if effective_dist > 0:
                desired_lot = float(d_risk_amount_usd) / (effective_dist * value_per_unit)
                if desired_lot < spec.min_lot:
                    rejections.append(
                        f"Volatility-parity lot ({desired_lot:.4f}) < broker min_lot ({spec.min_lot}); skipped to prevent oversizing"
                    )
                    recommended_lots = 0.0
                else:
                    recommended_lots = sizer._round_lots(desired_lot, spec.lot_step)

    max_lot_cfg = risk_cfg.get("max_lot_per_symbol")
    if max_lot_cfg is None:
        max_lot_cfg = risk_cfg.get("max_lot_size")
    if max_lot_cfg is not None:
        recommended_lots = min(float(max_lot_cfg), recommended_lots)
    if spec.max_lot > 0:
        recommended_lots = min(spec.max_lot, recommended_lots)
    recommended_lots = sizer._round_lots(recommended_lots, spec.lot_step)

    if recommended_lots > 0.0 and recommended_lots < spec.min_lot:
        rejections.append(f"Capped lot size ({recommended_lots}) is below broker minimum ({spec.min_lot})")
        recommended_lots = 0.0

    actual_risk_usd = (recommended_lots * sl_distance_pips * spec.pip_value_per_lot) / cent_risk_divisor
    if actual_risk_usd > max_risk_cap:
        rejections.append(f"Actual risk (${actual_risk_usd:.2f}) exceeds configured risk limit of ${max_risk_cap:.2f}")

    if spec.contract_size > 0 and entry_price > 0 and recommended_lots > 0:
        is_eq = is_equity_cfd_symbol(symbol)
        clean_alpha = strip_broker_affixes(symbol)
        is_forex = (not is_eq) and len(clean_alpha) == 6 and clean_alpha.isalpha()
        if is_forex and clean_alpha.startswith("USD"):
            notional_per_lot = spec.contract_size
        elif is_forex and not clean_alpha.endswith("USD"):
            base_curr = clean_alpha[:3]
            base_to_usd = G10_USD_RATES.get(base_curr, 1.0)
            if base_curr in ("CAD", "CHF", "JPY"):
                base_to_usd = 1.0 / base_to_usd if base_to_usd > 0 else 1.0
            notional_per_lot = spec.contract_size * base_to_usd
        else:
            notional_per_lot = spec.contract_size * entry_price
        notional = recommended_lots * notional_per_lot

        max_notional = account_equity * 20
        if notional > max_notional:
            capped_lots = sizer._round_lots(
                max_notional / notional_per_lot if notional_per_lot > 0 else 0.0, spec.lot_step
            )
            if capped_lots < spec.min_lot:
                rejections.append(f"Notional cap reduced lot size below minimum ({spec.min_lot})")
            elif capped_lots < recommended_lots:
                logger.info(
                    f"[{symbol}] Lot size capped from {recommended_lots} to {capped_lots} "
                    f"(notional exposure limit: {max_notional:.0f} USD)"
                )
                recommended_lots = capped_lots
                notional = recommended_lots * notional_per_lot

        min_margin_level_pct = float(risk_cfg.get("min_margin_level_pct", 200.0))
        cur_used_margin = float(live_used_margin or 0.0)
        est_pos_margin = (
            mt5_margin_usd
            if mt5_margin_usd is not None
            else (notional * (0.20 if is_eq else 0.01) if notional > 0 else None)
        )

        if est_pos_margin and est_pos_margin > 0 and min_margin_level_pct > 0:
            max_total_margin = account_equity / (min_margin_level_pct / 100.0)
            remaining_margin_budget = max_total_margin - cur_used_margin
            if est_pos_margin > remaining_margin_budget:
                if remaining_margin_budget <= 0 or recommended_lots <= 0:
                    rejections.append(
                        f"Insufficient free margin headroom to maintain >= {min_margin_level_pct:.0f}% margin level"
                    )
                else:
                    scaled_lots = sizer._round_lots(
                        recommended_lots * (remaining_margin_budget / est_pos_margin), spec.lot_step
                    )
                    if scaled_lots < spec.min_lot:
                        rejections.append(
                            f"Margin buffer guard (>={min_margin_level_pct:.0f}%) reduced lot below min_lot ({spec.min_lot})"
                        )
                    else:
                        logger.info(
                            f"[{symbol}] Margin buffer scaled lots {recommended_lots} -> {scaled_lots} "
                            f"(projected margin={cur_used_margin + est_pos_margin:.2f}, budget={max_total_margin:.2f})"
                        )
                        recommended_lots = scaled_lots

    rr_ratio: float | None = None
    if take_profit is not None:
        rr_ratio = abs(take_profit - entry_price) / sl_distance_price if sl_distance_price > 0 else None
        if rr_ratio is not None and (rr_ratio + 1e-4) < sizer.min_rr:
            rejections.append(f"R:R ratio {rr_ratio:.2f} is below minimum {sizer.min_rr:.1f}. Move TP or tighten SL.")

    is_valid = len(rejections) == 0
    if not is_valid:
        recommended_lots = 0.0

    meta = {"streak_scaled": streak_applied, "streak_scale_mult": streak_scale_mult} if streak_applied else {}
    src_tag = getattr(spec, "_source", "default")
    p1 = (symbol, direction, entry_price, stop_loss, take_profit, account_equity, risk_pct, risk_amount_usd)
    p2 = (sl_distance_price, sl_distance_pips, spec.pip_value_per_lot, raw_lots, recommended_lots, rr_ratio)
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
