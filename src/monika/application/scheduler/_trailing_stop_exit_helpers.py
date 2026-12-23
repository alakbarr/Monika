# ==============================================================================
# File: scheduler/_trailing_stop_exit_helpers.py
# ==============================================================================

"""Custom exit mode evaluators decomposed from _trailing_stop_evaluators."""

from collections.abc import Collection
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

from monika.application.validation.data_validator import _is_nyse_holiday
from monika.core.config.settings import get_timesfm_config
from monika.core.risk.trailing_math import compute_equity_profit_lock_sl, is_equity_intraday_eod_due
from monika.domain.risk.position_sizing import get_instrument_spec
from monika.domain.risk.timesfm_math import compute_safe_partial_lots, compute_trade_tail_metrics


def closed_exit_result(pos: Any, r: str, ok_val: bool) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
    """Build standard early-close result tuple for custom exit modes."""
    return (
        True,
        None,
        r,
        {"symbol": pos.symbol, "ticket": pos.mt5_ticket, "action": "closed", "reason": r, "success": ok_val},
    )


async def resolve_risk_distance(
    store: Any, session: Any, pos: Any, override_cfg: Dict[str, Any], entry: float, current_sl: Optional[float]
) -> float:
    """Resolve initial R distance from override_cfg, DB analysis initial SL, or active SL."""
    orig_sl = override_cfg.get("initial_sl")
    if isinstance(orig_sl, (int, float)) and not isinstance(orig_sl, bool) and float(orig_sl) > 0:
        return abs(entry - float(orig_sl))
    if getattr(pos, "analysis_id", None):
        init_sl_val = await store.get_initial_stop_for_analysis(analysis_id=int(pos.analysis_id), tx=session)
        if init_sl_val is not None and init_sl_val > 0:
            return abs(entry - float(init_sl_val))
    if current_sl is not None and current_sl > 0:
        c_sl = float(current_sl)
        if (pos.direction == "buy" and c_sl < entry) or (pos.direction == "sell" and c_sl > entry):
            return abs(entry - c_sl)
    return 0.0


def _count_nyse_trading_days_held(pos: Any, now_ny: datetime) -> int:
    trading_days_held = 0
    if getattr(pos, "opened_at", None):
        opened = pos.opened_at.replace(tzinfo=timezone.utc) if pos.opened_at.tzinfo is None else pos.opened_at
        opened_ny = opened.astimezone(now_ny.tzinfo)
        cur_d = opened_ny.date()
        while cur_d < now_ny.date():
            cur_d += timedelta(days=1)
            if cur_d.weekday() < 5 and not _is_nyse_holiday(cur_d):
                trading_days_held += 1
        if (
            cur_d == now_ny.date()
            and now_ny.date() > opened_ny.date()
            and (now_ny.hour < 15 or (now_ny.hour == 15 and now_ny.minute < 55))
            and trading_days_held > 0
        ):
            trading_days_held -= 1
    return trading_days_held


def _filter_closed_d1_bars(d1_rows: list[Any], now_ny: datetime) -> list[Any]:
    closed_d1: list[Any] = []
    for bar in reversed(d1_rows):
        bt = getattr(bar, "timestamp", None)
        if bt is not None:
            bt_utc = bt.replace(tzinfo=timezone.utc) if bt.tzinfo is None else bt
            bt_ny = bt_utc.astimezone(now_ny.tzinfo)
            if (
                bt_ny.date() == now_ny.date()
                and now_ny.weekday() < 5
                and (now_ny.hour < 15 or (now_ny.hour == 15 and now_ny.minute < 55))
            ):
                continue
        closed_d1.append(bar)
    return closed_d1


async def eval_london_gold_intraday(
    manager: Any,
    session: Any,
    pos: Any,
    override_cfg: Dict[str, Any],
    current_price: float,
    age_hours: float,
    now_utc: datetime,
) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
    """Close London Gold intraday positions on 14h timeout or Friday 20:30 UTC cutoff (skip generic trail)."""
    friday_cutoff = str(override_cfg.get("friday_close_utc", "20:30"))
    max_hold_hours = float(override_cfg.get("max_hold_hours", 14.0))
    is_fri_due = (now_utc.weekday() == 4 and now_utc.strftime("%H:%M") >= friday_cutoff) or now_utc.weekday() >= 5
    if is_fri_due or age_hours >= max_hold_hours:
        reason = "london_gold_intraday_friday_close" if is_fri_due else "london_gold_intraday_max_hold"
        ok = await manager._close_position_with_paper_sync(
            session,
            pos,
            requested_by="trailing_stop_manager_london_gold_intraday",
            reason=reason,
            exit_price=current_price,
        )
        return closed_exit_result(pos, reason, ok)
    return True, None, "", None


