"""Backtest outcome replay helper for london_gold_breakout (14h max hold + Friday 20:30 UTC cutoff)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from monika.application.backtest._d1_session_helpers import resolve_bar_exit_time
from monika.core.risk.quant_scorecard import is_ai_discretionary_source, is_macro_council_source
from monika.core.risk.trailing_math import (
    AI_R_RATCHET_MODE,
    FIXED_HORIZON_MODE,
    LONDON_GOLD_INTRADAY_MODE,
    R_TRAILING_MODES,
    build_macro_council_exit_override,
)


def resolve_backtest_exit_config(
    *,
    strat_id: str,
    dec_src: str,
    symbol: str,
    decision_mode: str,
    trading_cfg: dict[str, Any],
    exit_mode: Optional[str],
    timeframe: Optional[str],
    max_holding_hours: Optional[int],
    default_max_holding_hours: int,
) -> tuple[Optional[str], str, int]:
    """Resolve effective (exit_mode, timeframe, hold_hours) for OutcomeEvaluator.evaluate_trade."""
    eff_exit_mode = exit_mode
    if eff_exit_mode is None:
        if strat_id in ("connors_rsi2_equity", "index_ibs_pullback"):
            eff_exit_mode = "equity_sma5_d1"
        elif strat_id in ("equity_intraday_gap_fade", "equity_gap_fade_bear_short"):
            eff_exit_mode = "equity_intraday_eod"
        elif strat_id in ("fx_yield_carry_jpy", "crypto_asymmetric_trend"):
            eff_exit_mode = "d1_atr_trail"
        elif strat_id == "asia_brk_metals":
            eff_exit_mode = "metals_m15_be65"
        elif strat_id == "london_gold_breakout":
            eff_exit_mode = LONDON_GOLD_INTRADAY_MODE
        elif strat_id in ("metals_donchian_trend", "crypto_donchian_h4", "cta_d1_trend"):
            eff_exit_mode = "metals_h4_ema20_trail"
        elif is_macro_council_source(strat_id, dec_src):
            eff_exit_mode = FIXED_HORIZON_MODE
        elif (strat_id or dec_src) and decision_mode == "hybrid" and is_ai_discretionary_source(strat_id, dec_src):
            eff_exit_mode = AI_R_RATCHET_MODE

    if timeframe:
        req_tf = timeframe.upper()
    elif eff_exit_mode in ("equity_sma5_d1", "d1_atr_trail") or strat_id == "cta_d1_trend":
        req_tf = "D1"
    elif eff_exit_mode in R_TRAILING_MODES or eff_exit_mode in ("equity_intraday_eod", LONDON_GOLD_INTRADAY_MODE):
        req_tf = "M15"
    elif eff_exit_mode == "metals_h4_ema20_trail":
        req_tf = "H4"
    else:
        req_tf = "H1"

    if max_holding_hours is not None:
        eff_hold_hours = int(max_holding_hours)
    elif strat_id == "cta_d1_trend":
        eff_hold_hours = 24 * 60
    elif eff_exit_mode == "metals_h4_ema20_trail":
        eff_hold_hours = 192
    elif eff_exit_mode in ("metals_m15_be65", "equity_intraday_eod"):
        eff_hold_hours = 12
    elif eff_exit_mode == LONDON_GOLD_INTRADAY_MODE:
        lg_cfg = (trading_cfg.get("edge_strategy", {}).get("strategies", {}) or {}).get("london_gold_breakout") or {}
        eff_hold_hours = int(lg_cfg.get("max_hold_hours", 14))
    elif eff_exit_mode == "d1_atr_trail":
        eff_hold_hours = 24 * 50
    elif eff_exit_mode == "equity_sma5_d1":
        eff_hold_hours = 24 * 14
    elif eff_exit_mode == FIXED_HORIZON_MODE:
        from monika.application.analysis.calculators.macro_regime_grounding import classify_council_asset_class

        eff_hold_hours = int(build_macro_council_exit_override(classify_council_asset_class(symbol))["max_hold_hours"])
    else:
        eff_hold_hours = int(default_max_holding_hours)

    return eff_exit_mode, req_tf, eff_hold_hours


def evaluate_london_gold_bars(
    evaluator: Any,
    *,
    trade: Any,
    bars: list[Any],
    trade_entry_time: datetime,
    spread_pip: float,
    apply_costs: bool,
    atr_pips: Optional[float],
    max_hold_hours: float = 14.0,
    friday_close_utc: str = "20:30",
) -> Optional[dict[str, Any]]:
    """Replay M15/H1 bars with strict SL-before-TP-before-timeout & Friday 20:30 UTC cutoff."""
    is_buy = str(trade.direction).lower() == "buy"
    cur_sl = float(trade.stop_loss)
    tp = float(trade.take_profit) if trade.take_profit is not None else None
    for bar in bars:
        bt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
        if is_buy:
            sl_hit = float(bar.low) <= cur_sl
            tp_hit = tp is not None and float(bar.high) >= tp
        else:
            ask_high = float(bar.high) + spread_pip
            ask_low = float(bar.low) + spread_pip
            sl_hit = ask_high >= cur_sl
            tp_hit = tp is not None and ask_low <= tp
        if sl_hit or tp_hit:
            return evaluator._calculate_outcome(
                trade,
                bar.timestamp,
                cur_sl if sl_hit else tp,
                "sl_hit" if sl_hit else "tp_hit",
                bar=bar,
                apply_costs=apply_costs,
                atr_pips=atr_pips,
                current_sl=cur_sl if sl_hit else None,
            )
        age_h = (bt - trade_entry_time).total_seconds() / 3600.0
        is_fri_due = (bt.weekday() == 4 and bt.strftime("%H:%M") >= friday_close_utc) or bt.weekday() >= 5
        if is_fri_due or age_h >= max_hold_hours:
            reason = "london_gold_intraday_friday_close" if is_fri_due else "london_gold_intraday_max_hold"
            return evaluator._calculate_outcome(
                trade,
                bar.timestamp,
                float(bar.close),
                reason,
                bar=bar,
                apply_costs=apply_costs,
                atr_pips=atr_pips,
            )
    return None


def evaluate_d1_atr_trail_bars(
    evaluator: Any,
    *,
    trade: Any,
    bars: list[Any],
    prior_bars: list[Any],
    trade_entry_time: datetime,
    spread_pip: float,
    apply_costs: bool,
    atr_pips: Optional[float],
    strats_cfg: dict[str, Any],
    strat_id: str,
) -> Optional[dict[str, Any]]:
    """Replay closed D1 bars with pessimistic SL-first, Chandelier ATR14 trail, and hold expiry."""
    from monika.core.validation.market_calendar import is_nyse_holiday

    sc = strats_cfg.get(strat_id) or {}
    is_crypto = strat_id == "crypto_asymmetric_trend"
    trail_mult = float(sc.get("trail_mult", 2.5 if is_crypto else 2.2) or (2.5 if is_crypto else 2.2))
    trail_trigger_r = float(sc.get("trail_trigger_r", 1.5 if strat_id == "macro_regime_council" else 0.0) or 0.0)
    pit_hold_ov = getattr(trade, "__dict__", {}).get("_pit_max_hold_days")
    max_cal = int(sc.get("max_hold_calendar_days", 45)) if is_crypto else None
    max_td = (
        int(pit_hold_ov)
        if pit_hold_ov is not None
        else (int(sc.get("max_hold_trading_days", 30)) if not is_crypto else None)
    )

    is_buy = str(trade.direction).lower() == "buy"
    cur_sl = float(trade.stop_loss)
    entry_px = float(getattr(trade, "entry_price", 0.0) or 0.0)
    init_sl_dist = abs(entry_px - cur_sl)
    tp = float(trade.take_profit) if trade.take_profit is not None else None
    trs: list[float] = []
    prev_c: Optional[float] = None
    for pb in prior_bars:
        bc = float(pb.close)
        rp = prev_c if prev_c is not None else bc
        trs.append(max(float(pb.high) - float(pb.low), abs(float(pb.high) - rp), abs(float(pb.low) - rp)))
        prev_c = bc

    held_highs: list[float] = []
    held_lows: list[float] = []
    td_held = 0
    last_dt = trade_entry_time.date()
    for bar in bars:
        bt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
        if is_buy:
            sl_hit = float(bar.low) <= cur_sl
            tp_hit = tp is not None and float(bar.high) >= tp
        else:
            sl_hit = float(bar.high) + spread_pip >= cur_sl
            tp_hit = tp is not None and float(bar.low) + spread_pip <= tp
        if sl_hit or tp_hit:
            is_be = (
                (cur_sl >= entry_px if is_buy else cur_sl <= entry_px)
                if entry_px > 0
                else (cur_sl != float(trade.stop_loss))
            )
            return evaluator._calculate_outcome(
                trade,
                resolve_bar_exit_time(bt, trade_entry_time, "D1"),
                cur_sl if sl_hit else tp,
                ("be_sl_hit" if is_be else "sl_hit") if sl_hit else "tp_hit",
                bar=bar,
                apply_costs=apply_costs,
                atr_pips=atr_pips,
                current_sl=cur_sl if sl_hit else None,
            )

        b_close = float(bar.close)
        rp = prev_c if prev_c is not None else b_close
        trs.append(max(float(bar.high) - float(bar.low), abs(float(bar.high) - rp), abs(float(bar.low) - rp)))
        prev_c = b_close
        held_highs.append(float(bar.high))
        held_lows.append(float(bar.low))
        if bt.date() > last_dt:
            d_cur = last_dt
            while d_cur < bt.date():
                from datetime import timedelta

                d_cur += timedelta(days=1)
                if d_cur.weekday() < 5 and not is_nyse_holiday(d_cur):
                    td_held += 1
            last_dt = bt.date()

        if max_cal is not None and (bt.date() - trade_entry_time.date()).days >= max_cal:
            return evaluator._calculate_outcome(
                trade,
                resolve_bar_exit_time(bt, trade_entry_time, "D1"),
                b_close,
                "d1_atr_trail_max_hold",
                bar=bar,
                apply_costs=apply_costs,
                atr_pips=atr_pips,
            )
        if max_td is not None and td_held >= max_td:
            return evaluator._calculate_outcome(
                trade,
                resolve_bar_exit_time(bt, trade_entry_time, "D1"),
                b_close,
                "d1_atr_trail_max_hold",
                bar=bar,
                apply_costs=apply_costs,
                atr_pips=atr_pips,
            )

        if len(trs) >= 14:
            d1_atr = sum(trs[-14:]) / 14.0
            if is_buy:
                fav_r = (
                    ((max(held_highs) - entry_px) / init_sl_dist)
                    if (trail_trigger_r > 0 and init_sl_dist > 0)
                    else trail_trigger_r
                )
                cand = max(held_highs) - trail_mult * d1_atr
                if fav_r >= trail_trigger_r and cand > cur_sl and cand < b_close:
                    cur_sl = cand
            else:
                fav_r = (
                    ((entry_px - min(held_lows)) / init_sl_dist)
                    if (trail_trigger_r > 0 and init_sl_dist > 0)
                    else trail_trigger_r
                )
                cand = min(held_lows) + trail_mult * d1_atr
                if fav_r >= trail_trigger_r and cand < cur_sl and cand > b_close:
                    cur_sl = cand
    return None


def step_equity_sma5_d1_bar(
    *,
    bar: Any,
    bar_dt: datetime,
    trade: Any,
    trade_entry_time: datetime,
    is_buy: bool,
    cur_sl: float,
    eq_closes: list[float],
    eq_days_held: int,
    open_ny_date: Any,
    ny_tz: Any,
    profit_lock_atr_mult: float,
    entry_atr_s1: float,
    max_hold_days: int,
) -> tuple[float, int, Optional[str]]:
    """Advance one closed D1 bar for equity_sma5_d1 exit, returning (new_sl, days_held, exit_reason)."""
    from monika.core.risk.trailing_math import compute_equity_profit_lock_sl

    b_close = float(bar.close)
    eq_closes.append(b_close)
    if bar_dt.astimezone(ny_tz).date() > open_ny_date or bar_dt > trade_entry_time:
        eq_days_held += 1
    if profit_lock_atr_mult > 0.0 and entry_atr_s1 > 0.0:
        fav_px = float(bar.high) if is_buy else float(bar.low)
        lock_sl = compute_equity_profit_lock_sl(
            direction="buy" if is_buy else "sell",
            entry_price=float(trade.entry_price),
            current_sl=cur_sl,
            favorable_price=fav_px,
            atr_value=entry_atr_s1,
            trigger_atr_mult=profit_lock_atr_mult,
            lock_atr_mult=1.0,
        )
        if lock_sl is not None:
            cur_sl = lock_sl
    sma5 = (sum(eq_closes[-5:]) / 5.0) if len(eq_closes) >= 5 else None
    eq_reason: Optional[str] = None
    if sma5 is not None and ((is_buy and b_close > sma5) or (not is_buy and b_close < sma5)):
        eq_reason = "equity_sma5_d1"
    elif eq_days_held >= max_hold_days:
        eq_reason = "max_hold_d1"
    return cur_sl, eq_days_held, eq_reason


__all__ = [
    "evaluate_d1_atr_trail_bars",
    "evaluate_london_gold_bars",
    "resolve_backtest_exit_config",
    "step_equity_sma5_d1_bar",
]
