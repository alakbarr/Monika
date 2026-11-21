import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator

logger = logging.getLogger("TradingAgent.DailyRangeCalculator")

DEFAULT_LOOKBACK_FX = 5
DEFAULT_LOOKBACK_247 = 7
DEFAULT_LOOKBACK_BASELINE = 20


def _resolve_lookback_days(symbol: str, settings: dict) -> int:
    risk_cfg = (settings or {}).get("trading", {}).get("risk", {})
    always_open = set((settings or {}).get("trading", {}).get("24_7_assets", ["BTCUSD"]))
    if symbol in always_open:
        return int(risk_cfg.get("adr_lookback_days_247", DEFAULT_LOOKBACK_247))
    return int(risk_cfg.get("adr_lookback_days_fx", DEFAULT_LOOKBACK_FX))


def _trimmed_average(ranges: list[float]) -> float:
    """Drop the single highest range (news-day outlier) when >=5 samples, so ADR
    reflects a *typical* day rather than one anomalous session."""
    if not ranges:
        return 0.0
    valid_ranges = [float(r) for r in ranges if isinstance(r, (int, float)) and r >= 0.0]
    if not valid_ranges:
        return 0.0
    if len(valid_ranges) >= 5:
        trimmed = sorted(valid_ranges)[:-1]
        return sum(trimmed) / len(trimmed)
    return sum(valid_ranges) / len(valid_ranges)


from typing import Optional


async def _compute_baseline_adr(
    session: AsyncSession, symbol: str, lookback_days: int, as_of: Optional[datetime] = None
):
    stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol).where(PriceOHLCV.timeframe == "D1")
    if as_of:
        stmt = stmt.where(PriceOHLCV.timestamp <= as_of)
    stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(lookback_days + 2)
    rows = (await session.execute(stmt)).scalars().all()
    rows = list(rows)
    if len(rows) < 10:
        return None
    history = rows[1 : 1 + lookback_days] if len(rows) > lookback_days else rows[1:]
    ranges = [r.high - r.low for r in history if r.high and r.low and r.high > r.low]
    if len(ranges) < 8:
        return None
    return _trimmed_average(ranges)


def _classify_volatility_regime(adr_short: float, adr_baseline):
    if not adr_baseline or adr_baseline <= 0:
        return ("normal", 1.0)
    ratio = round(adr_short / adr_baseline, 3)
    if ratio >= 1.35:
        return ("expanding_fast", ratio)
    elif ratio >= 1.15:
        return ("expanding", ratio)
    elif ratio <= 0.65:
        return ("contracting_fast", ratio)
    elif ratio <= 0.85:
        return ("contracting", ratio)
    return ("normal", ratio)


def _band_scale_factor(vol_regime: str) -> dict:
    table = {
        "expanding_fast": {"tp_min": 1.00, "tp_max": 1.05, "sl_min": 1.15, "sl_max": 1.20},
        "expanding": {"tp_min": 1.00, "tp_max": 1.03, "sl_min": 1.05, "sl_max": 1.10},
        "normal": {"tp_min": 1.00, "tp_max": 1.00, "sl_min": 1.00, "sl_max": 1.00},
        "contracting": {"tp_min": 0.92, "tp_max": 0.92, "sl_min": 0.90, "sl_max": 0.88},
        "contracting_fast": {"tp_min": 0.85, "tp_max": 0.85, "sl_min": 0.80, "sl_max": 0.75},
    }
    return table.get(vol_regime, table["normal"])


