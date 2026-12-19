import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.runtime_ports import get_timesfm_engine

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


def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _is_d1_bar_forming(bar_ts: datetime, ref_now: datetime) -> bool:
    """Broker-offset-agnostic check: a D1 bar opened at `bar_ts` is forming iff bar_ts <= ref_now < bar_ts + 24h."""
    bt = _to_utc(bar_ts)
    rn = _to_utc(ref_now)
    return bt <= rn < (bt + timedelta(hours=24))


async def _compute_baseline_adr(session: Any, symbol: str, lookback_days: int, as_of: Optional[datetime] = None):
    port = get_analysis_data_port(session)
    rows = (
        list(reversed(await port.get_ohlcv_bars(symbol, "D1", limit=lookback_days + 2, as_of=as_of)))
        if port is not None
        else []
    )
    if len(rows) < 10:
        return None
    ref_now = _to_utc(as_of or clock.now())
    closed_rows = [
        r
        for r in rows
        if not (isinstance(r.get("timestamp"), datetime) and _is_d1_bar_forming(r["timestamp"], ref_now))
    ]
    history = closed_rows[:lookback_days]
    ranges = [
        float(r["high"]) - float(r["low"])
        for r in history
        if r.get("high") and r.get("low") and float(r["high"]) > float(r["low"])
    ]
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
    session: Any,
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
    repo = get_analysis_data_port(session)
    rows = (
        await repo.get_ohlcv_bars_window(symbol, "D1", as_of=effective_as_of, limit=lookback_days + 2, ascending=False)
        if repo is not None
        else []
    )
    if len(rows) < 3:
        return {"error": f"Insufficient D1 history for {symbol} ({len(rows)} bars, need >= 3)"}

    rows = list(rows)
    now = _to_utc(effective_as_of or clock.now())
    today_bar = rows[0]
    ts_raw = today_bar["timestamp"]
    today_ts = _to_utc(ts_raw)
    is_today_forming = _is_d1_bar_forming(today_ts, now)

    if is_today_forming:
        today_open, today_high, today_low = today_bar["open"], today_bar["high"], today_bar["low"]
        today_close_causal = float(today_bar["close"]) if today_bar.get("close") is not None else float(today_open)
        history_rows = rows[1 : 1 + lookback_days]
        if effective_as_of is not None and repo is not None:
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            h1_start = min(today_ts, day_start)
            h1_cutoff = now - timedelta(hours=1)
            h1_raw = await repo.get_ohlcv_bars_window(
                symbol, "H1", start_time=h1_start, as_of=h1_cutoff, limit=None, ascending=True
            )
            h1_bars = [b for b in h1_raw if b.get("timeframe") == "H1"]
            if h1_bars:
                today_open = float(h1_bars[0]["open"])
                today_high = max(float(b["high"]) for b in h1_bars)
                today_low = min(float(b["low"]) for b in h1_bars)
                today_close_causal = float(h1_bars[-1]["close"])
    else:
        today_open = today_high = today_low = today_bar["close"]
        today_close_causal = float(today_bar["close"])
        history_rows = rows[0:lookback_days]

    if len(history_rows) < 3:
        return {"error": f"Insufficient completed D1 history for {symbol} ADR calc ({len(history_rows)} bars)"}

    ranges_raw = [r["high"] - r["low"] for r in history_rows if r["high"] and r["low"] and r["high"] > r["low"]]
    if not ranges_raw:
        return {"error": f"No valid D1 ranges for {symbol}"}

    adr_raw_avg = sum(ranges_raw) / len(ranges_raw)
    adr = _trimmed_average(ranges_raw)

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
        _tfm_cls = get_timesfm_engine()
        engine = _tfm_cls(settings) if _tfm_cls is not None else None
        timesfm_data = (
            await engine.get_latest_forecast(session, symbol, timeframe="H1", max_age_hours=8.0, as_of=effective_as_of)
            if engine is not None
            else None
        )
    except Exception as tfm_err:
        logger.debug(f"[{symbol}] TimesFM forecast lookup failed (non-fatal): {tfm_err}")

    if timesfm_data and not timesfm_data.get("is_fallback", False) and timesfm_data.get("expected_range", 0) > 0:
        raw_tfm_range = float(timesfm_data["expected_range"])
        tfm_range = max(adr * 0.35, min(adr * 2.50, raw_tfm_range)) if adr > 0 else raw_tfm_range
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

    ref_adr = max(effective_range, (resolved_atr_h4 or 0.0) * 2.5)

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

    # Forward-looking ADR consumption: check net displacement and late NY horizon (strictly causal close)
    today_close = today_close_causal
    net_displacement = abs(today_close - today_open)
    is_late_ny_session = now.hour >= 18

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
    session: Any,
    symbol: str,
    effective_as_of: Optional[datetime],
    d1_rows: list,
) -> Optional[float]:
    repo = get_analysis_data_port(session)
    if repo is None:
        return None
    try:
        for ind_name in ("ATR_14", "ATR"):
            ind_row = await repo.get_latest_indicator(symbol, "H4", ind_name, as_of=effective_as_of)
            if ind_row:
                raw = ind_row.get("value")
                val = raw.get("atr", raw.get("value")) if isinstance(raw, dict) else raw
                if isinstance(val, (int, float)) and not isinstance(val, bool) and float(val) > 0:
                    return float(val)
    except Exception as exc:
        logger.debug("DailyRangeCalculator DB ATR lookup skipped: %s", exc)

    try:
        h4_scalars = await repo.get_ohlcv_bars_window(symbol, "H4", as_of=effective_as_of, limit=15, ascending=False)
        if isinstance(h4_scalars, (list, tuple)):
            d1_keys = {(r.get("timestamp"), r.get("high"), r.get("low")) for r in d1_rows}
            h4_bars = [
                b
                for b in h4_scalars
                if (
                    b.get("timeframe") == "H4"
                    or (b.get("timeframe") is None and (b.get("timestamp"), b.get("high"), b.get("low")) not in d1_keys)
                )
                and isinstance(b.get("high"), (int, float))
                and isinstance(b.get("low"), (int, float))
                and float(b["high"]) > float(b["low"])
            ]
            if len(h4_bars) >= 2:
                chrono = list(reversed(h4_bars))
                trs: list[float] = []
                for idx in range(1, len(chrono)):
                    cur = chrono[idx]
                    prev = chrono[idx - 1]
                    h_val = float(cur["high"])
                    l_val = float(cur["low"])
                    prev_c = prev.get("close")
                    if isinstance(prev_c, (int, float)):
                        pc = float(prev_c)
                        tr = max(h_val - l_val, abs(h_val - pc), abs(l_val - pc))
                    else:
                        tr = h_val - l_val
                    trs.append(tr)
                return sum(trs) / len(trs)
    except Exception as exc:
        logger.debug("DailyRangeCalculator OHLCV TR fallback skipped: %s", exc)
    return None


get_optimal_intraday_levels = compute_daily_range_context