async def eval_equity_intraday_eod(
    manager: Any, session: Any, pos: Any, override_cfg: Dict[str, Any], current_price: float, now_utc: datetime
) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
    """Close intraday equity positions at the configured ET cutoff."""
    eod_hour = int(override_cfg.get("eod_close_et_hour", 15))
    eod_min = int(override_cfg.get("eod_close_et_minute", 55))
    if is_equity_intraday_eod_due(now_utc, getattr(pos, "opened_at", None), eod_hour=eod_hour, eod_minute=eod_min):
        ok = await manager._close_position_with_paper_sync(
            session,
            pos,
            requested_by="trailing_stop_manager_equity_intraday_eod",
            reason="equity_intraday_eod",
            exit_price=current_price,
        )
        return closed_exit_result(pos, "equity_intraday_eod", ok)
    return True, None, "", None


async def eval_equity_sma5_d1(
    manager: Any,
    session: Any,
    store: Any,
    pos: Any,
    sym_aliases: Collection[str],
    override_cfg: Dict[str, Any],
    current_price: float,
    entry: float,
    current_sl: Optional[float],
    atr: float,
    now_utc: datetime,
) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
    """Evaluate equity D1 SMA5 mean-reversion exit, max holding days, and profit-lock stop."""
    now_ny = now_utc.astimezone(ZoneInfo("America/New_York"))
    max_days = int(override_cfg.get("max_hold_trading_days", 4))
    trading_days_held = _count_nyse_trading_days_held(pos, now_ny)

    d1_rows: list[Any] = await store.list_recent_ohlcv_bars(
        symbols=sym_aliases, timeframe="D1", before_or_at=now_utc, inclusive=True, limit=12, tx=session
    )
    closed_d1 = _filter_closed_d1_bars(d1_rows, now_ny)

    exit_reason: Optional[str] = None
    if trading_days_held >= max_days:
        exit_reason = f"equity_sma5_d1_max_hold ({trading_days_held}d >= {max_days}d)"
    elif len(closed_d1) >= 5:
        sma5 = sum(float(b.close) for b in closed_d1[-5:]) / 5.0
        last_d1_close = float(closed_d1[-1].close)
        if (pos.direction == "buy" and last_d1_close > sma5) or (pos.direction == "sell" and last_d1_close < sma5):
            exit_reason = f"equity_sma5_d1_close_exit (close={last_d1_close:.2f} vs sma5={sma5:.2f})"

    if exit_reason:
        ok = await manager._close_position_with_paper_sync(
            session,
            pos,
            requested_by="trailing_stop_manager_equity_sma5",
            reason=exit_reason,
            exit_price=current_price,
        )
        return closed_exit_result(pos, exit_reason, ok)

    profit_lock_mult = float(override_cfg.get("profit_lock_atr_mult", 0.0) or 0.0)
    entry_atr_val = float(override_cfg.get("entry_atr") or atr or 0.0)
    lock_sl = compute_equity_profit_lock_sl(
        direction=pos.direction,
        entry_price=entry,
        current_sl=current_sl,
        favorable_price=current_price,
        atr_value=entry_atr_val,
        trigger_atr_mult=profit_lock_mult,
        lock_atr_mult=1.0,
    )
    if lock_sl is not None:
        return True, lock_sl, f"equity_profit_lock (+{profit_lock_mult:.1f} ATR)", None

    dyn_cfg = get_timesfm_config(getattr(manager, "settings", None)).get("dynamic_exit")
    raw_pos_sid = getattr(pos, "source_strategy_id", None) or override_cfg.get("strategy_id")
    pos_sid = raw_pos_sid.strip() if isinstance(raw_pos_sid, str) and raw_pos_sid.strip() else None
    default_dyn_strats = (
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
    )
    app_strats = dyn_cfg.get("applicable_strategies") if isinstance(dyn_cfg, dict) else None
    if isinstance(app_strats, list):
        dyn_applicable = len(app_strats) > 0 and (pos_sid is None or pos_sid in app_strats)
    else:
        dyn_applicable = pos_sid is None or pos_sid in default_dyn_strats
    if (
        isinstance(dyn_cfg, dict)
        and dyn_cfg.get("enabled", False)
        and dyn_applicable
        and not override_cfg.get("partial_tp1_executed")
    ):
        risk_dist = await resolve_risk_distance(store, session, pos, override_cfg, entry, current_sl)
        sign = 1.0 if pos.direction == "buy" else -1.0
        profit_r = ((current_price - entry) * sign) / risk_dist if risk_dist > 0.0 else 0.0
        if profit_r >= float(dyn_cfg.get("profit_arm_r", 0.25)):
            tfm_fc: Any = await store.get_timesfm_volatility_forecast(
                symbol=pos.symbol,
                settings=manager.settings,
                tx=session,
                timeframe="D1",
                max_age_hours=24.0,
            )
            if isinstance(tfm_fc, dict) and not tfm_fc.get("is_fallback", False):
                vr = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
                tail_m = compute_trade_tail_metrics(
                    tfm_fc.get("quantiles") or {},
                    current_price,
                    float(current_sl or (entry - sign * risk_dist)),
                    entry_atr_val,
                    direction=str(pos.direction),
                )
                exc_ratio = float(tail_m.get("excursion_ratio", 1.0))
                if vr < float(dyn_cfg.get("low_vol_ratio_threshold", 0.90)) or exc_ratio < float(
                    dyn_cfg.get("low_excursion_ratio_threshold", 0.90)
                ):
                    spec = get_instrument_spec(pos.symbol)
                    if spec is None:
                        return True, None, "", None
                    part_lots = compute_safe_partial_lots(
                        float(getattr(pos, "volume", 0.0) or 0.0),
                        float(dyn_cfg.get("partial_close_fraction", 0.50)),
                        spec.lot_step,
                        spec.min_lot,
                    )
                    from monika.application.scheduler._trailing_stop_helpers import queue_override_update
                    from monika.core.primitives.async_locks import get_shared_ticket_lock

                    ticket_val = getattr(pos, "mt5_ticket", None)
                    ticket_key = int(ticket_val or getattr(pos, "id", 0) or 0)
                    is_paper_pos = bool(getattr(pos, "is_paper", False))
                    if part_lots > 0.0 and ticket_val:
                        exec_svc = getattr(manager, "execution_service", None)
                        if exec_svc is None:
                            return True, None, "", None
                        async with get_shared_ticket_lock(ticket_key):
                            close_res = await exec_svc.close_position_by_ticket(
                                ticket_val,
                                lots=part_lots,
                                requested_by="trailing_stop_manager_timesfm_dyn_exit",
                                reason=f"TimesFM D1 low-elasticity partial close (vr={vr:.2f}, exc={exc_ratio:.2f})",
                            )
                        if not (isinstance(close_res, dict) and close_res.get("success")):
                            return True, None, "", None
                    elif not is_paper_pos:
                        return True, None, "", None
                    else:
                        logger.info(
                            "[%s] paper_synthetic_partial_be (vr=%.2f, exc=%.2f)",
                            pos.symbol,
                            vr,
                            exc_ratio,
                        )
                    override_cfg["partial_tp1_executed"] = True
                    queue_override_update(manager, pos, json.dumps(override_cfg))
                    be_sl = round(entry + sign * (0.05 * entry_atr_val), spec.digits)
                    return (
                        True,
                        be_sl,
                        f"timesfm_dyn_exit_partial50_be (vr={vr:.2f}, exc={exc_ratio:.2f})",
                        None,
                    )
    return True, None, "", None


