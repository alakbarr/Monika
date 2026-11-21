import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context
from monika.infrastructure.database.models import (
    FVGZone,
    LiquidityZone,
    OrderBlock,
    SRZone,
    SwingPoint,
    TechnicalIndicator,
)

logger = logging.getLogger("TradingAgent.IntradayLevelOptimizer")

ZONE_WEIGHTS = {"order_block": 3.0, "fvg": 2.5, "sr_zone": 2.0, "liquidity": 1.5, "swing": 1.0}


from monika.core.validation.indicator_sanitizer import safe_float


async def _get_atr(session: AsyncSession, symbol: str, as_of: Optional[datetime] = None) -> float:
    effective_as_of = as_of or clock.get_simulated_now()
    stmt = (
        select(TechnicalIndicator)
        .where(TechnicalIndicator.symbol == symbol)
        .where(TechnicalIndicator.timeframe == "H4")
        .where(TechnicalIndicator.indicator_name == "ATR_14")
    )
    if effective_as_of is not None:
        stmt = stmt.where(TechnicalIndicator.timestamp <= effective_as_of)
    row = (await session.execute(stmt.order_by(TechnicalIndicator.timestamp.desc()).limit(1))).scalar_one_or_none()
    if not row:
        return 0.0
    try:
        raw = json.loads(row.value_json)
        val = raw.get("atr", raw.get("value", 0)) if isinstance(raw, dict) else raw
        res = safe_float(val, 0.0)
        return float(res) if res is not None else 0.0
    except Exception:
        return 0.0


async def _collect_zones(session: AsyncSession, symbol: str, as_of: Optional[datetime] = None) -> list[dict]:
    effective_as_of = as_of or clock.get_simulated_now()
    zones = []
    ob_stmt = select(OrderBlock).where(OrderBlock.symbol == symbol, OrderBlock.timeframe.in_(["H4", "H1", "M15"]))
    if effective_as_of is not None:
        ob_stmt = ob_stmt.where(
            OrderBlock.formed_at <= effective_as_of,
            or_(OrderBlock.mitigated_at.is_(None), OrderBlock.mitigated_at > effective_as_of),
        )
    else:
        ob_stmt = ob_stmt.where(OrderBlock.mitigated_at.is_(None))
    obs = (await session.execute(ob_stmt)).scalars().all()
    for ob in obs:
        zones.append(
            {
                "type": "order_block",
                "direction": ob.direction,
                "low": ob.price_low,
                "high": ob.price_high,
                "weight": ZONE_WEIGHTS["order_block"],
            }
        )

    fvg_stmt = select(FVGZone).where(FVGZone.symbol == symbol, FVGZone.timeframe.in_(["H4", "H1", "M15"]))
    if effective_as_of is not None:
        fvg_stmt = fvg_stmt.where(
            FVGZone.formed_at <= effective_as_of,
            or_(FVGZone.filled_at.is_(None), FVGZone.filled_at > effective_as_of),
        )
    else:
        fvg_stmt = fvg_stmt.where(FVGZone.filled_at.is_(None))
    fvgs = (await session.execute(fvg_stmt)).scalars().all()
    for fvg in fvgs:
        zones.append(
            {
                "type": "fvg",
                "direction": fvg.direction,
                "low": fvg.gap_low,
                "high": fvg.gap_high,
                "weight": ZONE_WEIGHTS["fvg"],
            }
        )

    sr_stmt = select(SRZone).where(SRZone.symbol == symbol, SRZone.timeframe.in_(["D1", "H4", "H1", "M15"]))
    if effective_as_of is not None:
        sr_stmt = sr_stmt.where(or_(SRZone.last_touched.is_(None), SRZone.last_touched <= effective_as_of))
    srs = (await session.execute(sr_stmt)).scalars().all()
    for sr in srs:
        w = ZONE_WEIGHTS["sr_zone"] * min(1.5, sr.strength / 2.0)
        zones.append({"type": "sr_zone", "direction": None, "low": sr.price_low, "high": sr.price_high, "weight": w})

    liq_stmt = select(LiquidityZone).where(
        LiquidityZone.symbol == symbol, LiquidityZone.timeframe.in_(["H4", "H1", "M15"])
    )
    if effective_as_of is not None:
        liq_stmt = liq_stmt.where(LiquidityZone.identified_at <= effective_as_of)
    liqs = (await session.execute(liq_stmt)).scalars().all()
    for lz in liqs:
        zones.append(
            {
                "type": "liquidity",
                "direction": lz.type,
                "low": lz.zone_low,
                "high": lz.zone_high,
                "weight": ZONE_WEIGHTS["liquidity"],
            }
        )

    sw_stmt = select(SwingPoint).where(SwingPoint.symbol == symbol, SwingPoint.timeframe.in_(["H4", "H1", "M15"]))
    if effective_as_of is not None:
        sw_stmt = sw_stmt.where(SwingPoint.timestamp <= effective_as_of)
    swings = (await session.execute(sw_stmt.order_by(SwingPoint.timestamp.desc()).limit(24))).scalars().all()
    for sw in swings:
        zones.append(
            {"type": "swing", "direction": sw.type, "low": sw.price, "high": sw.price, "weight": ZONE_WEIGHTS["swing"]}
        )

    try:
        from monika.infrastructure.database.models import PriceOHLCV

        ohlcv_stmt = select(PriceOHLCV).where(
            PriceOHLCV.symbol == symbol,
            PriceOHLCV.timeframe.in_(["H1", "H4"]),
        )
        if effective_as_of is not None:
            ohlcv_stmt = ohlcv_stmt.where(PriceOHLCV.timestamp <= effective_as_of)
        ohlcv_stmt = ohlcv_stmt.order_by(PriceOHLCV.timestamp.desc()).limit(36)
        recent_bars = (await session.execute(ohlcv_stmt)).scalars().all()
        for b in recent_bars:
            if b.high and b.low:
                zones.append(
                    {
                        "type": "swing_high",
                        "direction": "high",
                        "low": float(b.high),
                        "high": float(b.high),
                        "weight": ZONE_WEIGHTS["swing"],
                    }
                )
                zones.append(
                    {
                        "type": "swing_low",
                        "direction": "low",
                        "low": float(b.low),
                        "high": float(b.low),
                        "weight": ZONE_WEIGHTS["swing"],
                    }
                )
    except Exception as bar_err:
        logger.debug(f"[{symbol}] Failed collecting recent bar swings: {bar_err}")

    return zones


