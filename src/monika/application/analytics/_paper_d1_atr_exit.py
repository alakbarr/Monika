"""Paper-trade exit evaluator for UTC closed-D1 Chandelier ATR14 trailing mode (E5 / E3)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from monika.core.validation.market_calendar import is_nyse_holiday


def _count_nyse_days(start_utc: datetime, end_utc: datetime) -> int:
    start_d = start_utc.date()
    end_d = end_utc.date()
    if end_d <= start_d:
        return 0
    cnt = 0
    cur = start_d + timedelta(days=1)
    while cur <= end_d:
        if cur.weekday() < 5 and not is_nyse_holiday(cur):
            cnt += 1
        cur += timedelta(days=1)
    return cnt


async def apply_d1_atr_trail_paper_exit(
    *,
    evaluator: Any,
    session: object,
    trade: Any,
    override_cfg: dict[str, Any],
    now: datetime,
    spread: float,
    trail_fn: Any,
    finalize_bar_close: Any,
) -> tuple[dict | None, bool]:
    """Replay closed D1 bars applying monotonic Chandelier ATR14 trailing and hold expiry."""
    now_utc = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    open_utc = (
        trade.opened_at.replace(tzinfo=timezone.utc)
        if getattr(trade.opened_at, "tzinfo", None) is None
        else trade.opened_at.astimezone(timezone.utc)
    )
    bars = await evaluator._bars_since_open(session, trade, "D1")
    closed = [
        b
        for b in bars
        if (
            b.timestamp.replace(tzinfo=timezone.utc)
            if b.timestamp.tzinfo is None
            else b.timestamp.astimezone(timezone.utc)
        ).date()
        < now_utc.date()
    ]
    sl_modified = False
    is_buy = str(trade.direction).lower() == "buy"
    trail_mult = float(override_cfg.get("trail_mult", 2.2) or 2.2)
    cur_sl = float(trade.stop_loss) if trade.stop_loss is not None else None
    tp = float(trade.take_profit) if trade.take_profit is not None else None

    if len(closed) >= 2:
        trs = [
            max(
                float(closed[i].high) - float(closed[i].low),
                abs(float(closed[i].high) - float(closed[i - 1].close)),
                abs(float(closed[i].low) - float(closed[i - 1].close)),
            )
            for i in range(1, len(closed))
        ]
        d1_atr = sum(trs[-14:]) / float(min(14, len(trs)))
    else:
        d1_atr = 0.0

    for idx, bar in enumerate(closed):
        bt_utc = (
            bar.timestamp.replace(tzinfo=timezone.utc)
            if bar.timestamp.tzinfo is None
            else bar.timestamp.astimezone(timezone.utc)
        )
        sl_hit = (
            (cur_sl is not None and float(bar.low) <= cur_sl)
            if is_buy
            else (cur_sl is not None and float(bar.high) + spread >= cur_sl)
        )
        tp_hit = (
            (tp is not None and float(bar.high) >= tp) if is_buy else (tp is not None and float(bar.low) + spread <= tp)
        )
        if sl_hit or tp_hit:
            px = (cur_sl if sl_hit else tp) if (cur_sl is not None or not sl_hit) else float(bar.close)
            reason = "sl_hit" if sl_hit else "tp_hit"
            return await finalize_bar_close(bar, float(px or bar.close), reason), sl_modified

        if "max_hold_calendar_days" in override_cfg:
            if (bt_utc.date() - open_utc.date()).days >= int(override_cfg["max_hold_calendar_days"]):
                return await finalize_bar_close(bar, float(bar.close), "d1_atr_trail_max_hold"), sl_modified
        elif "max_hold_trading_days" in override_cfg:
            if _count_nyse_days(open_utc, bt_utc) >= int(override_cfg["max_hold_trading_days"]):
                return await finalize_bar_close(bar, float(bar.close), "d1_atr_trail_max_hold"), sl_modified

        if d1_atr > 0.0:
            slice_bars = closed[: idx + 1]
            cand_sl = (
                max(float(b.high) for b in slice_bars) - trail_mult * d1_atr
                if is_buy
                else min(float(b.low) for b in slice_bars) + trail_mult * d1_atr
            )
            if (is_buy and (cur_sl is None or cand_sl > cur_sl) and cand_sl < float(bar.close)) or (
                not is_buy and (cur_sl is None or cur_sl <= 0.0 or cand_sl < cur_sl) and cand_sl > float(bar.close)
            ):
                cur_sl = cand_sl
                if trail_fn(trade, cand_sl):
                    sl_modified = True
    return None, sl_modified


__all__ = ["apply_d1_atr_trail_paper_exit"]