async def eval_r_trailing_mode(
    _tsm: Any,
    manager: Any,
    session: Any,
    store: Any,
    pos: Any,
    override_cfg: Dict[str, Any],
    mode: str,
    current_price: float,
    entry: float,
    current_sl: Optional[float],
    age_hours: float,
    now_utc: datetime,
) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
    """Evaluate R-multiple ratchet trailing stops and metals_m15_be65 time/weekend cutoffs."""
    if mode == "metals_m15_be65":
        max_hold_hours = float(override_cfg.get("max_hold_hours", 12.0))
        friday_cutoff = str(override_cfg.get("friday_close_utc", "20:30"))
        min_int = now_utc.minute if isinstance(getattr(now_utc, "minute", None), int) else 0
        is_friday_cutoff = now_utc.weekday() == 4 and f"{now_utc.hour:02d}:{min_int:02d}" >= friday_cutoff
        if age_hours >= max_hold_hours or is_friday_cutoff:
            close_reason = (
                f"metals_m15_be65_friday_close ({friday_cutoff} UTC)"
                if is_friday_cutoff
                else f"metals_m15_be65_max_hold ({age_hours:.1f}h >= {max_hold_hours:.1f}h)"
            )
            ok = await manager._close_position_with_paper_sync(
                session,
                pos,
                requested_by="trailing_stop_manager_metals_be65",
                reason=close_reason,
                exit_price=current_price,
            )
            return closed_exit_result(pos, close_reason, ok)

    risk_dist = await resolve_risk_distance(store, session, pos, override_cfg, entry, current_sl)
    if risk_dist <= 0.0:
        return True, None, "", None
    initial_sl = (entry - risk_dist) if pos.direction == "buy" else (entry + risk_dist)
    ratchet_sl, ratchet_reason = _tsm.compute_r_ratchet_stop(
        direction=pos.direction,
        entry_price=entry,
        initial_sl=initial_sl,
        current_sl=current_sl,
        favorable_price=current_price,
        override_cfg=override_cfg,
    )
    if ratchet_sl is not None:
        if "initial_sl" not in override_cfg:
            from monika.application.scheduler._trailing_stop_helpers import queue_override_update

            override_cfg["initial_sl"] = float(initial_sl)
            queue_override_update(manager, pos, json.dumps(override_cfg))
        return True, ratchet_sl, ratchet_reason, None
    return True, None, "", None