async def compute_daily_range_context(
    session: AsyncSession,
    symbol: str,
    settings: Optional[dict] = None,
    as_of: Optional[datetime] = None,
    lookback_days: Optional[int] = None,
    atr_h4: Optional[float] = None,
) -> dict:
    settings = settings or {}
    risk_cfg = settings.get("trading", {}).get("risk", {})
    if lookback_days is None:
        lookback_days = _resolve_lookback_days(symbol, settings)
    else:
        lookback_days = max(3, int(lookback_days))
    effective_as_of = as_of or clock.get_simulated_now()
    stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol).where(PriceOHLCV.timeframe == "D1")
    if effective_as_of:
        stmt = stmt.where(PriceOHLCV.timestamp <= effective_as_of)
    stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(lookback_days + 2)
    rows = (await session.execute(stmt)).scalars().all()
    if len(rows) < 3:
        return {"error": f"Insufficient D1 history for {symbol} ({len(rows)} bars, need >= 3)"}

    rows = list(rows)
    now = effective_as_of or clock.now()
    today_bar = rows[0]
    today_ts = (
        today_bar.timestamp.replace(tzinfo=timezone.utc) if today_bar.timestamp.tzinfo is None else today_bar.timestamp
    )
    is_today_forming = today_ts.date() == now.date()

    if is_today_forming:
        today_open, today_high, today_low = today_bar.open, today_bar.high, today_bar.low
        history_rows = rows[1 : 1 + lookback_days]
        if effective_as_of is not None:
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            h1_stmt = (
                select(PriceOHLCV)
                .where(
                    PriceOHLCV.symbol == symbol,
                    PriceOHLCV.timeframe == "H1",
                    PriceOHLCV.timestamp >= day_start,
                    PriceOHLCV.timestamp <= now,
                )
                .order_by(PriceOHLCV.timestamp.asc())
            )
            h1_res = await session.execute(h1_stmt)
            h1_scalars = h1_res.scalars().all() if h1_res is not None else []
            h1_bars = [b for b in h1_scalars if getattr(b, "timeframe", None) == "H1"]
            if h1_bars:
                today_open = float(h1_bars[0].open)
                today_high = max(float(b.high) for b in h1_bars)
                today_low = min(float(b.low) for b in h1_bars)
    else:
        today_open = today_high = today_low = today_bar.close
        history_rows = rows[0:lookback_days]

    if len(history_rows) < 3:
        return {"error": f"Insufficient completed D1 history for {symbol} ADR calc ({len(history_rows)} bars)"}

    ranges_raw = [r.high - r.low for r in history_rows if r.high and r.low and r.high > r.low]
    if not ranges_raw:
        return {"error": f"No valid D1 ranges for {symbol}"}

    adr_raw_avg = sum(ranges_raw) / len(ranges_raw)
    adr = _trimmed_average(ranges_raw)
    if adr <= 0:
        return {"error": f"Computed ADR <= 0 for {symbol}"}

    baseline_days = int(risk_cfg.get("adr_baseline_lookback_days", DEFAULT_LOOKBACK_BASELINE))
    adr_baseline = await _compute_baseline_adr(session, symbol, baseline_days, as_of=effective_as_of)
    vol_regime, expansion_ratio = _classify_volatility_regime(adr, adr_baseline)
    scale = _band_scale_factor(vol_regime)

    today_range_so_far = max(0.0, today_high - today_low)
    today_range_pct_of_adr = min(1.5, today_range_so_far / adr) if adr > 0 else 0.0
    move_from_open_up = max(0.0, today_high - today_open)
    move_from_open_down = max(0.0, today_open - today_low)

    # SOTA TimesFM 3.0 Predictive Volatility & Range Integration
    timesfm_data = None
    try:
        from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

        engine = TimesFMEngine(settings)
        timesfm_data = await engine.get_latest_forecast(
            session, symbol, timeframe="H1", max_age_hours=8.0, as_of=effective_as_of
        )
    except Exception as tfm_err:
        logger.debug(f"[{symbol}] TimesFM forecast lookup failed (non-fatal): {tfm_err}")

    if timesfm_data and not timesfm_data.get("is_fallback", False) and timesfm_data.get("expected_range", 0) > 0:
        tfm_range = float(timesfm_data["expected_range"])
        tfm_ratio = float(timesfm_data.get("volatility_expansion_ratio", 1.0))
        # Blend empirical ADR with forward-looking TimesFM expected range (60% ADR, 40% TimesFM)
        effective_range = (adr * 0.60) + (tfm_range * 0.40)
        # Re-tune scale if TimesFM detects impending volatility breakout or squeeze
        if tfm_ratio >= 1.25 and vol_regime in ("normal", "contracting"):
            vol_regime = "expanding"
            scale = _band_scale_factor("expanding")
        elif tfm_ratio <= 0.75 and vol_regime in ("normal", "expanding"):
            vol_regime = "contracting"
            scale = _band_scale_factor("contracting")
    else:
        effective_range = adr
        tfm_range = None
        tfm_ratio = None

    resolved_atr_h4: Optional[float] = None
    if atr_h4 is not None:
        try:
            cand_atr = float(atr_h4)
            if cand_atr > 0:
                resolved_atr_h4 = cand_atr
        except ValueError, TypeError:
            resolved_atr_h4 = None

    if resolved_atr_h4 is None:
        resolved_atr_h4 = await _auto_fetch_h4_atr(session, symbol, effective_as_of, rows)

    ref_adr = max(adr_raw_avg, effective_range, (resolved_atr_h4 or 0.0) * 2.5)

    from monika.core.config.risk_defaults import (
        DEFAULT_INTRADAY_MAX_SL_ADR_PCT,
        DEFAULT_INTRADAY_TP_MAX_ADR_PCT,
        DEFAULT_INTRADAY_TP_MIN_ADR_PCT,
    )

    tp_min_pct = float(risk_cfg.get("intraday_tp_min_adr_pct", DEFAULT_INTRADAY_TP_MIN_ADR_PCT)) * scale["tp_min"]
    tp_max_pct = float(risk_cfg.get("intraday_tp_max_adr_pct", DEFAULT_INTRADAY_TP_MAX_ADR_PCT)) * scale["tp_max"]
    sl_min_pct = float(risk_cfg.get("intraday_min_sl_adr_pct", 0.10)) * scale.get("sl_min", 1.0)
    sl_max_pct = min(
        0.85, float(risk_cfg.get("intraday_max_sl_adr_pct", DEFAULT_INTRADAY_MAX_SL_ADR_PCT)) * scale["sl_max"]
    )
    tolerance = float(risk_cfg.get("intraday_adr_band_tolerance_pct", 0.1))

    room_remaining_pct = max(0.0, 1.0 - today_range_pct_of_adr)

    # Forward-looking ADR consumption: check net displacement and late NY horizon
    today_close = float(today_bar.close) if today_bar.close is not None else today_open
    net_displacement = abs(today_close - today_open)
    is_late_ny_session = (effective_as_of.hour >= 18) if effective_as_of else False

    if is_late_ny_session:
        # Next trading session horizon blend: room remaining reflects fresh session capacity
        room_remaining_pct = max(0.50, 1.0 - (net_displacement / ref_adr if ref_adr > 0 else 0.0))
        entry_allowed = True
        session_recommendation = "late_session_fresh_horizon"
    elif today_range_pct_of_adr >= 0.70 and net_displacement < (today_range_so_far * 0.50):
        # Pullback underway: net displacement is significantly less than extreme range
        room_remaining_pct = max(0.35, 1.0 - (net_displacement / ref_adr if ref_adr > 0 else 0.0))
        entry_allowed = True
        session_recommendation = "pullback_entry_allowed"
    elif room_remaining_pct < 0.15:
        session_recommendation, entry_allowed = "avoid_new_entry_low_room", False
    elif room_remaining_pct < 0.30:
        session_recommendation, entry_allowed = "reduced_target", True
    else:
        session_recommendation, entry_allowed = "full_target", True

    # Time-decay: shrink the upper TP bound as the day's typical range gets used up
    if room_remaining_pct < 0.5 and not is_late_ny_session:
        decay_factor = max(0.55, room_remaining_pct / 0.5)
        tp_max_pct = tp_min_pct + (tp_max_pct - tp_min_pct) * decay_factor

    target_tp_min = ref_adr * tp_min_pct
    target_tp_max = max(target_tp_min * 1.05, ref_adr * tp_max_pct)
    target_sl_min = ref_adr * sl_min_pct
    target_sl_max = ref_adr * sl_max_pct

    atr_harmonized = False
    precision = 6
    if resolved_atr_h4 is not None and resolved_atr_h4 > 0:
        min_sl_ceiling = round(1.25 * resolved_atr_h4, precision)
        if round(target_sl_max, precision) < min_sl_ceiling:
            target_sl_max = min_sl_ceiling
            atr_harmonized = True
        min_tp_ceiling = round(1.65 * target_sl_max, precision)
        if round(target_tp_max, precision) < min_tp_ceiling:
            target_tp_max = min_tp_ceiling
            atr_harmonized = True
        if atr_harmonized:
            target_tp_min = max(target_tp_min, round(1.50 * resolved_atr_h4, precision))

    res_dict = {
        "symbol": symbol,
        "lookback_days": lookback_days,
        "adr": round(adr, 6),
        "adr_5d": round(adr, 6),
        "adr_raw_avg": round(adr_raw_avg, 6),
        "outlier_trimmed": len(ranges_raw) >= 5,
        "volatility_regime": vol_regime,
        "volatility_expansion_ratio": expansion_ratio,
        "band_scale_factor": scale,
        "today_open": round(today_open, 6),
        "today_high_so_far": round(today_high, 6),
        "today_low_so_far": round(today_low, 6),
        "today_range_so_far": round(today_range_so_far, 6),
        "today_range_pct_of_adr": round(today_range_pct_of_adr, 4),
        "room_remaining_pct": round(room_remaining_pct, 4),
        "move_from_open_up": round(move_from_open_up, 6),
        "move_from_open_down": round(move_from_open_down, 6),
        "target_tp_min_distance": round(target_tp_min, 6),
        "target_tp_max_distance": round(target_tp_max, 6),
        "target_sl_min_distance": round(target_sl_min, 6),
        "target_sl_max_distance": round(target_sl_max, 6),
        "atr_harmonized": atr_harmonized,
        "band_tolerance_pct": tolerance,
        "session_recommendation": session_recommendation,
        "entry_allowed": entry_allowed,
        "timesfm_range": round(tfm_range, 6) if tfm_range is not None else None,
        "timesfm_vol_ratio": round(tfm_ratio, 3) if tfm_ratio is not None else None,
        "effective_range": round(effective_range, 6),
        "computed_at": now.isoformat(),
    }
    if resolved_atr_h4 is not None and resolved_atr_h4 > 0:
        res_dict["atr_h4"] = round(resolved_atr_h4, precision)
    return res_dict


