"""Custom equity exit evaluators (`equity_intraday_eod`, `equity_sma5_d1`, profit-lock) for PaperFillEvaluator."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from monika.core.risk.trailing_math import compute_equity_profit_lock_sl, is_equity_intraday_eod_due
from monika.domain.ports.analytics_store_port import BarSnapshot, PaperTradeView


async def apply_equity_custom_paper_exit(
    *,
    evaluator: Any,
    session: object,
    trade: PaperTradeView,
    override_cfg: dict[str, Any],
    now: datetime,
    mode: str,
    spread: float,
    sym_aliases: list[str],
    trail_fn: Callable[..., Any] | None,
    finalize_bar_close: Callable[..., Any],
) -> tuple[dict[str, Any] | None, bool]:
    """Evaluate `equity_intraday_eod` or `equity_sma5_d1` (+ profit-lock) for open paper trades."""
    if mode == "equity_intraday_eod":
        eod_h = int(override_cfg.get("eod_close_et_hour", 15))
        eod_m = int(override_cfg.get("eod_close_et_minute", 55))
        eod_bars: list[BarSnapshot] = []
        for tf in ("M15", "H1"):
            eod_bars = await evaluator._bars_since_open(session, trade, tf)
            if eod_bars:
                break
        for bar in eod_bars:
            bt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
            if (
                trade.direction == "buy"
                and (bar.low <= trade.stop_loss or (trade.take_profit and bar.high >= trade.take_profit))
            ) or (
                trade.direction == "sell"
                and (
                    (bar.high + spread) >= trade.stop_loss
                    or (trade.take_profit and (bar.low + spread) <= trade.take_profit)
                )
            ):
                return None, False
            if is_equity_intraday_eod_due(bt, trade.opened_at, eod_hour=eod_h, eod_minute=eod_m):
                exit_px = (
                    (float(bar.close) - spread / 2) if trade.direction == "buy" else (float(bar.close) + spread / 2)
                )
                return await finalize_bar_close(bt, exit_px, "equity_intraday_eod"), False
        if is_equity_intraday_eod_due(now, trade.opened_at, eod_hour=eod_h, eod_minute=eod_m):
            fallback_px = await evaluator._get_store().get_latest_bar_close_fallback(
                list(sym_aliases), ("M15", "H1", "D1"), as_of=now, tx=session
            )
            if fallback_px is not None:
                exit_px = (
                    (float(fallback_px) - spread / 2) if trade.direction == "buy" else (float(fallback_px) + spread / 2)
                )
                return await finalize_bar_close(now, exit_px, "equity_intraday_eod"), False
        return None, False

    ny_tz = ZoneInfo("America/New_York")
    max_days = int(override_cfg.get("max_hold_trading_days", 4))
    profit_lock_mult = float(override_cfg.get("profit_lock_atr_mult", 0.0) or 0.0)
    entry_atr_val = float(override_cfg.get("entry_atr") or 0.0)
    d1_bars = await evaluator._get_store().list_recent_bars(list(sym_aliases), "D1", as_of=now, limit=30, tx=session)
    if not d1_bars:
        return None, False
    open_utc = trade.opened_at.replace(tzinfo=timezone.utc) if trade.opened_at.tzinfo is None else trade.opened_at
    open_ny_date = open_utc.astimezone(ny_tz).date()
    days_held = 0
    sl_modified = False
    for idx, bar in enumerate(d1_bars):
        bt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
        if bt <= open_utc or bt.astimezone(ny_tz).date() <= open_ny_date:
            continue
        days_held += 1
        if trade.direction == "buy" and (
            bar.low <= trade.stop_loss or (trade.take_profit and bar.high >= trade.take_profit)
        ):
            return None, sl_modified
        if trade.direction == "sell" and (
            (bar.high + spread) >= trade.stop_loss or (trade.take_profit and (bar.low + spread) <= trade.take_profit)
        ):
            return None, sl_modified
        if profit_lock_mult > 0.0 and entry_atr_val > 0.0 and trade.entry_price is not None and trail_fn is not None:
            fav_px = float(bar.high) if trade.direction == "buy" else float(bar.low)
            lock_sl = compute_equity_profit_lock_sl(
                direction=trade.direction,
                entry_price=float(trade.entry_price),
                current_sl=float(trade.stop_loss) if trade.stop_loss is not None else None,
                favorable_price=fav_px,
                atr_value=entry_atr_val,
                trigger_atr_mult=profit_lock_mult,
                lock_atr_mult=1.0,
            )
            if lock_sl is not None:
                await trail_fn(session, trade, lock_sl, bt)
                sl_modified = True
        sma5 = sum(float(b.close) for b in d1_bars[max(0, idx - 4) : idx + 1]) / float(min(5, idx + 1))
        exit_reason = None
        if idx >= 4 and (
            (trade.direction == "buy" and float(bar.close) > sma5)
            or (trade.direction == "sell" and float(bar.close) < sma5)
        ):
            exit_reason = "equity_sma5_d1"
        elif days_held >= max_days:
            exit_reason = "max_hold_trading_days"
        if exit_reason:
            exit_px = (float(bar.close) - spread / 2) if trade.direction == "buy" else (float(bar.close) + spread / 2)
            return await finalize_bar_close(bt, exit_px, exit_reason), sl_modified
    return None, sl_modified