async def eval_metals_h4_ema20_trail(
    manager: Any,
    session: Any,
    store: Any,
    pos: Any,
    sym_aliases: Collection[str],
    override_cfg: Dict[str, Any],
    current_price: float,
    entry: float,
    current_sl: Optional[float],
    atr: float,
    age_hours: float,
    now_utc: datetime,
) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
    """Evaluate H4 EMA20 runner trailing stop with ATR buffer for metals trends."""
    max_hold_hours = float(override_cfg.get("max_hold_hours", 192.0))
    if age_hours >= max_hold_hours:
        close_reason = f"metals_h4_ema20_max_hold ({age_hours:.1f}h >= {max_hold_hours:.1f}h)"
        ok = await manager._close_position_with_paper_sync(
            session,
            pos,
            requested_by="trailing_stop_manager_h4_ema20",
            reason=close_reason,
            exit_price=current_price,
        )
        return closed_exit_result(pos, close_reason, ok)

    risk_dist = await resolve_risk_distance(store, session, pos, override_cfg, entry, current_sl)
    trail_trigger_r = float(override_cfg.get("trail_trigger_r", 1.2))
    ema_period = int(override_cfg.get("trail_ema_period", 20))
    trail_atr_mult = float(override_cfg.get("trail_atr_mult", 0.5))
    profit_dist = (current_price - entry) if pos.direction == "buy" else (entry - current_price)
    if risk_dist <= 0 or profit_dist < (trail_trigger_r * risk_dist):
        return True, None, "", None

    cur_h4_bucket = now_utc.replace(hour=(now_utc.hour // 4) * 4, minute=0, second=0, microsecond=0)
    h4_rows: list[Any] = await store.list_recent_ohlcv_bars(
        symbols=sym_aliases,
        timeframe="H4",
        before_or_at=cur_h4_bucket,
        inclusive=False,
        limit=ema_period + 30,
        tx=session,
    )
    h4_asc = list(reversed(h4_rows))
    if len(h4_asc) < ema_period:
        return True, None, "", None

    closes = [float(b.close) for b in h4_asc]
    alpha = 2.0 / (ema_period + 1)
    ema_val = sum(closes[:ema_period]) / float(ema_period)
    for c in closes[ema_period:]:
        ema_val = alpha * c + (1.0 - alpha) * ema_val

    h4_atr = atr if atr > 0 else 0.0
    if h4_atr <= 0 and len(h4_asc) >= 15:
        trs = [
            max(
                float(h4_asc[idx].high) - float(h4_asc[idx].low),
                abs(float(h4_asc[idx].high) - float(h4_asc[idx - 1].close)),
                abs(float(h4_asc[idx].low) - float(h4_asc[idx - 1].close)),
            )
            for idx in range(1, len(h4_asc))
        ]
        h4_atr = sum(trs[-14:]) / float(len(trs[-14:]))

    if pos.direction == "buy":
        trail_sl = ema_val - (trail_atr_mult * h4_atr)
        if trail_sl > (current_sl or 0.0) and trail_sl < current_price:
            return True, trail_sl, f"metals_h4_ema20_trail (EMA20={ema_val:.3f}, ATR={h4_atr:.3f})", None
    elif pos.direction == "sell":
        trail_sl = ema_val + (trail_atr_mult * h4_atr)
        if (current_sl is None or current_sl <= 0 or trail_sl < current_sl) and trail_sl > current_price:
            return True, trail_sl, f"metals_h4_ema20_trail (EMA20={ema_val:.3f}, ATR={h4_atr:.3f})", None
    return True, None, "", None


def _count_nyse_business_days_elapsed(opened_utc: datetime, now_utc: datetime) -> int:
    from datetime import timedelta

    from monika.core.validation.market_calendar import is_nyse_holiday

    start_d = opened_utc.date()
    end_d = now_utc.date()
    if end_d <= start_d:
        return 0
    days = 0
    cur = start_d + timedelta(days=1)
    while cur <= end_d:
        if cur.weekday() < 5 and not is_nyse_holiday(cur):
            days += 1
        cur += timedelta(days=1)
    return days


async def eval_d1_atr_trail(
    manager: Any,
    session: Any,
    store: Any,
    pos: Any,
    sym_aliases: Collection[str],
    override_cfg: Dict[str, Any],
    current_price: float,
    entry: float,
    current_sl: Optional[float],
    atr: float,
    now_utc: datetime,
) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
    """Evaluate UTC closed-D1 Chandelier ATR14 trailing stop and trading/calendar hold expiry."""
    _ = entry
    raw_opened = getattr(pos, "opened_at", None)
    opened_utc = (
        (raw_opened.replace(tzinfo=timezone.utc) if raw_opened.tzinfo is None else raw_opened.astimezone(timezone.utc))
        if isinstance(raw_opened, datetime)
        else now_utc
    )
    if "max_hold_calendar_days" in override_cfg:
        cal_days = max(0, (now_utc.date() - opened_utc.date()).days)
        max_cal = int(override_cfg["max_hold_calendar_days"])
        if cal_days >= max_cal:
            reason = f"d1_atr_trail_max_hold ({cal_days}d >= {max_cal}d)"
            ok = await manager._close_position_with_paper_sync(
                session, pos, requested_by="trailing_stop_manager_d1_atr", reason=reason, exit_price=current_price
            )
            return closed_exit_result(pos, reason, ok)
    elif "max_hold_trading_days" in override_cfg:
        tdays = _count_nyse_business_days_elapsed(opened_utc, now_utc)
        max_tdays = int(override_cfg["max_hold_trading_days"])
        if tdays >= max_tdays:
            reason = f"d1_atr_trail_max_hold ({tdays}td >= {max_tdays}td)"
            ok = await manager._close_position_with_paper_sync(
                session, pos, requested_by="trailing_stop_manager_d1_atr", reason=reason, exit_price=current_price
            )
            return closed_exit_result(pos, reason, ok)

    d1_rows: list[Any] = await store.list_recent_ohlcv_bars(
        symbols=sym_aliases, timeframe="D1", before_or_at=now_utc, inclusive=True, limit=75, tx=session
    )
    closed_d1: list[Any] = []
    for b in reversed(d1_rows):
        bt = getattr(b, "timestamp", None)
        if not isinstance(bt, datetime):
            continue
        bt_utc = bt.replace(tzinfo=timezone.utc) if bt.tzinfo is None else bt.astimezone(timezone.utc)
        if bt_utc.date() < now_utc.date():
            closed_d1.append((bt_utc, b))
    if len(closed_d1) < 15:
        return True, None, "", None

    d1_atr = atr if atr > 0.0 else 0.0
    if d1_atr <= 0.0:
        trs = [
            max(
                float(closed_d1[i][1].high) - float(closed_d1[i][1].low),
                abs(float(closed_d1[i][1].high) - float(closed_d1[i - 1][1].close)),
                abs(float(closed_d1[i][1].low) - float(closed_d1[i - 1][1].close)),
            )
            for i in range(1, len(closed_d1))
        ]
        d1_atr = sum(trs[-14:]) / float(min(14, len(trs)))
    held_bars = [b for bt_utc, b in closed_d1 if bt_utc >= opened_utc]
    if not held_bars or d1_atr <= 0.0:
        return True, None, "", None

    trail_mult = float(override_cfg.get("trail_mult", 2.2) or 2.2)
    if pos.direction == "buy":
        cand_sl = max(float(b.high) for b in held_bars) - trail_mult * d1_atr
        if cand_sl > (current_sl or 0.0) and cand_sl < current_price:
            return True, cand_sl, f"d1_atr_trail (mult={trail_mult:.2f}, ATR={d1_atr:.4f})", None
    elif pos.direction == "sell":
        cand_sl = min(float(b.low) for b in held_bars) + trail_mult * d1_atr
        if (current_sl is None or current_sl <= 0.0 or cand_sl < current_sl) and cand_sl > current_price:
            return True, cand_sl, f"d1_atr_trail (mult={trail_mult:.2f}, ATR={d1_atr:.4f})", None
    return True, None, "", None
