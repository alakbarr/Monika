# ==============================================================================
# File: application/analysis/tools/mixins/submission_bracket_validator.py
# ==============================================================================

"""Bracket geometry, ADR/ATR range bounds, staleness, WAIT triggers, and retry classification."""

from __future__ import annotations

import json
import logging
from datetime import timezone
from typing import Any, Callable, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.mixins.base import logger
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort


class SubmissionBracketValidator:
    """Validates bracket geometry, ATR/ADR bounds, staleness, WAIT triggers, and error escalation."""

    def __init__(self, get_store: Callable[[], ToolSubmissionStorePort]) -> None:
        self._get_store = get_store

    @staticmethod
    def preflight_bracket_align(
        symbol: str,
        decision: str,
        entry_price: float,
        sl_price: Optional[float],
        tp_price: Optional[float],
        atr_val: Optional[float],
        adr_ctx: Optional[dict],
        min_rr: float,
        min_sl_multiplier: float,
        inp: dict,
        errors: list[str],
        rationale: str,
    ) -> tuple[Optional[float], Optional[float], float, float, str]:
        sl_dist = abs(entry_price - sl_price) if sl_price else 0.0
        tp_dist = abs((tp_price or 0.0) - entry_price) if tp_price else 0.0
        try:
            from monika.core.risk.quant_scorecard import is_macro_council_source
            from monika.domain.execution.bracket_optimizer import BracketOptimizer

            preserve_exact = is_macro_council_source(inp.get("source_strategy_id"), inp.get("decision_source"))
            bracket_opt = BracketOptimizer(default_min_rr=min_rr)
            opt_res = bracket_opt.optimize(
                symbol=symbol,
                direction=decision,
                entry_price=entry_price,
                stop_loss=float(sl_price or 0.0),
                take_profit=float(tp_price or 0.0),
                atr=atr_val,
                adr_ctx=adr_ctx,
                min_rr=min_rr,
                min_sl_atr_multiplier=min_sl_multiplier,
                preserve_exact_bracket=preserve_exact,
            )
            if not opt_res.valid:
                errors.append(opt_res.rejection_reason or "BracketOptimizer rejected invalid SL/TP geometry.")
            elif opt_res.adjusted:
                sl_dev = abs(opt_res.stop_loss - float(sl_price or 0.0))
                tp_dev = abs(opt_res.take_profit - float(tp_price or 0.0))
                max_sl_dev = (0.25 * atr_val) if (atr_val and atr_val > 0) else 0.0
                is_rr_or_adr_tp = any("meet R:R" in a or "ADR" in a for a in opt_res.adjustments)
                max_tp_dev = (1.0 * atr_val) if (is_rr_or_adr_tp and atr_val and atr_val > 0) else max_sl_dev
                if atr_val and atr_val > 0 and sl_dev <= max_sl_dev and tp_dev <= max_tp_dev:
                    logger.info(
                        f"[{symbol}] BracketOptimizer aligned levels: {opt_res.adjustments} "
                        f"(SL: {sl_price} -> {opt_res.stop_loss}, TP: {tp_price} -> {opt_res.take_profit})"
                    )
                    sl_price = opt_res.stop_loss
                    tp_price = opt_res.take_profit
                    inp["stop_loss"] = sl_price
                    inp["take_profit"] = tp_price
                    sl_dist = abs(entry_price - sl_price)
                    tp_dist = abs(tp_price - entry_price)
                    rationale += (
                        "\n\n[SYSTEM AUTO-ALIGNMENT (BracketOptimizer): "
                        + "; ".join(opt_res.adjustments)
                        + f" (SL={sl_price}, TP={tp_price}, R:R={opt_res.rr_ratio:.2f})]"
                    )
                else:
                    errors.append(
                        f"Broken SL/TP geometry: deviation (SL {sl_dev:.5f} > {max_sl_dev:.5f}, TP {tp_dev:.5f} > {max_tp_dev:.5f}). "
                        f"Model must correct coordinates: {'; '.join(opt_res.adjustments)}"
                    )
        except Exception as opt_err:
            logger.warning(f"[{symbol}] BracketOptimizer preflight fail-closed: {opt_err}")
            errors.append(f"Bracket alignment failed: {opt_err}")
        return sl_price, tp_price, sl_dist, tp_dist, rationale

    @staticmethod
    def attempt3_structural_heal(
        symbol: str,
        decision: str,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        atr_val: float,
        adr_ctx: Optional[dict],
        inp: dict,
        errors: list[str],
        rationale: str,
        attempts: int,
    ) -> tuple[str, Optional[float], float, float, str, list[str]]:
        from monika.domain.execution.bracket_optimizer import BracketOptimizer

        bracket_opt = BracketOptimizer(default_min_rr=1.50)
        opt_res = bracket_opt.optimize(
            symbol=symbol,
            direction=decision,
            entry_price=entry_price,
            stop_loss=sl_price,
            take_profit=tp_price,
            atr=atr_val,
            adr_ctx=adr_ctx,
            min_rr=1.50,
            min_sl_atr_multiplier=1.2,
        )
        if opt_res.valid and atr_val > 0:
            sl_dev = abs(opt_res.stop_loss - sl_price)
            tp_dev = abs(opt_res.take_profit - tp_price)
            max_allowed = 0.25 * atr_val
            if sl_dev <= max_allowed and tp_dev <= max_allowed:
                logger.info(
                    f"[{symbol}] Attempt {attempts}: Deterministic coordinate snap within <=0.25 ATR (SL delta: {sl_dev:.5f}, TP delta: {tp_dev:.5f})."
                )
                new_sl = opt_res.stop_loss
                new_tp = opt_res.take_profit
                inp["stop_loss"] = new_sl
                inp["take_profit"] = new_tp
                rationale += f"\n\n[DETERMINISTIC COORDINATE SNAP (<=0.25 ATR): SL={new_sl}, TP={new_tp}, R:R={opt_res.rr_ratio:.2f}]"
                return decision, None, new_sl, new_tp, rationale, []

        logger.warning(
            f"[{symbol}] Attempt {attempts}: SL/TP geometry deviation exceeds 0.25 ATR tolerance or invalid ({opt_res.rejection_reason}). Fail-closed forcing WAIT."
        )
        rationale = (
            f"[SYSTEM FORCED WAIT AFTER FAILED VALIDATION ({attempts} attempt(s)): {', '.join(errors)}]\n\n" + rationale
        )
        return "wait", 0.0, sl_price, tp_price, rationale, errors

    async def validate_brackets_and_freshness(
        self,
        ctx: Any,
        symbol: str,
        decision: str,
        confidence: float,
        rationale: str,
        reeval_trigger: Any,
        is_preverified_bracket: bool,
        inp: dict,
        errors: list[str],
    ) -> dict[str, Any]:
        """Validate entry/SL/TP coordinates, ATR/ADR bounds, staleness, and WAIT quality."""
        store = self._get_store()
        entry_price: Optional[float] = None
        sl_price: Optional[float] = None
        tp_price: Optional[float] = None
        atr_val: Optional[float] = None
        adr_ctx: Optional[dict] = None
        min_sl_from_atr: float = 0.0

        if decision in ("buy", "sell"):
            from monika.application.analysis.prompt.risk_contract import build_risk_contract

            risk_contract = build_risk_contract(symbol, getattr(ctx, "settings", {}))
            min_rr = float(risk_contract.min_rr_ratio)
            entry_zone, entry_price, sl_price, tp_price = await self._extract_and_check_prices(
                ctx, store, symbol, decision, inp, errors
            )
            atr_val, using_atr_fallback = await self._resolve_atr_h4(ctx, store, symbol, errors)
            adr_ctx = await self._resolve_adr_context(ctx, symbol, atr_val)

            sl_price, tp_price, min_sl_from_atr, adr_ctx, rationale = await self._validate_sl_tp_geometry(
                ctx,
                store,
                symbol,
                decision,
                entry_price,
                sl_price,
                tp_price,
                atr_val,
                using_atr_fallback,
                adr_ctx,
                min_rr,
                inp,
                errors,
                rationale,
            )
            confidence, rationale = await self._validate_adr_bands(
                ctx,
                symbol,
                decision,
                confidence,
                rationale,
                entry_price,
                sl_price,
                tp_price,
                atr_val,
                adr_ctx,
                min_sl_from_atr,
                is_preverified_bracket,
                inp,
                errors,
            )
            await self._check_limit_proximity(ctx, store, symbol, entry_zone, errors)
            await self._check_indicator_staleness(ctx, store, symbol, errors)
        elif decision == "wait":
            reeval_trigger = self._validate_wait_trigger(symbol, inp, reeval_trigger, errors)

        return {
            "confidence": confidence,
            "rationale": rationale,
            "reeval_trigger": reeval_trigger,
            "entry_price": entry_price,
            "sl_price": sl_price,
            "tp_price": tp_price,
            "atr_value": atr_val,
            "adr_ctx": adr_ctx,
        }

    async def _extract_and_check_prices(
        self, ctx: Any, store: ToolSubmissionStorePort, symbol: str, decision: str, inp: dict, errors: list[str]
    ) -> tuple[Any, Optional[float], Optional[float], Optional[float]]:
        if not inp.get("entry_condition"):
            errors.append("entry_condition is required for buy/sell decision")
        if inp.get("stop_loss") is None:
            errors.append("stop_loss is required for buy/sell decision")
        if inp.get("take_profit") is None:
            errors.append("take_profit is required for buy/sell decision")
        if not inp.get("invalidation"):
            errors.append(
                "invalidation rule is required for buy/sell decision. Must specify precise price level and direction."
            )

        entry_zone = inp.get("entry_condition", {})
        sl_price = inp.get("stop_loss")
        tp_price = inp.get("take_profit")
        entry_price: Optional[float] = None

        if isinstance(entry_zone, dict):
            entry_price = (
                entry_zone.get("price")
                or entry_zone.get("entry_price")
                or entry_zone.get("level")
                or entry_zone.get("price_high")
                or entry_zone.get("price_low")
            )
        elif isinstance(entry_zone, (int, float)):
            entry_price = float(entry_zone)

        if not entry_price:
            raw_ep = inp.get("entry_price")
            if raw_ep is not None:
                try:
                    entry_price = float(raw_ep)
                except (ValueError, TypeError) as exc:
                    logger.debug("Ignoring non-numeric bracket entry price %r: %s", raw_ep, exc)

        if sl_price is not None and sl_price <= 0:
            errors.append("stop_loss MUST be greater than 0.")
        if tp_price is not None and tp_price <= 0:
            errors.append("take_profit MUST be greater than 0.")

        if entry_price is None and decision in ("buy", "sell"):
            try:
                last_close = await store.get_latest_price_close(
                    symbol=symbol, timeframe="M15", as_of=clock.now(), tx=ctx.session
                )
                if last_close is not None:
                    entry_price = last_close
            except Exception as price_err:
                logger.exception(f"[{symbol}] Failed to fetch live market price for SL/TP validation: {price_err}")
                errors.append(
                    f"Unable to verify live market price for SL/TP sanity validation (fail-closed): {price_err}"
                )

        if entry_price and sl_price and tp_price:
            sl_dist = abs(entry_price - sl_price)
            tp_dist = abs(entry_price - tp_price)
            if sl_dist == 0:
                errors.append("stop_loss distance cannot be 0")
            if entry_price > 0 and tp_dist / entry_price > 0.20:
                errors.append(
                    f"TP ({tp_price}) is more than 20% from entry ({entry_price}). "
                    f"This appears to be an error. Review TP level."
                )
        return entry_zone, entry_price, sl_price, tp_price

    async def _resolve_atr_h4(
        self, ctx: Any, store: ToolSubmissionStorePort, symbol: str, errors: list[str]
    ) -> tuple[Optional[float], bool]:
        atr_val: Optional[float] = None
        try:
            atr_val_json = await store.get_latest_indicator_value_json(
                symbol=symbol, timeframe="H4", indicator_name="ATR_14", as_of=clock.now(), tx=ctx.session
            )
            if atr_val_json:
                raw_atr = json.loads(atr_val_json)
                if isinstance(raw_atr, dict):
                    atr_val = float(raw_atr.get("atr", raw_atr.get("value", 0)) or 0)
                else:
                    atr_val = float(raw_atr or 0)
        except Exception as atr_err:
            logger.warning(f"ATR fetch failed for {symbol}: {atr_err}")

        using_fallback = False
        if atr_val is None or atr_val <= 0:
            dynamic_fallback = await ctx._get_dynamic_atr_fallback(symbol)
            if dynamic_fallback:
                try:
                    atr_val = float(dynamic_fallback)
                except TypeError, ValueError:
                    atr_val = None
                if atr_val:
                    logger.warning(
                        f"ATR_14 data unavailable for {symbol}/H4. Using 30-day average ATR fallback: {atr_val:.5f}."
                    )
                    using_fallback = True
            else:
                errors.append(
                    f"ATR_14 data unavailable for {symbol}/H4 and 30-day average fallback also failed. Cannot validate stop-loss distance safely. Submit WAIT instead."
                )
        return atr_val, using_fallback

    async def _resolve_adr_context(self, ctx: Any, symbol: str, atr_val: Optional[float]) -> Optional[dict]:
        if not ctx.settings.get("trading", {}).get("risk", {}).get("intraday_range_strategy_enabled", True):
            return None
        try:
            from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context

            try:
                probe = await compute_daily_range_context(ctx.session, symbol, ctx.settings, atr_h4=atr_val)
            except TypeError:
                probe = await compute_daily_range_context(ctx.session, symbol, ctx.settings)
            if "error" in probe:
                logger.debug(f"[{symbol}] ADR context unavailable: {probe['error']}")
                return None
            return probe
        except Exception as adr_probe_err:
            logger.warning(
                f"[{symbol}] ADR context fetch failed (non-fatal, ADR gating skipped this cycle): {adr_probe_err}"
            )
            return None

    async def _validate_sl_tp_geometry(
        self,
        ctx: Any,
        store: ToolSubmissionStorePort,
        symbol: str,
        decision: str,
        entry_price: Optional[float],
        sl_price: Optional[float],
        tp_price: Optional[float],
        atr_val: Optional[float],
        using_atr_fallback: bool,
        adr_ctx: Optional[dict],
        min_rr: float,
        inp: dict,
        errors: list[str],
        rationale: str,
    ) -> tuple[Optional[float], Optional[float], float, Optional[dict], str]:
        min_sl_from_atr = 0.0
        if atr_val and atr_val > 0 and entry_price and sl_price:
            try:
                cfg_val = await store.get_system_config_value("min_sl_atr_multiplier", tx=ctx.session)
                if cfg_val:
                    multipliers = json.loads(cfg_val)
                else:
                    multipliers = (
                        getattr(ctx, "settings", {})
                        .get("trading", {})
                        .get("risk", {})
                        .get("min_sl_atr_multiplier_by_symbol", {})
                    )
                base_multiplier = multipliers.get(symbol, multipliers.get("default", 1.0))
            except Exception:
                base_multiplier = 1.0
            min_sl_multiplier = base_multiplier + 0.3 if using_atr_fallback else base_multiplier
            min_sl_from_atr = atr_val * min_sl_multiplier
            raw_min_sl = min_sl_from_atr

            if adr_ctx is not None and "target_sl_max_distance" in adr_ctx:
                adr_sl_ceiling = float(adr_ctx["target_sl_max_distance"])
                effective_sl_ceiling = max(adr_sl_ceiling, raw_min_sl * 1.25)
                adr_ctx = dict(adr_ctx)
                if raw_min_sl > adr_sl_ceiling:
                    logger.info(
                        f"[{symbol}] ATR noise-floor ({raw_min_sl:.5f}) exceeds ADR-based SL "
                        f"ceiling ({adr_sl_ceiling:.5f}) — harmonizing ceiling to {effective_sl_ceiling:.5f} to accommodate volatility."
                    )
                    adr_ctx["target_sl_max_distance"] = effective_sl_ceiling
                adr_ctx["target_tp_max_distance"] = max(
                    float(adr_ctx.get("target_tp_max_distance") or 0.0),
                    effective_sl_ceiling * 1.85,
                )
                min_sl_from_atr = min(raw_min_sl, effective_sl_ceiling * 0.85)

            sl_price, tp_price, sl_dist, _, rationale = ctx._preflight_bracket_align(
                symbol,
                decision,
                entry_price,
                sl_price,
                tp_price,
                atr_val,
                adr_ctx,
                min_rr,
                min_sl_multiplier,
                inp,
                errors,
                rationale,
            )
            if sl_dist < (min_sl_from_atr - 1e-4):
                errors.append(
                    f"SL distance ({sl_dist:.5f}) is less than required minimum ({min_sl_multiplier}x ATR_14 or ADR-adjusted floor). {('[FALLBACK ATR USED]' if using_atr_fallback else '')} Minimum required SL distance: {min_sl_from_atr:.5f}."
                )

        if entry_price and sl_price and tp_price:
            sl_dist = abs(entry_price - sl_price)
            tp_dist = abs(entry_price - tp_price)
            if sl_dist > 0 and tp_dist > 0:
                rr = tp_dist / sl_dist
                if rr < (min_rr - 1e-4):
                    breakeven_wr = 100.0 / (1.0 + min_rr)
                    req_tp_dist = sl_dist * min_rr
                    errors.append(
                        f"R:R ratio {rr:.2f} is below minimum {min_rr:.1f} required for positive expected value. "
                        f"For your SL distance of {sl_dist:.5f}, minimum required TP distance is {req_tp_dist:.5f}. "
                        f"Adjust TP further (within ADR band) or tighten SL to satisfy R:R >= {min_rr:.1f} "
                        f"(requires ~{breakeven_wr:.0f}% win rate for breakeven), or submit WAIT."
                    )
        return sl_price, tp_price, min_sl_from_atr, adr_ctx, rationale

    async def _validate_adr_bands(
        self,
        ctx: Any,
        symbol: str,
        decision: str,
        confidence: float,
        rationale: str,
        entry_price: Optional[float],
        sl_price: Optional[float],
        tp_price: Optional[float],
        atr_val: Optional[float],
        adr_ctx: Optional[dict],
        min_sl_from_atr: float,
        is_preverified_bracket: bool,
        inp: dict,
        errors: list[str],
    ) -> tuple[float, str]:
        if adr_ctx is None or not entry_price or not sl_price or not tp_price:
            return confidence, rationale

        tol = adr_ctx.get("band_tolerance_pct", 0.10)
        tp_dist_check = abs(tp_price - entry_price)
        sl_dist_check = abs(entry_price - sl_price)
        tp_min = adr_ctx["target_tp_min_distance"] * (1 - tol)
        tp_max = adr_ctx["target_tp_max_distance"] * (1 + tol)
        adr_sl_dist = float(adr_ctx.get("target_sl_max_distance", min_sl_from_atr * 1.5))
        effective_sl_ceiling = max(adr_sl_dist, min_sl_from_atr * 1.25) if min_sl_from_atr > 0 else adr_sl_dist
        sl_max = effective_sl_ceiling * (1 + tol)

        if not is_preverified_bracket:
            if tp_dist_check < tp_min:
                errors.append(
                    f"TP too close for intraday-range strategy: distance={tp_dist_check:.5f} < minimum "
                    f"band {tp_min:.5f} (50% of {adr_ctx['lookback_days']}-day "
                    f"ADR={adr_ctx['adr']:.5f}, tolerance {tol:.0%}). Target band: "
                    f"[{adr_ctx['target_tp_min_distance']:.5f}, "
                    f"{adr_ctx['target_tp_max_distance']:.5f}]. Find a structural level "
                    f"further out within this band, or submit WAIT if none exists."
                )
            elif tp_dist_check > tp_max:
                errors.append(
                    f"TP too far for intraday-range strategy: distance={tp_dist_check:.5f} > maximum "
                    f"band {tp_max:.5f} (80% of ADR={adr_ctx['adr']:.5f}, tolerance "
                    f"{tol:.0%}). Unlikely to resolve within one trading day. Target band: "
                    f"[{adr_ctx['target_tp_min_distance']:.5f}, "
                    f"{adr_ctx['target_tp_max_distance']:.5f}]. Move TP closer, or submit WAIT."
                )
            if sl_dist_check > sl_max:
                errors.append(
                    f"SL too wide for intraday-range strategy: distance={sl_dist_check:.5f} > maximum allowed {sl_max:.5f} (35% of ADR={adr_ctx['adr']:.5f}). Find a tighter structural level, or submit WAIT if no valid tight stop exists."
                )
            if ctx.settings.get("trading", {}).get("risk", {}).get("strict_structural_mapping", True):
                errors.extend(
                    await ctx._validate_tp_structural_target(
                        symbol=symbol,
                        direction=decision,
                        tp_price=tp_price,
                        atr=atr_val,
                        adr_ctx=adr_ctx,
                    )
                )

        if adr_ctx.get("entry_allowed") is False:
            room_pct = adr_ctx.get("room_remaining_pct", 0) * 100
            errors.append(
                f"ENTRY BLOCKED: only {room_pct:.0f}% of today's typical ADR range remains "
                f"(today_range_so_far={adr_ctx['today_range_so_far']:.5f} of "
                f"ADR={adr_ctx['adr']:.5f}). Insufficient room for a fresh "
                f"intraday target — submit WAIT and reassess next cycle."
            )
        elif adr_ctx.get("session_recommendation") == "reduced_target":
            room_pct = adr_ctx.get("room_remaining_pct", 0) * 100
            rationale = rationale + (
                f"\n\n[SYSTEM: Only {room_pct:.0f}% of today's typical ADR range "
                f"remains. Confidence discounted for reduced room.]"
            )
            inp["rationale"] = rationale
            confidence = round(min(confidence, 0.5), 3) if confidence else confidence
        return confidence, rationale

    async def _check_limit_proximity(
        self, ctx: Any, store: ToolSubmissionStorePort, symbol: str, entry_zone: Any, errors: list[str]
    ) -> None:
        if not entry_zone:
            return
        entry_type = entry_zone.get("type", "market") if isinstance(entry_zone, dict) else "market"
        specified_price = (
            entry_zone.get("price")
            if isinstance(entry_zone, dict)
            else (float(entry_zone) if isinstance(entry_zone, (int, float)) else None)
        )
        if entry_type != "limit" or specified_price is None:
            return
        try:
            last_close = await store.get_latest_price_close(
                symbol=symbol, timeframe="M15", as_of=clock.now(), tx=ctx.session
            )
            if last_close and last_close > 0:
                price_diff_pct = abs(specified_price - last_close) / last_close * 100
                if price_diff_pct > 3.0:
                    errors.append(
                        f"Limit entry price ({specified_price}) is {price_diff_pct:.1f}% from "
                        f"current price ({last_close}). Maximum allowed deviation is 3%. "
                        f"Either use market order or specify a realistic limit price. "
                        f"Note: Current D1/H4 S/R zones must have a price within 3% of current market."
                    )
        except Exception as exc:
            logger.debug("Technical zone guard precheck skipped: %s", exc)

    async def _check_indicator_staleness(
        self, ctx: Any, store: ToolSubmissionStorePort, symbol: str, errors: list[str]
    ) -> None:
        try:
            latest_indicator_ts = await store.get_latest_indicator_timestamp(
                symbol=symbol, timeframes=("H4", "H1"), as_of=clock.now(), tx=ctx.session
            )
            dq_ind = ctx.settings.get("data_quality", {}).get("max_indicator_age_hours")
            if isinstance(dq_ind, dict):
                raw_ind_age = max(float(dq_ind.get("H4", 14.0)), float(dq_ind.get("H1", 14.0)))
            elif dq_ind is not None:
                raw_ind_age = float(dq_ind)
            else:
                raw_ind_age = float(ctx.settings.get("analysis", {}).get("max_indicator_age_hours", 14.0))
            max_indicator_age = max(raw_ind_age, 12.0)
            now_utc = clock.now()
            ind_fresh = False
            indicator_age_hours = 0.0
            if latest_indicator_ts is not None:
                ind_ts = (
                    latest_indicator_ts.replace(tzinfo=timezone.utc)
                    if latest_indicator_ts.tzinfo is None
                    else latest_indicator_ts
                )
                indicator_age_hours = (now_utc - ind_ts).total_seconds() / 3600
                ind_fresh = indicator_age_hours <= max_indicator_age
            if not ind_fresh:
                ohlcv_stats = await store.get_ohlcv_count_and_latest_timestamp(
                    symbol=symbol, timeframes=("H4", "H1"), as_of=now_utc, tx=ctx.session
                )
                ohlcv_fresh = False
                if ohlcv_stats.bar_count >= 20 and ohlcv_stats.latest_timestamp is not None:
                    bar_ts = (
                        ohlcv_stats.latest_timestamp.replace(tzinfo=timezone.utc)
                        if ohlcv_stats.latest_timestamp.tzinfo is None
                        else ohlcv_stats.latest_timestamp
                    )
                    ohlcv_fresh = ((now_utc - bar_ts).total_seconds() / 3600) <= max_indicator_age
                if not ohlcv_fresh:
                    if latest_indicator_ts is None:
                        errors.append(
                            f"No technical indicators found for {symbol}. "
                            f"Cannot assess RSI/MACD/ATR without data. Submit WAIT instead."
                        )
                    else:
                        errors.append(
                            f"Technical indicators for {symbol} are {indicator_age_hours:.1f}h old "
                            f"(limit: {max_indicator_age:.1f}h). RSI/MACD/ATR values are stale — MT5 may be disconnected. "
                            f"Submit WAIT until fresh data is available."
                        )
        except Exception as e:
            logger.warning(
                f"[{symbol}] Could not verify indicator freshness: {e}. Proceeding with analysis as a fallback."
            )

    def _validate_wait_trigger(self, symbol: str, inp: dict, reeval_trigger: Any, errors: list[str]) -> Any:
        if not inp.get("reevaluation_trigger"):
            inp["reevaluation_trigger"] = {
                "type": "time",
                "symbol": symbol,
                "hours": 4,
                "detail": "Standard wait: re-evaluate on next 4-hour cycle",
            }
            reeval_trigger = inp["reevaluation_trigger"]

        trigger = inp.get("reevaluation_trigger", {})
        trigger_detail = trigger.get("detail", "")
        trigger_type = trigger.get("type", "")
        vague_phrases = (
            "in 6 hours",
            "next cycle",
            "tomorrow",
            "later",
            "re-evaluate in",
            "check later",
            "wait for update",
        )
        has_price = trigger.get("price") is not None
        has_digits = any(ch.isdigit() for ch in trigger_detail)
        is_vague = (
            trigger_type != "time"
            and not has_price
            and (
                len(trigger_detail) < 15 or (any(p in trigger_detail.lower() for p in vague_phrases) and not has_digits)
            )
        )
        if is_vague:
            logger.warning(
                f'[{symbol}] Vague WAIT trigger rejected: "{trigger_detail[:80]}". '
                f"AI must specify exact price level or concrete event for re-evaluation."
            )
            errors.append(
                f"VAGUE_WAIT_TRIGGER: Reevaluation trigger for WAIT is non-specific ('{trigger_detail[:60]}'). "
                f"For non-time triggers, you MUST include a numeric 'price' field or concrete 'detail' (>=15 characters with measurable price level or catalyst event)."
            )
        return reeval_trigger

    async def resolve_validation_errors(
        self,
        ctx: Any,
        symbol: str,
        decision: str,
        confidence: float,
        rationale: str,
        reeval_trigger: Any,
        entry_price: Optional[float],
        sl_price: Optional[float],
        tp_price: Optional[float],
        atr_val: Optional[float],
        adr_ctx: Optional[dict],
        inp: dict,
        errors: list[str],
    ) -> dict[str, Any]:
        """Classify accumulated errors and return early rejection or coerced WAIT state."""
        store = self._get_store()
        attempts = ctx.submit_attempts + 1
        try:
            cycle_id = (
                getattr(ctx, "cycle_id", None)
                or ctx.settings.get("current_cycle_id")
                or clock.now().strftime("%Y%m%d_%H")
            )
            attempts = await store.increment_system_config_counter(
                f"submit_attempt_{cycle_id}_{symbol}", tx=ctx.session
            )
        except Exception as e:
            logger.error(f"Failed to track submit attempts: {e}")
            ctx.submit_attempts += 1
            attempts = ctx.submit_attempts

        error_class = ctx._classify_validation_errors(errors)
        if error_class in ("GATE", "GATE_FATAL"):
            logger.info(f"[{symbol}] Mechanical risk gate blocked entry. Gracefully forcing WAIT. Errors: {errors}")
            first_err = errors[0] if errors else "rule-based filter"
            rationale = "Mechanical Risk Gate: Entry blocked by rule-based filter.\n" + "\n".join(errors)
            if not reeval_trigger and entry_price:
                direction_str = "above" if inp.get("decision") == "buy" else "below"
                reeval_trigger = {
                    "type": "price_level",
                    "symbol": symbol,
                    "price": float(entry_price),
                    "direction": direction_str,
                    "detail": f"Mechanical gate ({first_err[:40]}...) re-evaluation upon price reaching {entry_price}",
                }
            elif not reeval_trigger:
                reeval_trigger = {
                    "type": "time",
                    "symbol": symbol,
                    "hours": 2,
                    "detail": "Mechanical gate auto-reevaluate after 2 hours",
                }
            return {
                "early_return": None,
                "decision": "wait",
                "confidence": 0.0,
                "rationale": rationale,
                "reeval_trigger": reeval_trigger,
            }

        if (
            attempts >= 3
            and error_class == "STRUCTURAL"
            and decision in ("buy", "sell")
            and entry_price
            and sl_price
            and sl_price > 0
            and tp_price
            and tp_price > 0
            and atr_val
        ):
            decision, conf_override, _, _, rationale, _ = ctx._attempt3_structural_heal(
                symbol, decision, entry_price, sl_price, tp_price, atr_val, adr_ctx, inp, errors, rationale, attempts
            )
            if conf_override is not None:
                confidence = conf_override
            return {
                "early_return": None,
                "decision": decision,
                "confidence": confidence,
                "rationale": rationale,
                "reeval_trigger": reeval_trigger,
            }

        if (
            error_class == "FATAL"
            or attempts >= 3
            or (attempts >= 2 and any("volatility regime gate" in e.lower() for e in errors))
            or (attempts >= 2 and error_class == "THRESHOLD" and any("uplift extreme" in e.lower() for e in errors))
        ):
            if error_class == "FATAL":
                logger.error(f"[{symbol}] submit_asset_analysis failed validation (FATAL: {errors}). Forcing WAIT.")
            else:
                logger.warning(
                    f"[{symbol}] submit_asset_analysis failed validation after max attempts ({attempts}): {errors}. Forcing WAIT."
                )
            rationale = (
                f"System override: Forced WAIT due to {error_class} error or max attempts reached.\n"
                + "\n".join(errors)
            )
            if not reeval_trigger:
                reeval_trigger = {
                    "type": "time",
                    "symbol": symbol,
                    "hours": 2,
                    "detail": "Forced WAIT auto-reevaluate after 2 hours",
                }
            return {
                "early_return": None,
                "decision": "wait",
                "confidence": 0.0,
                "rationale": rationale,
                "reeval_trigger": reeval_trigger,
            }

        logger.warning(f"submit_asset_analysis validation failed for {symbol} (Attempt {attempts}): {errors}")
        return {
            "early_return": {
                "status": "validation_failed",
                "errors": errors,
                "error_classification": error_class,
                "guidance": _build_validation_guidance(errors, error_class),
                "attempt": attempts,
            }
        }