def _score_candidate(distance: float, mid_band: float, band_width: float, weight: float) -> float:
    if band_width <= 0:
        proximity_score = 0.0
    else:
        proximity_score = max(0.0, 1.0 - abs(distance - mid_band) / band_width)
    return round(weight * (0.5 + 0.5 * proximity_score), 3)


async def compute_optimal_levels(
    session: AsyncSession,
    symbol: str,
    direction: str,
    entry_price: float,
    settings: dict,
    existing_sl: Optional[float] = None,
    existing_tp: Optional[float] = None,
    trade_style: str = "intraday",
    min_rr: float = 1.8,
    as_of: Optional[datetime] = None,
) -> dict:
    import monika.core.primitives.clock as clock

    eff_as_of = as_of or clock.now()
    direction = str(direction or "").strip().lower()
    atr = await _get_atr(session, symbol)
    if not atr or atr <= 0:
        atr = 0.005 * entry_price
    try:
        adr_ctx = await compute_daily_range_context(session, symbol, settings, atr_h4=atr, as_of=eff_as_of)
    except TypeError:
        adr_ctx = await compute_daily_range_context(session, symbol, settings)
    if "error" in adr_ctx:
        return {"error": adr_ctx["error"]}
    adr_ctx = dict(adr_ctx)
    zones = await _collect_zones(session, symbol)
    try:
        from monika.application.analysis.calculators.liquidity_sweep_detector import detect_liquidity_sweep

        sweep = await detect_liquidity_sweep(session, symbol, settings, as_of=eff_as_of)
        if sweep.get("sweep_detected") and sweep.get("sweep_price"):
            pad = (atr * 0.15) if atr else abs(sweep["sweep_price"]) * 0.0005
            zones.append(
                {
                    "type": "liquidity_sweep",
                    "direction": sweep.get("valid_for_direction"),
                    "low": sweep["sweep_price"] - pad,
                    "high": sweep["sweep_price"] + pad,
                    "weight": ZONE_WEIGHTS.get("liquidity", 1.5) * 1.3,
                }
            )
    except Exception:
        pass
    risk_cfg = (settings or {}).get("trading", {}).get("risk") or (settings or {}).get("risk") or {}
    min_rr = float(risk_cfg.get("min_rr_ratio", min_rr))
    mult_map = risk_cfg.get("min_sl_atr_multiplier_by_symbol", {})
    min_sl_mult = float(mult_map.get(symbol, mult_map.get("default", 1.0)))
    sl_buffer_mult = float(risk_cfg.get("sl_zone_buffer_atr", 0.15))

    from monika.core.config.risk_defaults import (
        DEFAULT_INTRADAY_MAX_SL_ADR_PCT,
        DEFAULT_INTRADAY_TP_MAX_ADR_PCT,
        DEFAULT_INTRADAY_TP_MIN_ADR_PCT,
    )

    is_swing = trade_style.lower() == "swing"
    adr_val = float(adr_ctx.get("adr", atr * 3.0))
    tp_min = float(adr_ctx.get("target_tp_min_distance", adr_val * DEFAULT_INTRADAY_TP_MIN_ADR_PCT))
    tp_max = float(adr_ctx.get("target_tp_max_distance", adr_val * DEFAULT_INTRADAY_TP_MAX_ADR_PCT)) * (
        3.0 if is_swing else 1.0
    )
    sl_max = float(adr_ctx.get("target_sl_max_distance", adr_val * DEFAULT_INTRADAY_MAX_SL_ADR_PCT)) * (
        2.0 if is_swing else 1.0
    )

    # Defensive harmonization: if ATR noise floor exceeds the ADR-based SL ceiling
    # (e.g. pre-event range squeeze or volatility expansion), dynamically harmonize the ceiling
    # so floor and ceiling never form an empty set.
    raw_min_sl = atr * min_sl_mult
    sl_ceiling_harmonized = False
    if sl_max < raw_min_sl * 1.15:
        effective_sl_ceiling = max(sl_max, raw_min_sl * 1.35)
        logger.debug(
            f"[{symbol}] Harmonizing SL ceiling from {sl_max:.5f} to {effective_sl_ceiling:.5f} "
            f"to accommodate ATR noise floor ({raw_min_sl:.5f})"
        )
        sl_max = effective_sl_ceiling
        sl_ceiling_harmonized = True
    tp_max = max(tp_max, sl_max * max(min_rr, 1.65))
    adr_ctx["target_sl_max_distance"] = max(float(adr_ctx.get("target_sl_max_distance", 0) or 0), sl_max)
    adr_ctx["target_tp_max_distance"] = max(float(adr_ctx.get("target_tp_max_distance", 0) or 0), tp_max)

    tp_mid, tp_width = (tp_min + tp_max) / 2.0, max(tp_max - tp_min, 1e-9)

    # TimesFM 3.0 Reachability Integration
    tfm_forecast = None
    try:
        from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

        tfm_engine = TimesFMEngine(settings)
        tfm_forecast = await tfm_engine.get_latest_forecast(
            session, symbol, timeframe="H1", max_age_hours=8.0, as_of=eff_as_of
        )
    except Exception as tfm_err:
        logger.debug(f"[{symbol}] TimesFM lookup in level optimizer failed (non-fatal): {tfm_err}")

    q10_target = None
    q90_target = None
    if tfm_forecast and not tfm_forecast.get("is_fallback", False) and "quantiles" in tfm_forecast:
        q_dict = tfm_forecast["quantiles"]
        if "q10" in q_dict and q_dict["q10"]:
            q10_target = float(q_dict["q10"][-1])
        if "q90" in q_dict and q_dict["q90"]:
            q90_target = float(q_dict["q90"][-1])

    scoring_tp_max = tp_max
    if direction == "buy" and q90_target is not None and q90_target > entry_price:
        scoring_tp_max = max(tp_min * 1.05, min(tp_max, q90_target - entry_price))
    elif direction == "sell" and q10_target is not None and q10_target < entry_price:
        scoring_tp_max = max(tp_min * 1.05, min(tp_max, entry_price - q10_target))
    scoring_tp_mid = (tp_min + scoring_tp_max) / 2.0
    scoring_tp_width = max(scoring_tp_max - tp_min, 1e-9)

    tp_candidates, sl_candidates = [], []

    # Priority candidate if caller provides prescribed SL
    if existing_sl is not None:
        try:
            ex_sl = float(existing_sl)
            dist_sl = (entry_price - ex_sl) if direction == "buy" else (ex_sl - entry_price)
            if dist_sl > 0:
                sl_candidates.append(
                    {
                        "price": round(ex_sl, 5),
                        "distance": round(dist_sl, 5),
                        "basis": "signal_prescribed_sl",
                        "score": 10.0,
                    }
                )
        except ValueError, TypeError:
            pass

    # Priority candidate if caller provides prescribed TP
    if existing_tp is not None:
        try:
            ex_tp = float(existing_tp)
            dist_tp = (ex_tp - entry_price) if direction == "buy" else (entry_price - ex_tp)
            if dist_tp > 0:
                tp_candidates.append(
                    {
                        "price": round(ex_tp, 5),
                        "distance": round(dist_tp, 5),
                        "basis": "signal_prescribed_tp",
                        "score": 10.0,
                    }
                )
        except ValueError, TypeError:
            pass

    for z in zones:
        # Conservative SMC target: take profit at zone boundary facing entry
        # For BUY: zone is above entry, first touch is z['low']
        # For SELL: zone is below entry, first touch is z['high']
        z_target_edge = z["low"] if direction == "buy" else z["high"]

        dist_to_target = (z_target_edge - entry_price) if direction == "buy" else (entry_price - z_target_edge)
        if tp_min * 0.85 <= dist_to_target <= tp_max * 1.05 and dist_to_target > 0:
            score = _score_candidate(dist_to_target, scoring_tp_mid, scoring_tp_width, z["weight"])
            # TimesFM Reachability multiplier: boost if within Q10-Q90 cone, penalize if beyond
            if direction == "buy" and q90_target:
                if z_target_edge <= q90_target:
                    score = round(score * 1.25, 3)
                else:
                    score = round(score * 0.25, 3)  # Overextended target penalty
            elif direction == "sell" and q10_target:
                if z_target_edge >= q10_target:
                    score = round(score * 1.25, 3)
                else:
                    score = round(score * 0.25, 3)  # Overextended target penalty

            tp_candidates.append(
                {
                    "price": round(z_target_edge, 5),
                    "distance": round(dist_to_target, 5),
                    "basis": f"{z['type']}({z.get('direction') or 'n/a'})",
                    "score": score,
                }
            )

        # For BUY: SL should be placed BELOW the protective support zone (below z['low'])
        # For SELL: SL should be placed ABOVE the protective resistance zone (above z['high'])
        sl_buffer = max(sl_buffer_mult * atr, 0.0005 * entry_price) if atr > 0 else 0.0
        z_sl_price = (z["low"] - sl_buffer) if direction == "buy" else (z["high"] + sl_buffer)
        dist_to_sl = (entry_price - z_sl_price) if direction == "buy" else (z_sl_price - entry_price)
        if atr > 0 and atr * min_sl_mult <= dist_to_sl <= sl_max * 1.05 and dist_to_sl > 0:
            score = _score_candidate(dist_to_sl, sl_max * 0.5, sl_max, z["weight"])
            sl_candidates.append(
                {
                    "price": round(z_sl_price, 5),
                    "distance": round(dist_to_sl, 5),
                    "basis": f"{z['type']}_beyond({z.get('direction') or 'n/a'})",
                    "score": score,
                }
            )

    tp_candidates.sort(key=lambda x: x["score"], reverse=True)
    sl_candidates.sort(key=lambda x: x["score"], reverse=True)

    fallback_tp = entry_price + tp_mid if direction == "buy" else entry_price - tp_mid
    fallback_sl_dist = min(sl_max, atr * min_sl_mult) if atr > 0 else sl_max * 0.5
    fallback_sl = entry_price - fallback_sl_dist if direction == "buy" else entry_price + fallback_sl_dist

    if not tp_candidates:
        tp_candidates.append(
            {
                "price": round(fallback_tp, 5),
                "distance": round(tp_mid, 5),
                "basis": "adr_band_midpoint_structural_fallback",
                "score": 1.5,
            }
        )
    if not sl_candidates:
        sl_candidates.append(
            {
                "price": round(fallback_sl, 5),
                "distance": round(fallback_sl_dist, 5),
                "basis": "atr_structural_swing_protection",
                "score": 1.5,
            }
        )

    # R:R Pairing: Find pairs that satisfy tp_dist / sl_dist >= min_rr, respecting TimesFM Q10-Q90 cone
    valid_pairs = []
    for tp in tp_candidates:
        in_reach = True
        if direction == "buy" and q90_target is not None and tp["price"] > q90_target:
            in_reach = False
        elif direction == "sell" and q10_target is not None and tp["price"] < q10_target:
            in_reach = False
        for sl in sl_candidates:
            if sl["distance"] <= 0:
                continue
            rr = tp["distance"] / sl["distance"]
            if rr >= min_rr:
                valid_pairs.append(
                    {
                        "tp": tp,
                        "sl": sl,
                        "rr": round(rr, 2),
                        "score": round(tp["score"] + sl["score"], 3),
                        "reachable": in_reach,
                    }
                )

    entry_allowed = adr_ctx.get("entry_allowed", True)
    rejection_reason = None

    reachable_pairs = [p for p in valid_pairs if p["reachable"]]
    chosen_pool = reachable_pairs

    if not chosen_pool:
        # Check if a synthetic min-R:R target fits inside both ADR cap and TimesFM Q10-Q90 cone
        best_sl = sl_candidates[0]
        sl_dist = best_sl["distance"]
        req_tp_dist = round(sl_dist * min_rr, 5)
        max_allowed_tp_dist = adr_ctx.get("target_tp_max_distance", adr_ctx.get("adr", 0.0) * 0.8)
        room_pct = adr_ctx.get("room_remaining_pct", 1.0)
        synthetic_tp_price = round(entry_price + req_tp_dist if direction == "buy" else entry_price - req_tp_dist, 5)
        synthetic_in_cone = (direction == "buy" and (q90_target is None or synthetic_tp_price <= q90_target)) or (
            direction == "sell" and (q10_target is None or synthetic_tp_price >= q10_target)
        )
        if req_tp_dist <= max_allowed_tp_dist * 1.15 and room_pct >= 0.20 and synthetic_in_cone:
            synthetic_tp = {
                "price": synthetic_tp_price,
                "distance": req_tp_dist,
                "basis": "synthetic_min_rr_adr_target",
                "score": 0.5,
            }
            tp_candidates = [synthetic_tp] + tp_candidates
            chosen_pool = []
        elif valid_pairs:
            chosen_pool = valid_pairs
        else:
            entry_allowed = False
            rejection_reason = "insufficient_rr_within_adr"

    if chosen_pool:
        chosen_pool.sort(key=lambda p: (p["score"], p["rr"]), reverse=True)
        best_tp = chosen_pool[0]["tp"]
        best_sl = chosen_pool[0]["sl"]
        tp_candidates = [best_tp] + [t for t in tp_candidates if t["price"] != best_tp["price"]]
        sl_candidates = [best_sl] + [s for s in sl_candidates if s["price"] != best_sl["price"]]

    top_tp = tp_candidates[:3]
    top_sl = sl_candidates[:3]
    selected_rr = round(top_tp[0]["distance"] / max(top_sl[0]["distance"], 1e-9), 2) if top_tp and top_sl else 0.0

    pullback_offset = 0.382 * atr if atr > 0 else 0.002 * entry_price
    limit_entry = round(entry_price - pullback_offset if direction == "buy" else entry_price + pullback_offset, 5)

    res = {
        "symbol": symbol,
        "direction": direction,
        "entry_price": entry_price,
        "recommended_entry_type": "LIMIT",
        "pullback_entry_price": limit_entry,
        "adr": adr_ctx["adr"],
        "volatility_regime": adr_ctx.get("volatility_regime", "normal"),
        "room_remaining_pct": adr_ctx.get("room_remaining_pct"),
        "entry_allowed": entry_allowed,
        "min_rr_ratio": min_rr,
        "selected_rr": selected_rr,
        "top_tp_candidates": top_tp,
        "top_sl_candidates": top_sl,
        "tp1": top_tp[0]["price"] if top_tp else None,
        "tp2": top_tp[1]["price"] if len(top_tp) > 1 else (top_tp[0]["price"] if top_tp else None),
        "sl": top_sl[0]["price"] if top_sl else None,
        "stop_loss": top_sl[0]["price"] if top_sl else None,
        "take_profit": top_tp[0]["price"] if top_tp else None,
        "rr_ratio": selected_rr,
        "sl_ceiling_harmonized": sl_ceiling_harmonized,
        "instruction": (
            "Prefer the highest-scored candidate for both TP and SL. If no candidate scores "
            "> 0, no valid structural intraday setup exists right now — prefer WAIT."
        ),
    }
    if not entry_allowed and rejection_reason:
        res["rejection_reason"] = rejection_reason
    return res