def _extract_indicator_atr(row: object) -> Optional[float]:
    if row is None:
        return None
    raw_json = getattr(row, "value_json", None)
    parsed: object = None
    if isinstance(raw_json, str):
        try:
            parsed = json.loads(raw_json)
        except Exception:
            parsed = None
    elif isinstance(raw_json, (dict, int, float)) and not isinstance(raw_json, bool):
        parsed = raw_json

    if isinstance(parsed, dict):
        cand = parsed.get("atr", parsed.get("value"))
        if isinstance(cand, (int, float)) and not isinstance(cand, bool) and float(cand) > 0:
            return float(cand)
    elif isinstance(parsed, (int, float)) and not isinstance(parsed, bool) and float(parsed) > 0:
        return float(parsed)

    raw_val = getattr(row, "value", None)
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) and float(raw_val) > 0:
        return float(raw_val)
    return None


async def _auto_fetch_h4_atr(
    session: AsyncSession,
    symbol: str,
    effective_as_of: Optional[datetime],
    d1_rows: list,
) -> Optional[float]:
    try:
        ind_stmt = (
            select(TechnicalIndicator)
            .where(TechnicalIndicator.symbol == symbol)
            .where(TechnicalIndicator.timeframe == "H4")
            .where(TechnicalIndicator.indicator_name.in_(["ATR_14", "ATR"]))
        )
        if effective_as_of is not None:
            ind_stmt = ind_stmt.where(TechnicalIndicator.timestamp <= effective_as_of)
        ind_stmt = ind_stmt.order_by(TechnicalIndicator.timestamp.desc()).limit(1)
        ind_res = await session.execute(ind_stmt)
        if ind_res is not None:
            ind_row = ind_res.scalar_one_or_none()
            val = _extract_indicator_atr(ind_row)
            if val is not None and val > 0:
                return val
            ind_list = ind_res.scalars().all()
            if isinstance(ind_list, (list, tuple)) and ind_list:
                val = _extract_indicator_atr(ind_list[0])
                if val is not None and val > 0:
                    return val
    except Exception:
        pass

    try:
        h4_stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol).where(PriceOHLCV.timeframe == "H4")
        if effective_as_of is not None:
            h4_stmt = h4_stmt.where(PriceOHLCV.timestamp <= effective_as_of)
        h4_stmt = h4_stmt.order_by(PriceOHLCV.timestamp.desc()).limit(15)
        h4_res = await session.execute(h4_stmt)
        h4_scalars = h4_res.scalars().all() if h4_res is not None else []
        if isinstance(h4_scalars, (list, tuple)):
            h4_bars = [
                b
                for b in h4_scalars
                if (
                    getattr(b, "timeframe", None) == "H4"
                    or (getattr(b, "timeframe", None) is None and b not in d1_rows)
                )
                and isinstance(getattr(b, "high", None), (int, float))
                and isinstance(getattr(b, "low", None), (int, float))
                and float(b.high) > float(b.low)
            ]
            if len(h4_bars) >= 2:
                chrono = list(reversed(h4_bars))
                trs: list[float] = []
                for idx in range(1, len(chrono)):
                    cur = chrono[idx]
                    prev = chrono[idx - 1]
                    h_val = float(cur.high)
                    l_val = float(cur.low)
                    prev_c = getattr(prev, "close", None)
                    if isinstance(prev_c, (int, float)):
                        pc = float(prev_c)
                        tr = max(h_val - l_val, abs(h_val - pc), abs(l_val - pc))
                    else:
                        tr = h_val - l_val
                    if tr > 0:
                        trs.append(tr)
                if trs:
                    return sum(trs) / len(trs)
    except Exception:
        pass
    return None


get_optimal_intraday_levels = compute_daily_range_context