def _build_validation_guidance(errors: list[str], error_class: str) -> str:
    if any("adjudication" in e.lower() or "specialist disagreement" in e.lower() for e in errors):
        return 'Specialist conflict or SSVP discrepancy active: explicitly adjudicate in specialist_adjudication or rationale (e.g. "I trust price action because..."), or adjust entry/SL/TP, or submit WAIT.'
    if any("volatility regime gate" in e.lower() for e in errors):
        return "VOLATILITY SQUEEZE: Market orders in squeeze are blocked. Either change entry_condition to type='limit' at an exact structural level with confluence >= 5, or submit decision='wait'."
    if any("score uplift" in e.lower() for e in errors):
        return (
            "SCORE UPLIFT EXTREME: Deterministic re-check at submission cannot verify your high score. "
            "You MUST call submit_asset_analysis again now with confluence_score <= verified_base + 3, "
            "or change decision to 'wait'. Do NOT reply with plain text."
        )
    return {
        "STRUCTURAL": "Recalculate entry/SL/TP. Try different structural level.",
        "GATE_FIXABLE": "Gate condition fixable: adjust entry type/zone (limit order at POC/VAH/VAL) or provide required override justification.",
        "THRESHOLD": "Score insufficient. Submit WAIT with specific trigger. Do NOT reply with plain text; invoke submit_asset_analysis now.",
        "GATE_FATAL": "Mechanical gate active. Submit WAIT.",
        "GATE": "Mechanical gate active. Submit WAIT.",
        "FATAL": "Submit WAIT immediately. Do not retry.",
    }.get(error_class, "")
